"""Universal Push-to-Talk hotkey detector (default Ctrl+Q).

Hold to record. Release to stop and send. A single press-and-hold while
Quince is speaking (or still mid-pipeline) interrupts playback AND starts
recording the new prompt in the same gesture.

On Windows, installs a native Win32 WH_KEYBOARD_LL hook on a dedicated message
pump thread and reads hardware key state via GetAsyncKeyState so modifier
tracking never goes stale across window switches, games, browsers, or UAC.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
import threading
from types import SimpleNamespace
from typing import Any, Callable

try:
    import keyboard
except Exception:  # pragma: no cover
    keyboard = None  # type: ignore

from src.logging_setup import get_logger

logger = get_logger("input.hotkey")

_CTRL_NAMES = {"ctrl", "left ctrl", "right ctrl"}

_WH_KEYBOARD_LL = 13
_WM_KEYDOWN = 0x0100
_WM_KEYUP = 0x0101
_WM_SYSKEYDOWN = 0x0104
_WM_SYSKEYUP = 0x0105
_WM_QUIT = 0x0012

_VK_CONTROL = 0x11
_VK_LCONTROL = 0xA2
_VK_RCONTROL = 0xA3
_VK_CTRL_SET = {_VK_CONTROL, _VK_LCONTROL, _VK_RCONTROL}


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class PushToTalkHotkey:
    def __init__(
        self,
        *,
        record_key: str = "q",
        on_should_start_recording: Callable[[], None],
        on_should_stop_recording: Callable[[], None],
        on_should_interrupt_and_record: Callable[[], None],
        is_pipeline_busy: Callable[[], bool],
        is_playback_active: Callable[[], bool],
        is_recording: Callable[[], bool],
        suppress_matched: bool | Callable[[], bool] = False,
    ) -> None:
        self._record_key = record_key.lower().strip() or "q"
        self._target_vk = ord(self._record_key[0].upper()) if len(self._record_key) == 1 else 0x51

        self._on_start = on_should_start_recording
        self._on_stop = on_should_stop_recording
        self._on_interrupt_and_record = on_should_interrupt_and_record

        self._is_pipeline_busy = is_pipeline_busy
        self._is_playback_active = is_playback_active
        self._is_recording = is_recording
        self._suppress_matched = suppress_matched

        self._latched = False
        self._suppressed_down = False
        self._mode: str | None = None
        self._hooked = False
        self._state_lock = threading.Lock()

        # Win32 low-level hook thread state
        self._win32_thread: threading.Thread | None = None
        self._win32_tid: int = 0
        self._win32_hhook: Any = None
        self._win32_proc: Any = None
        self._win32_ready = threading.Event()
        self._win32_ok = False

    def install(self) -> None:
        if self._hooked:
            return
        if sys.platform == "win32":
            if self._install_win32_ll():
                self._hooked = True
                logger.info(
                    "Universal Win32 WH_KEYBOARD_LL push-to-talk active on Ctrl+%s.",
                    self._record_key.upper(),
                )
                return

        if keyboard is not None:
            keyboard.hook(self._handle_event, suppress=False)
            self._hooked = True
            logger.info("Push-to-talk hook installed on key %r (hold Ctrl).", self._record_key)

    def uninstall(self) -> None:
        if not self._hooked:
            return
        self._hooked = False
        if self._win32_tid:
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.PostThreadMessageW.argtypes = [
                    wintypes.DWORD,
                    wintypes.UINT,
                    wintypes.WPARAM,
                    wintypes.LPARAM,
                ]
                user32.PostThreadMessageW.restype = wintypes.BOOL
                user32.PostThreadMessageW(self._win32_tid, _WM_QUIT, 0, 0)
            except Exception:
                pass
            if self._win32_thread is not None:
                self._win32_thread.join(timeout=2.0)
            self._win32_thread = None
            self._win32_tid = 0
            return

        if keyboard is not None:
            try:
                keyboard.unhook(self._handle_event)
            except (KeyError, ValueError):
                pass

    # ------------------------------------------------------------
    # WIN32 NATIVE WH_KEYBOARD_LL PUMP
    # ------------------------------------------------------------

    @staticmethod
    def _win32_ctrl_down() -> bool:
        user32 = ctypes.WinDLL("user32", use_last_error=False)
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        return any(
            bool(user32.GetAsyncKeyState(vk) & 0x8000)
            for vk in (_VK_CONTROL, _VK_LCONTROL, _VK_RCONTROL)
        )

    @staticmethod
    def _win32_vk_down(vk: int) -> bool:
        user32 = ctypes.WinDLL("user32", use_last_error=False)
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        return bool(user32.GetAsyncKeyState(vk) & 0x8000)

    def _install_win32_ll(self) -> bool:
        self._win32_ready.clear()
        self._win32_ok = False

        def _pump() -> None:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

            LRESULT = ctypes.c_ssize_t
            HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

            user32.SetWindowsHookExW.argtypes = [
                ctypes.c_int,
                HOOKPROC,
                wintypes.HINSTANCE,
                wintypes.DWORD,
            ]
            user32.SetWindowsHookExW.restype = wintypes.HHOOK
            user32.CallNextHookEx.argtypes = [
                wintypes.HHOOK,
                ctypes.c_int,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ]
            user32.CallNextHookEx.restype = LRESULT
            user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
            user32.UnhookWindowsHookEx.restype = wintypes.BOOL
            user32.GetMessageW.argtypes = [
                ctypes.POINTER(wintypes.MSG),
                wintypes.HWND,
                wintypes.UINT,
                wintypes.UINT,
            ]
            user32.GetMessageW.restype = wintypes.BOOL

            hhook_holder: list[Any] = [None]

            def _ll_cb(nCode: int, wParam: int, lParam: int) -> int:
                suppress = False
                if nCode >= 0 and lParam:
                    kb = _KBDLLHOOKSTRUCT.from_address(lParam)
                    suppress = self._process_win32_key_event(
                        wParam,
                        int(kb.vkCode),
                        int(kb.scanCode),
                    )
                if suppress:
                    return 1
                return int(user32.CallNextHookEx(hhook_holder[0], nCode, wParam, lParam))

            proc = HOOKPROC(_ll_cb)
            self._win32_proc = proc
            self._win32_tid = int(kernel32.GetCurrentThreadId())
            hhook = user32.SetWindowsHookExW(_WH_KEYBOARD_LL, proc, None, 0)
            hhook_holder[0] = hhook
            self._win32_hhook = hhook
            if not hhook:
                err = ctypes.get_last_error()
                logger.warning("SetWindowsHookExW failed (win32 error=%d).", err)
                self._win32_ok = False
                self._win32_ready.set()
                return

            self._win32_ok = True
            self._win32_ready.set()

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

            try:
                user32.UnhookWindowsHookEx(hhook)
            except Exception:
                pass
            self._win32_hhook = None
            self._win32_proc = None

        self._win32_thread = threading.Thread(
            target=_pump,
            name="quince-hotkey-ll",
            daemon=True,
        )
        self._win32_thread.start()
        self._win32_ready.wait(timeout=3.0)
        return self._win32_ok

    def _process_win32_key_event(self, wparam: int, vk: int, scan: int) -> bool:
        """
        Process a Win32 WH_KEYBOARD_LL event and return True if the OS keystroke
        should be suppressed. Note: when WM_KEYDOWN for the record key is suppressed,
        Windows does not mark GetAsyncKeyState(record_vk) as pressed — so never heal
        by polling GetAsyncKeyState(record_vk) while latched.
        """
        is_down = wparam in (_WM_KEYDOWN, _WM_SYSKEYDOWN)
        is_up = wparam in (_WM_KEYUP, _WM_SYSKEYUP)
        is_rec = self._is_win32_record_vk(vk, scan)
        should_suppress = (
            bool(self._suppress_matched())
            if callable(self._suppress_matched)
            else bool(self._suppress_matched)
        )

        if is_down:
            if self._latched and not self._win32_ctrl_down():
                self._release_latch()
                self._suppressed_down = False

            if is_rec:
                if self._latched:
                    return bool(self._suppressed_down or should_suppress)
                if self._win32_ctrl_down():
                    self._suppressed_down = bool(should_suppress)
                    self._trigger_down()
                    return self._suppressed_down
            return False

        if is_up:
            if is_rec or vk in _VK_CTRL_SET:
                was_latched = self._latched
                was_suppressed = self._suppressed_down
                self._release_latch()
                self._suppressed_down = False
                if was_latched and (was_suppressed or should_suppress) and is_rec:
                    return True
        return False

    def _is_win32_record_vk(self, vk: int, scan: int) -> bool:
        if vk == self._target_vk:
            return True
        if self._record_key == "q" and scan == 16 and vk == 0x51:
            return True
        return False

    # ------------------------------------------------------------
    # STATE & CALLBACK DISPATCH
    # ------------------------------------------------------------

    def _trigger_down(self) -> None:
        action = "ignore"
        with self._state_lock:
            if self._latched:
                return
            self._latched = True
            if self._is_pipeline_busy() and (self._is_playback_active() or not self._is_recording()):
                self._mode = "record"
                action = "interrupt"
            elif not self._is_pipeline_busy():
                self._mode = "record"
                action = "start"
            else:
                self._mode = "ignore"

        if action == "interrupt":
            self._on_interrupt_and_record()
        elif action == "start":
            self._on_start()

    def _release_latch(self) -> None:
        should_stop = False
        with self._state_lock:
            mode, self._mode = self._mode, None
            if not self._latched and mode is None:
                return
            self._latched = False
            if mode == "record" and self._is_recording():
                should_stop = True
        if should_stop:
            self._on_stop()

    # ------------------------------------------------------------
    # FALLBACK / TEST-COMPATIBLE EVENT HANDLING
    # ------------------------------------------------------------

    def _is_record_key_event(self, event: Any) -> bool:
        name = str(getattr(event, "name", "")).lower().strip()
        if name == self._record_key:
            return True
        if self._record_key == "q":
            if name in ("\x11", "^q"):
                return True
            if getattr(event, "scan_code", None) == 16:
                return True
            if getattr(event, "vk_code", None) == 0x51:
                return True
        return False

    def _is_ctrl_pressed(self) -> bool:
        if sys.platform == "win32":
            try:
                if self._win32_ctrl_down():
                    return True
            except Exception:
                pass
        if keyboard is None:
            return False
        try:
            if keyboard.is_pressed("ctrl"):
                return True
        except Exception:
            pass
        for name in _CTRL_NAMES:
            try:
                if keyboard.is_pressed(name):
                    return True
            except Exception:
                pass
        return False

    def _handle_event(self, event) -> None:
        name = str(getattr(event, "name", "")).lower().strip()

        if event.event_type == "down":
            self._handle_key_down(event)
            return

        if event.event_type == "up":
            self._handle_key_up(event, name)

    def _handle_key_down(self, event) -> None:
        if not self._is_record_key_event(event):
            return
        if not self._is_ctrl_pressed():
            return
        self._trigger_down()

    def _handle_key_up(self, event, name: str) -> None:
        if not self._is_record_key_event(event) and name not in _CTRL_NAMES:
            return
        self._release_latch()
