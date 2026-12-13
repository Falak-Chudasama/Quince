"""Interactive Session-1 universal Ctrl+Q hotkey bridge for Quince.

When `fruit-quince-server` runs as a background Task Scheduler service (Session 0),
Windows Session 0 isolation blocks keyboard hooks inside that service from reading
desktop keystrokes. Running this lightweight helper in interactive Session 1 forwards
global Ctrl+Q press/release gestures from ANY focused window directly to Quince's
local control API (`http://127.0.0.5:10000/ptt/start` & `/ptt/stop`).
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import queue
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from src.input.hotkey import PushToTalkHotkey
from src.logging_setup import configure_logging, get_logger

logger = get_logger("hotkey_bridge")

_MUTEX_NAME = "Local\\QuinceUniversalCtrlQBridge"


def _acquire_single_instance_mutex() -> int | None:
    if sys.platform != "win32":
        return 1
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    err = ctypes.get_last_error()
    # ERROR_ALREADY_EXISTS = 183
    if err == 183:
        if handle:
            kernel32.CloseHandle(handle)
        return None
    return handle


def _post_ptt(base_url: str, endpoint: str, timeout: float = 2.0) -> tuple[bool, int]:
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}{endpoint}",
        data=b"{}",
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            data = json.loads(raw) if raw else {}
            return bool(isinstance(data, dict) and data.get("ok") is True), int(resp.status)
    except urllib.error.HTTPError as exc:
        return False, int(exc.code)
    except Exception:
        return False, 0


def _probe_ptt_supported(base_url: str, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/health", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
            return bool(isinstance(data, dict) and data.get("ptt_supported") is True)
    except Exception:
        return False


class UniversalHotkeyBridge:
    def __init__(self, base_url: str = "http://127.0.0.5:10000", record_key: str = "q") -> None:
        self.base_url = base_url.rstrip("/")
        self.record_key = record_key.lower().strip() or "q"
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._recording = False
        self._busy = False
        self._ptt_ready = _probe_ptt_supported(self.base_url)
        self._stop_event = threading.Event()
        self._hotkey = PushToTalkHotkey(
            record_key=self.record_key,
            on_should_start_recording=lambda: self._enqueue("start"),
            on_should_stop_recording=lambda: self._enqueue("stop"),
            on_should_interrupt_and_record=lambda: self._enqueue("start"),
            is_pipeline_busy=lambda: self._busy,
            is_playback_active=lambda: False,
            is_recording=lambda: self._recording,
            suppress_matched=lambda: self._ptt_ready,
        )

    def _enqueue(self, action: str) -> None:
        if action == "start":
            if self._recording:
                return
            self._recording = True
            self._busy = True
        elif action == "stop":
            if not self._recording:
                return
            self._recording = False
            self._busy = False
        self._queue.put(action)

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                action = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if action is None:
                break
            endpoint = "/ptt/start" if action == "start" else "/ptt/stop"
            ok, code = _post_ptt(self.base_url, endpoint)
            if ok:
                self._ptt_ready = True
                logger.info("Forwarded universal Ctrl+%s -> %s (200 OK)", self.record_key.upper(), endpoint)
            else:
                self._ptt_ready = False
                logger.warning(
                    "Quince PTT control not ready at %s%s (status=%d) — restart Quince service to activate desktop Ctrl+%s.",
                    self.base_url,
                    endpoint,
                    code,
                    self.record_key.upper(),
                )
                self._recording = False
                self._busy = False

    def run_forever(self) -> None:
        worker = threading.Thread(target=self._worker_loop, name="quince-ptt-dispatch", daemon=True)
        worker.start()
        self._hotkey.install()
        logger.info(
            "Quince Universal Hotkey Bridge active in desktop session (Ctrl+%s, ptt_ready=%s).",
            self.record_key.upper(),
            self._ptt_ready,
        )
        last_probe = time.monotonic()
        try:
            while not self._stop_event.is_set():
                time.sleep(0.5)
                probe_interval = 10.0 if self._ptt_ready else 3.0
                if time.monotonic() - last_probe >= probe_interval:
                    last_probe = time.monotonic()
                    self._ptt_ready = _probe_ptt_supported(self.base_url)
        except KeyboardInterrupt:
            pass
        finally:
            self._stop_event.set()
            self._hotkey.uninstall()
            self._queue.put(None)
            worker.join(timeout=2.0)


def main() -> None:
    root_dir = Path(__file__).resolve().parent
    os.chdir(root_dir)
    logs_dir = root_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    configure_logging(os.getenv("LOG_LEVEL", "INFO"))
    try:
        fh = logging.FileHandler(logs_dir / "hotkey_bridge.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        logging.getLogger().addHandler(fh)
    except Exception:
        pass

    mutex = _acquire_single_instance_mutex()
    if mutex is None:
        logger.info("QuinceUniversalCtrlQBridge is already running in this session; exiting duplicate.")
        return

    host = os.getenv("QUINCE_SERVER_HOST", "127.0.0.5")
    port = os.getenv("QUINCE_SERVER_PORT", "10000")
    key = os.getenv("PUSH_TO_TALK_HOTKEY", "ctrl+q").split("+")[-1].strip() or "q"
    bridge = UniversalHotkeyBridge(base_url=f"http://{host}:{port}", record_key=key)
    bridge.run_forever()


if __name__ == "__main__":
    main()
