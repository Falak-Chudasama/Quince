"""Windows UI Automation (UIA) accessibility-first desktop engine for Quince.

Runs strictly at the caller's normal user privilege level (no UAC / UIPI /
Secure Desktop bypass). Maintains session-scoped element references with
HWND + RuntimeId + generation staleness validation.
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import struct
import threading
import time
from typing import Any
import zlib

if os.name == "nt":
    import comtypes
    import comtypes.client
    import win32api
    import win32con
    import win32gui
    import win32process
    import win32ui
else:  # pragma: no cover - non-Windows typing/import safety
    comtypes = None
    win32api = None
    win32con = None
    win32gui = None
    win32process = None
    win32ui = None


# ---------------------------------------------------------------------------
# UIA ControlType ID -> friendly role name mapping
# ---------------------------------------------------------------------------

CONTROL_TYPE_NAMES: dict[int, str] = {
    50000: "Button",
    50001: "Calendar",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50006: "Image",
    50007: "ListItem",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50011: "MenuItem",
    50012: "ProgressBar",
    50013: "RadioButton",
    50014: "ScrollBar",
    50015: "Slider",
    50016: "Spinner",
    50017: "StatusBar",
    50018: "Tab",
    50019: "TabItem",
    50020: "Text",
    50021: "ToolBar",
    50022: "ToolTip",
    50023: "Tree",
    50024: "TreeItem",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "DataGrid",
    50029: "DataItem",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Separator",
}

ROLE_TO_CONTROL_TYPE: dict[str, int] = {
    name.lower(): cid for cid, name in CONTROL_TYPE_NAMES.items()
}

_INTERACTIVE_CONTROL_TYPES = {
    50000,  # Button
    50002,  # CheckBox
    50003,  # ComboBox
    50004,  # Edit
    50005,  # Hyperlink
    50007,  # ListItem
    50011,  # MenuItem
    50013,  # RadioButton
    50015,  # Slider
    50016,  # Spinner
    50019,  # TabItem
    50024,  # TreeItem
    50030,  # Document
    50031,  # SplitButton
}


# ---------------------------------------------------------------------------
# Win32 SendInput & Integrity helpers
# ---------------------------------------------------------------------------

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

_TOKEN_QUERY = 0x0008
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_INTEGRITY_LEVEL = 25
_SECURITY_MANDATORY_HIGH_RID = 0x00003000

if os.name == "nt":
    ULONG_PTR = ctypes.POINTER(ctypes.c_ulong)

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("ii", _INPUT_UNION)]

    class _SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Sid", wintypes.LPVOID), ("Attributes", wintypes.DWORD)]

    class _TOKEN_MANDATORY_LABEL(ctypes.Structure):
        _fields_ = [("Label", _SID_AND_ATTRIBUTES)]


_KEY_NAME_TO_VK: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "menu": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "lwin": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "back": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
}


class _ComScope:
    """Thread-safe COM apartment scope helper."""

    def __enter__(self) -> None:
        if comtypes is not None:
            comtypes.CoInitialize()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if comtypes is not None:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


def _get_uia_client() -> tuple[Any, Any]:
    if comtypes is None:
        raise RuntimeError("Windows UI Automation requires Windows")
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as uia_mod  # type: ignore

    client = comtypes.client.CreateObject(
        uia_mod.CUIAutomation,
        interface=uia_mod.IUIAutomation,
    )
    return client, uia_mod


# ---------------------------------------------------------------------------
# Session-scoped element reference registry
# ---------------------------------------------------------------------------


@dataclass
class ElementRefEntry:
    ref_id: str
    hwnd: int
    runtime_id: tuple[int, ...]
    name: str
    control_type_id: int
    role: str
    automation_id: str
    generation: int
    created_at: float


class DesktopRefRegistry:
    """Session-scoped registry tracking element references and staleness."""

    def __init__(self, max_entries: int = 800, max_generations: int = 12) -> None:
        self._lock = threading.Lock()
        self._counter = 0
        self._generation = 0
        self._max_entries = max_entries
        self._max_generations = max_generations
        self._entries: dict[str, ElementRefEntry] = {}

    def bump_generation(self) -> int:
        with self._lock:
            self._generation += 1
            cutoff = self._generation - self._max_generations
            stale_keys = [
                k for k, v in self._entries.items() if v.generation < cutoff
            ]
            for key in stale_keys:
                self._entries.pop(key, None)
            return self._generation

    def register(
        self,
        hwnd: int,
        runtime_id: tuple[int, ...],
        name: str,
        control_type_id: int,
        role: str,
        automation_id: str,
        generation: int,
    ) -> str:
        with self._lock:
            self._counter += 1
            ref_id = f"d{self._counter}"
            self._entries[ref_id] = ElementRefEntry(
                ref_id=ref_id,
                hwnd=hwnd,
                runtime_id=runtime_id,
                name=name,
                control_type_id=control_type_id,
                role=role,
                automation_id=automation_id,
                generation=generation,
                created_at=time.time(),
            )
            if len(self._entries) > self._max_entries:
                oldest = sorted(
                    self._entries.items(), key=lambda kv: kv[1].created_at
                )[: len(self._entries) - self._max_entries]
                for key, _ in oldest:
                    self._entries.pop(key, None)
            return ref_id

    def get(self, ref_id: str) -> ElementRefEntry | None:
        with self._lock:
            return self._entries.get(ref_id)

    def invalidate(self, ref_id: str) -> None:
        with self._lock:
            self._entries.pop(ref_id, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._generation += 1


_REF_REGISTRY = DesktopRefRegistry()


# ---------------------------------------------------------------------------
# Window resolution & UIPI / Secure-Desktop guards
# ---------------------------------------------------------------------------


def _get_process_integrity_rid(pid: int) -> int | None:
    if os.name != "nt" or pid <= 0:
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.GetSidSubAuthorityCount.argtypes = [wintypes.LPVOID]
    advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    advapi32.GetSidSubAuthority.argtypes = [wintypes.LPVOID, wintypes.DWORD]
    advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

    proc = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not proc:
        return -1  # Likely elevated / protected process
    token = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(proc, _TOKEN_QUERY, ctypes.byref(token)):
            return -1
        size = wintypes.DWORD(0)
        advapi32.GetTokenInformation(
            token, _TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(size)
        )
        if size.value == 0:
            return None
        buf = (ctypes.c_byte * size.value)()
        if not advapi32.GetTokenInformation(
            token, _TOKEN_INTEGRITY_LEVEL, buf, size, ctypes.byref(size)
        ):
            return None
        tml = ctypes.cast(buf, ctypes.POINTER(_TOKEN_MANDATORY_LABEL)).contents
        sub_count_ptr = advapi32.GetSidSubAuthorityCount(wintypes.LPVOID(tml.Label.Sid))
        if not sub_count_ptr:
            return None
        sub_count = sub_count_ptr.contents.value
        if sub_count < 1:
            return None
        rid_ptr = advapi32.GetSidSubAuthority(wintypes.LPVOID(tml.Label.Sid), sub_count - 1)
        return int(rid_ptr.contents.value)
    finally:
        if token:
            kernel32.CloseHandle(token)
        kernel32.CloseHandle(proc)


def _check_window_accessible(hwnd: int) -> tuple[bool, str | None]:
    """Ensure Quince does not attempt to bypass UAC/UIPI or Secure Desktop."""
    if os.name != "nt":
        return False, "Desktop automation requires Windows"
    if not hwnd or not win32gui.IsWindow(hwnd):
        return False, "Target window no longer exists"

    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
    except Exception:
        return False, "Could not inspect target window process"

    rid = _get_process_integrity_rid(pid)
    my_rid = _get_process_integrity_rid(os.getpid())
    if rid == -1:
        return (
            False,
            "Target window runs at higher privilege (UAC/UIPI); Quince will not elevate or bypass Windows security boundaries.",
        )
    if (
        rid is not None
        and my_rid is not None
        and rid >= _SECURITY_MANDATORY_HIGH_RID
        and my_rid < rid
    ):
        return (
            False,
            "Target window is elevated (High/System integrity); UIPI interaction is refused.",
        )
    return True, None


def _resolve_target_hwnd(
    window_title: str | None = None,
    hwnd: int | None = None,
    require_explicit: bool = False,
) -> tuple[int | None, str | None, str | None]:
    """Resolve a visible top-level HWND by handle, title substring, or foreground."""
    if os.name != "nt":
        return None, None, "Desktop automation requires Windows"

    if hwnd is not None:
        if not win32gui.IsWindow(hwnd):
            return None, None, f"Window handle {hwnd} does not exist"
        return hwnd, win32gui.GetWindowText(hwnd) or "", None

    if window_title:
        needle = window_title.strip().lower()
        exact_matches: list[tuple[int, str]] = []
        partial_matches: list[tuple[int, str]] = []

        def _enum_cb(h: int, _: Any) -> None:
            if not win32gui.IsWindowVisible(h):
                return
            title = (win32gui.GetWindowText(h) or "").strip()
            if not title:
                return
            lowered = title.lower()
            if lowered == needle:
                exact_matches.append((h, title))
            elif needle in lowered:
                partial_matches.append((h, title))

        win32gui.EnumWindows(_enum_cb, None)
        matches = exact_matches or partial_matches
        if not matches:
            return None, None, f"No open window matching '{window_title}'"
        return matches[0][0], matches[0][1], None

    if require_explicit:
        return None, None, "Explicit window_title or hwnd is required"

    fg = win32gui.GetForegroundWindow()
    if not fg or not win32gui.IsWindow(fg):
        return None, None, "No active foreground window found"
    return fg, win32gui.GetWindowText(fg) or "", None


# ---------------------------------------------------------------------------
# Element extraction & RuntimeId helpers
# ---------------------------------------------------------------------------


def _safe_runtime_id(el: Any) -> tuple[int, ...]:
    try:
        rid = el.GetRuntimeId()
        if rid:
            return tuple(int(x) for x in rid)
    except Exception:
        pass
    return ()


def _safe_rect(el: Any) -> dict[str, int] | None:
    try:
        rect = el.CurrentBoundingRectangle
        return {
            "left": int(rect.left),
            "top": int(rect.top),
            "right": int(rect.right),
            "bottom": int(rect.bottom),
            "width": max(0, int(rect.right - rect.left)),
            "height": max(0, int(rect.bottom - rect.top)),
        }
    except Exception:
        return None


def _serialize_element(
    el: Any,
    uia_mod: Any,
    hwnd: int,
    generation: int,
    register_ref: bool = True,
    depth: int = 0,
) -> dict[str, Any]:
    ct_id = int(getattr(el, "CurrentControlType", 0) or 0)
    role = CONTROL_TYPE_NAMES.get(ct_id, f"Control({ct_id})")
    name = (getattr(el, "CurrentName", "") or "").strip()
    auto_id = (getattr(el, "CurrentAutomationId", "") or "").strip()
    is_enabled = bool(getattr(el, "CurrentIsEnabled", True))
    is_offscreen = bool(getattr(el, "CurrentIsOffscreen", False))
    is_password = bool(getattr(el, "CurrentIsPassword", False))
    runtime_id = _safe_runtime_id(el)

    value: str | None = None
    if is_password:
        value = "<REDACTED_PASSWORD>"
    else:
        try:
            vp_raw = el.GetCurrentPattern(uia_mod.UIA_ValuePatternId)
            if vp_raw:
                vp = vp_raw.QueryInterface(uia_mod.IUIAutomationValuePattern)
                raw_val = vp.CurrentValue
                if raw_val is not None:
                    value = str(raw_val)[:300]
        except Exception:
            pass

    toggle_state: str | None = None
    try:
        tp_raw = el.GetCurrentPattern(uia_mod.UIA_TogglePatternId)
        if tp_raw:
            tp = tp_raw.QueryInterface(uia_mod.IUIAutomationTogglePattern)
            state_map = {0: "off", 1: "on", 2: "indeterminate"}
            toggle_state = state_map.get(int(tp.CurrentToggleState), "unknown")
    except Exception:
        pass

    supported_patterns: list[str] = []
    for pat_id, label in (
        (uia_mod.UIA_InvokePatternId, "invoke"),
        (uia_mod.UIA_ValuePatternId, "value"),
        (uia_mod.UIA_TogglePatternId, "toggle"),
        (uia_mod.UIA_SelectionItemPatternId, "select"),
        (uia_mod.UIA_ExpandCollapsePatternId, "expand_collapse"),
        (uia_mod.UIA_ScrollPatternId, "scroll"),
    ):
        try:
            if el.GetCurrentPattern(pat_id):
                supported_patterns.append(label)
        except Exception:
            pass

    ref_id = ""
    if register_ref:
        ref_id = _REF_REGISTRY.register(
            hwnd=hwnd,
            runtime_id=runtime_id,
            name=name,
            control_type_id=ct_id,
            role=role,
            automation_id=auto_id,
            generation=generation,
        )

    item: dict[str, Any] = {
        "ref_id": ref_id,
        "role": role,
        "name": name,
        "automation_id": auto_id,
        "enabled": is_enabled,
        "offscreen": is_offscreen,
        "is_password": is_password,
        "patterns": supported_patterns,
        "depth": depth,
    }
    if value is not None:
        item["value"] = value
    if toggle_state is not None:
        item["toggle_state"] = toggle_state
    rect = _safe_rect(el)
    if rect is not None:
        item["rect"] = rect
    return item


def _resolve_uia_element_from_ref(
    client: Any,
    uia_mod: Any,
    ref_id: str,
) -> tuple[Any | None, ElementRefEntry | None, str | None]:
    entry = _REF_REGISTRY.get(ref_id)
    if entry is None:
        return None, None, f"stale_element_ref: unknown or expired reference '{ref_id}'"

    if not win32gui.IsWindow(entry.hwnd):
        _REF_REGISTRY.invalidate(ref_id)
        return None, entry, f"stale_element_ref: window for '{ref_id}' was closed"

    ok, err = _check_window_accessible(entry.hwnd)
    if not ok:
        return None, entry, err

    try:
        win_el = client.ElementFromHandle(entry.hwnd)
    except Exception as exc:
        _REF_REGISTRY.invalidate(ref_id)
        return None, entry, f"stale_element_ref: window handle unavailable ({exc})"

    # Primary resolution: exact RuntimeId match within the same HWND
    if entry.runtime_id:
        try:
            cond = client.CreatePropertyCondition(
                uia_mod.UIA_RuntimeIdPropertyId, list(entry.runtime_id)
            )
            found = win_el.FindFirst(uia_mod.TreeScope_Subtree, cond)
            if found:
                return found, entry, None
        except Exception:
            pass

    # Fallback validation: if RuntimeId wasn't exposed cleanly, do NOT blindly match wrong controls;
    # require exact ControlType + AutomationId match when AutomationId is non-empty.
    if entry.automation_id:
        try:
            c_ct = client.CreatePropertyCondition(
                uia_mod.UIA_ControlTypePropertyId, entry.control_type_id
            )
            c_aid = client.CreatePropertyCondition(
                uia_mod.UIA_AutomationIdPropertyId, entry.automation_id
            )
            cond = client.CreateAndCondition(c_ct, c_aid)
            found = win_el.FindFirst(uia_mod.TreeScope_Subtree, cond)
            if found:
                found_name = (getattr(found, "CurrentName", "") or "").strip()
                if not entry.name or found_name == entry.name:
                    return found, entry, None
        except Exception:
            pass

    _REF_REGISTRY.invalidate(ref_id)
    return None, entry, f"stale_element_ref: control '{ref_id}' ({entry.role} '{entry.name}') is no longer present in window"


# ---------------------------------------------------------------------------
# Public UIA operations (Observation / Interaction / Window Management)
# ---------------------------------------------------------------------------


def get_ui_tree(
    window_title: str | None = None,
    hwnd: int | None = None,
    max_depth: int = 4,
    max_elements: int = 120,
) -> dict[str, Any]:
    """Retrieve structured accessibility tree for the target or foreground window."""
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}

    target_hwnd, title, err = _resolve_target_hwnd(window_title=window_title, hwnd=hwnd)
    if err or target_hwnd is None:
        return {"ok": False, "error": "window_not_found", "message": err or "Window not found"}

    ok, uipi_err = _check_window_accessible(target_hwnd)
    if not ok:
        return {"ok": False, "error": "elevated_window_blocked", "message": uipi_err}

    max_depth = max(1, min(int(max_depth), 10))
    max_elements = max(1, min(int(max_elements), 300))

    with _ComScope():
        client, uia_mod = _get_uia_client()
        generation = _REF_REGISTRY.bump_generation()
        win_el = client.ElementFromHandle(target_hwnd)
        walker = client.ControlViewWalker

        elements: list[dict[str, Any]] = []
        truncated = False

        def _walk(node: Any, depth: int) -> None:
            nonlocal truncated
            if not node or len(elements) >= max_elements:
                if len(elements) >= max_elements:
                    truncated = True
                return
            info = _serialize_element(
                node, uia_mod, target_hwnd, generation, register_ref=True, depth=depth
            )
            elements.append(info)
            if depth >= max_depth:
                return
            try:
                child = walker.GetFirstChildElement(node)
            except Exception:
                child = None
            while bool(child):
                if len(elements) >= max_elements:
                    truncated = True
                    return
                _walk(child, depth + 1)
                try:
                    child = walker.GetNextSiblingElement(child)
                except Exception:
                    child = None

        _walk(win_el, 0)

        focused_info: dict[str, Any] | None = None
        try:
            focused = client.GetFocusedElement()
            if focused:
                focused_info = _serialize_element(
                    focused, uia_mod, target_hwnd, generation, register_ref=True, depth=-1
                )
        except Exception:
            pass

    return {
        "ok": True,
        "hwnd": int(target_hwnd),
        "window_title": title,
        "generation": generation,
        "element_count": len(elements),
        "truncated": truncated,
        "focused_element": focused_info,
        "elements": elements,
    }


def find_ui_elements(
    query: str | None = None,
    role: str | None = None,
    automation_id: str | None = None,
    window_title: str | None = None,
    hwnd: int | None = None,
    interactive_only: bool = False,
    max_results: int = 30,
) -> dict[str, Any]:
    """Find controls in a window by accessible name substring, role, or AutomationId."""
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}

    target_hwnd, title, err = _resolve_target_hwnd(window_title=window_title, hwnd=hwnd)
    if err or target_hwnd is None:
        return {"ok": False, "error": "window_not_found", "message": err or "Window not found"}

    ok, uipi_err = _check_window_accessible(target_hwnd)
    if not ok:
        return {"ok": False, "error": "elevated_window_blocked", "message": uipi_err}

    max_results = max(1, min(int(max_results), 100))
    role_id = ROLE_TO_CONTROL_TYPE.get(role.strip().lower()) if role else None
    query_lower = (query or "").strip().lower()
    aid_lower = (automation_id or "").strip().lower()

    with _ComScope():
        client, uia_mod = _get_uia_client()
        generation = _REF_REGISTRY.bump_generation()
        win_el = client.ElementFromHandle(target_hwnd)

        if role_id is not None:
            cond = client.CreatePropertyCondition(uia_mod.UIA_ControlTypePropertyId, role_id)
        else:
            cond = client.CreateTrueCondition()

        arr = win_el.FindAll(uia_mod.TreeScope_Subtree, cond)
        matches: list[dict[str, Any]] = []
        total = arr.Length if arr else 0
        for i in range(total):
            if len(matches) >= max_results:
                break
            el = arr.GetElement(i)
            ct_id = int(getattr(el, "CurrentControlType", 0) or 0)
            if interactive_only and ct_id not in _INTERACTIVE_CONTROL_TYPES:
                continue
            name = (getattr(el, "CurrentName", "") or "").strip()
            aid = (getattr(el, "CurrentAutomationId", "") or "").strip()
            if query_lower and query_lower not in name.lower() and query_lower not in aid.lower():
                continue
            if aid_lower and aid_lower != aid.lower():
                continue
            matches.append(
                _serialize_element(
                    el, uia_mod, target_hwnd, generation, register_ref=True, depth=0
                )
            )

    return {
        "ok": True,
        "hwnd": int(target_hwnd),
        "window_title": title,
        "generation": generation,
        "count": len(matches),
        "elements": matches,
    }


def get_ui_element(ref_id: str) -> dict[str, Any]:
    """Inspect a previously referenced element's live properties and check staleness."""
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}

    with _ComScope():
        client, uia_mod = _get_uia_client()
        el, entry, err = _resolve_uia_element_from_ref(client, uia_mod, ref_id)
        if err or el is None or entry is None:
            return {"ok": False, "error": "stale_element_ref", "message": err}
        data = _serialize_element(
            el, uia_mod, entry.hwnd, entry.generation, register_ref=False, depth=0
        )
        data["ref_id"] = ref_id
        data["ok"] = True
        return data


def wait_for_element(
    query: str | None = None,
    role: str | None = None,
    automation_id: str | None = None,
    window_title: str | None = None,
    hwnd: int | None = None,
    timeout_seconds: float = 5.0,
    poll_interval: float = 0.25,
) -> dict[str, Any]:
    """Wait until a matching UI control appears or timeout expires."""
    timeout_seconds = max(0.1, min(float(timeout_seconds), 30.0))
    poll_interval = max(0.1, min(float(poll_interval), 2.0))
    deadline = time.monotonic() + timeout_seconds

    while True:
        res = find_ui_elements(
            query=query,
            role=role,
            automation_id=automation_id,
            window_title=window_title,
            hwnd=hwnd,
            max_results=5,
        )
        if not res.get("ok") and res.get("error") in {"unsupported_os", "elevated_window_blocked"}:
            return res
        if res.get("ok") and res.get("count", 0) > 0:
            return {
                "ok": True,
                "found": True,
                "hwnd": res["hwnd"],
                "window_title": res["window_title"],
                "element": res["elements"][0],
            }
        if time.monotonic() >= deadline:
            return {
                "ok": False,
                "found": False,
                "error": "timeout",
                "message": f"Element matching query={query!r}, role={role!r}, automation_id={automation_id!r} did not appear within {timeout_seconds}s",
            }
        time.sleep(poll_interval)


def invoke_element(ref_id: str) -> dict[str, Any]:
    """Invoke a button or accessible control using UIA Invoke/Select/ExpandCollapse/Toggle."""
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}

    with _ComScope():
        client, uia_mod = _get_uia_client()
        el, entry, err = _resolve_uia_element_from_ref(client, uia_mod, ref_id)
        if err or el is None or entry is None:
            return {"ok": False, "error": "stale_element_ref", "message": err}

        if not bool(getattr(el, "CurrentIsEnabled", True)):
            return {
                "ok": False,
                "error": "element_disabled",
                "message": f"Control '{entry.name}' ({ref_id}) is disabled",
            }

        try:
            vp = el.GetCurrentPattern(uia_mod.UIA_InvokePatternId)
            if vp:
                vp.QueryInterface(uia_mod.IUIAutomationInvokePattern).Invoke()
                return {
                    "ok": True,
                    "ref_id": ref_id,
                    "pattern_used": "invoke",
                    "name": entry.name,
                    "role": entry.role,
                }
        except Exception:
            pass

        try:
            sp = el.GetCurrentPattern(uia_mod.UIA_SelectionItemPatternId)
            if sp:
                sp.QueryInterface(uia_mod.IUIAutomationSelectionItemPattern).Select()
                return {
                    "ok": True,
                    "ref_id": ref_id,
                    "pattern_used": "select",
                    "name": entry.name,
                    "role": entry.role,
                }
        except Exception:
            pass

        try:
            tp = el.GetCurrentPattern(uia_mod.UIA_TogglePatternId)
            if tp:
                tp_iface = tp.QueryInterface(uia_mod.IUIAutomationTogglePattern)
                tp_iface.Toggle()
                return {
                    "ok": True,
                    "ref_id": ref_id,
                    "pattern_used": "toggle",
                    "toggle_state": int(tp_iface.CurrentToggleState),
                    "name": entry.name,
                }
        except Exception:
            pass

        try:
            ep = el.GetCurrentPattern(uia_mod.UIA_ExpandCollapsePatternId)
            if ep:
                ec = ep.QueryInterface(uia_mod.IUIAutomationExpandCollapsePattern)
                if int(ec.CurrentExpandCollapseState) == 0:
                    ec.Expand()
                else:
                    ec.Collapse()
                return {
                    "ok": True,
                    "ref_id": ref_id,
                    "pattern_used": "expand_collapse",
                    "name": entry.name,
                }
        except Exception:
            pass

    return {
        "ok": False,
        "error": "pattern_not_supported",
        "message": f"Element '{entry.name}' ({entry.role}) does not support UIA Invoke/Select/Toggle/ExpandCollapse.",
    }


def set_element_value(ref_id: str, value: str, clear_first: bool = True) -> dict[str, Any]:
    """Set text in an editable control; strictly blocks password inputs."""
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}

    with _ComScope():
        client, uia_mod = _get_uia_client()
        el, entry, err = _resolve_uia_element_from_ref(client, uia_mod, ref_id)
        if err or el is None or entry is None:
            return {"ok": False, "error": "stale_element_ref", "message": err}

        if bool(getattr(el, "CurrentIsPassword", False)):
            return {
                "ok": False,
                "error": "password_field_blocked",
                "message": "Refusing to modify a password field programmatically.",
            }

        if not bool(getattr(el, "CurrentIsEnabled", True)):
            return {
                "ok": False,
                "error": "element_disabled",
                "message": f"Control '{entry.name}' is disabled.",
            }

        try:
            vp_raw = el.GetCurrentPattern(uia_mod.UIA_ValuePatternId)
            if vp_raw:
                vp = vp_raw.QueryInterface(uia_mod.IUIAutomationValuePattern)
                if bool(vp.CurrentIsReadOnly):
                    return {
                        "ok": False,
                        "error": "element_readonly",
                        "message": f"Control '{entry.name}' is read-only.",
                    }
                new_val = value if clear_first else f"{vp.CurrentValue or ''}{value}"
                vp.SetValue(new_val)
                return {
                    "ok": True,
                    "ref_id": ref_id,
                    "method": "ValuePattern.SetValue",
                    "length": len(new_val),
                }
        except Exception:
            pass

        # Accessible fallback for Edit / Document controls (e.g. modern Win11 Notepad):
        # focus element via UIA SetFocus() and emit Unicode SendInput.
        try:
            focus_window(hwnd=entry.hwnd)
            el.SetFocus()
            if clear_first:
                _send_key_chord("Ctrl+A")
                _send_key_chord("Backspace")
            _send_unicode_text(value)
            return {
                "ok": True,
                "ref_id": ref_id,
                "method": "SetFocus+SendInput",
                "length": len(value),
            }
        except Exception as exc:
            return {
                "ok": False,
                "error": "set_value_failed",
                "message": f"Could not set value on '{entry.name}': {exc}",
            }


def toggle_element(ref_id: str, target_state: str | None = None) -> dict[str, Any]:
    """Toggle a checkbox/switch, or set it specifically to 'on' or 'off'."""
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}

    with _ComScope():
        client, uia_mod = _get_uia_client()
        el, entry, err = _resolve_uia_element_from_ref(client, uia_mod, ref_id)
        if err or el is None or entry is None:
            return {"ok": False, "error": "stale_element_ref", "message": err}

        tp_raw = None
        try:
            tp_raw = el.GetCurrentPattern(uia_mod.UIA_TogglePatternId)
        except Exception:
            tp_raw = None

        if not tp_raw:
            return {
                "ok": False,
                "error": "pattern_not_supported",
                "message": f"Element '{entry.name}' does not support UIA TogglePattern.",
            }

        tp = tp_raw.QueryInterface(uia_mod.IUIAutomationTogglePattern)
        desired_map = {"off": 0, "on": 1}
        state_labels = {0: "off", 1: "on", 2: "indeterminate"}
        cur = int(tp.CurrentToggleState)
        if target_state and target_state.strip().lower() in desired_map:
            want = desired_map[target_state.strip().lower()]
            for _ in range(3):
                if int(tp.CurrentToggleState) == want:
                    break
                tp.Toggle()
            cur = int(tp.CurrentToggleState)
        else:
            tp.Toggle()
            cur = int(tp.CurrentToggleState)

        return {
            "ok": True,
            "ref_id": ref_id,
            "name": entry.name,
            "state": state_labels.get(cur, "unknown"),
        }


def select_element_option(
    ref_id: str,
    option_text: str | None = None,
    option_ref_id: str | None = None,
) -> dict[str, Any]:
    """Select an item inside a List/ComboBox/Tab or select a target SelectionItem ref."""
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}

    with _ComScope():
        client, uia_mod = _get_uia_client()

        if option_ref_id:
            opt_el, opt_entry, opt_err = _resolve_uia_element_from_ref(
                client, uia_mod, option_ref_id
            )
            if opt_err or opt_el is None or opt_entry is None:
                return {"ok": False, "error": "stale_element_ref", "message": opt_err}
            try:
                sp = opt_el.GetCurrentPattern(uia_mod.UIA_SelectionItemPatternId)
                if sp:
                    sp.QueryInterface(uia_mod.IUIAutomationSelectionItemPattern).Select()
                    return {"ok": True, "selected_ref": option_ref_id, "name": opt_entry.name}
            except Exception as exc:
                return {"ok": False, "error": "select_failed", "message": str(exc)}

        el, entry, err = _resolve_uia_element_from_ref(client, uia_mod, ref_id)
        if err or el is None or entry is None:
            return {"ok": False, "error": "stale_element_ref", "message": err}

        # Direct selection item
        if not option_text:
            try:
                sp = el.GetCurrentPattern(uia_mod.UIA_SelectionItemPatternId)
                if sp:
                    sp.QueryInterface(uia_mod.IUIAutomationSelectionItemPattern).Select()
                    return {"ok": True, "ref_id": ref_id, "name": entry.name}
            except Exception as exc:
                return {"ok": False, "error": "select_failed", "message": str(exc)}
            return {
                "ok": False,
                "error": "missing_option",
                "message": "Provide option_text or option_ref_id to choose from a container.",
            }

        # Expand ComboBox if needed before searching children
        try:
            ep = el.GetCurrentPattern(uia_mod.UIA_ExpandCollapsePatternId)
            if ep:
                ec = ep.QueryInterface(uia_mod.IUIAutomationExpandCollapsePattern)
                if int(ec.CurrentExpandCollapseState) == 0:
                    ec.Expand()
                    time.sleep(0.1)
        except Exception:
            pass

        needle = option_text.strip().lower()
        arr = el.FindAll(uia_mod.TreeScope_Subtree, client.CreateTrueCondition())
        total = arr.Length if arr else 0
        for i in range(total):
            child = arr.GetElement(i)
            cname = (getattr(child, "CurrentName", "") or "").strip()
            if cname and (cname.lower() == needle or needle in cname.lower()):
                try:
                    sp = child.GetCurrentPattern(uia_mod.UIA_SelectionItemPatternId)
                    if sp:
                        sp.QueryInterface(uia_mod.IUIAutomationSelectionItemPattern).Select()
                        return {"ok": True, "ref_id": ref_id, "selected": cname}
                    ip = child.GetCurrentPattern(uia_mod.UIA_InvokePatternId)
                    if ip:
                        ip.QueryInterface(uia_mod.IUIAutomationInvokePattern).Invoke()
                        return {"ok": True, "ref_id": ref_id, "selected": cname}
                except Exception as exc:
                    return {"ok": False, "error": "select_failed", "message": str(exc)}

        return {
            "ok": False,
            "error": "option_not_found",
            "message": f"Option '{option_text}' was not found inside '{entry.name}'.",
        }


def _send_vk_inputs(vk_codes: list[tuple[int, int]]) -> None:
    arr_type = INPUT * len(vk_codes)
    arr = arr_type()
    for i, (vk, flags) in enumerate(vk_codes):
        arr[i].type = INPUT_KEYBOARD
        arr[i].ii.ki.wVk = vk
        arr[i].ii.ki.wScan = 0
        arr[i].ii.ki.dwFlags = flags
    ctypes.windll.user32.SendInput(len(arr), arr, ctypes.sizeof(INPUT))


def _send_unicode_text(text: str) -> None:
    events: list[tuple[int, int]] = []
    for ch in text:
        if ch == "\n":
            events.append((0x0D, 0))
            events.append((0x0D, KEYEVENTF_KEYUP))
            continue
        code = ord(ch)
        events.append((code, KEYEVENTF_UNICODE))
        events.append((code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
    if not events:
        return
    arr_type = INPUT * len(events)
    arr = arr_type()
    for i, (code, flags) in enumerate(events):
        arr[i].type = INPUT_KEYBOARD
        if flags & KEYEVENTF_UNICODE:
            arr[i].ii.ki.wVk = 0
            arr[i].ii.ki.wScan = code
        else:
            arr[i].ii.ki.wVk = code
            arr[i].ii.ki.wScan = 0
        arr[i].ii.ki.dwFlags = flags
    ctypes.windll.user32.SendInput(len(arr), arr, ctypes.sizeof(INPUT))


def _send_key_chord(keys: str) -> None:
    parts = [p.strip() for p in keys.split("+") if p.strip()]
    vks: list[int] = []
    for part in parts:
        lower = part.lower()
        if lower in _KEY_NAME_TO_VK:
            vks.append(_KEY_NAME_TO_VK[lower])
        elif len(part) == 1:
            vk = ctypes.windll.user32.VkKeyScanW(ord(part)) & 0xFF
            if vk:
                vks.append(vk)
        else:
            raise ValueError(f"Unsupported key token: '{part}'")

    seq: list[tuple[int, int]] = [(vk, 0) for vk in vks]
    seq.extend((vk, KEYEVENTF_KEYUP) for vk in reversed(vks))
    _send_vk_inputs(seq)


def send_keys(
    keys: str,
    window_title: str | None = None,
    hwnd: int | None = None,
) -> dict[str, Any]:
    """Send keyboard shortcut chords (e.g. 'Ctrl+S', 'Alt+F4', 'Enter') or text."""
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}

    target_hwnd, title, err = _resolve_target_hwnd(window_title=window_title, hwnd=hwnd)
    if err or target_hwnd is None:
        return {"ok": False, "error": "window_not_found", "message": err or "Window not found"}

    ok, uipi_err = _check_window_accessible(target_hwnd)
    if not ok:
        return {"ok": False, "error": "elevated_window_blocked", "message": uipi_err}

    # Check if focused element inside target window is a password field before typing plain text
    with _ComScope():
        try:
            client, _ = _get_uia_client()
            focused = client.GetFocusedElement()
            if focused and bool(getattr(focused, "CurrentIsPassword", False)):
                return {
                    "ok": False,
                    "error": "password_field_blocked",
                    "message": "Refusing to send keys while focus is inside a password field.",
                }
        except Exception:
            pass

    if window_title or hwnd:
        focus_window(hwnd=target_hwnd)
        time.sleep(0.05)

    parts = [p.strip().lower() for p in keys.split("+") if p.strip()]
    is_chord = (
        len(parts) > 1
        or (len(parts) == 1 and parts[0] in _KEY_NAME_TO_VK)
    )
    try:
        if is_chord:
            _send_key_chord(keys)
            mode = "chord"
        else:
            _send_unicode_text(keys)
            mode = "text"
    except Exception as exc:
        return {"ok": False, "error": "send_keys_failed", "message": str(exc)}

    return {
        "ok": True,
        "hwnd": int(target_hwnd),
        "window_title": title,
        "mode": mode,
        "keys": keys,
    }


def scroll_window(
    direction: str = "down",
    amount: int = 3,
    ref_id: str | None = None,
    window_title: str | None = None,
    hwnd: int | None = None,
) -> dict[str, Any]:
    """Scroll an accessible container via UIA ScrollPattern or WM_VSCROLL/mouse wheel fallback."""
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}

    direction_l = direction.strip().lower()
    if direction_l not in {"up", "down", "left", "right"}:
        return {"ok": False, "error": "invalid_direction", "message": f"Unsupported direction: {direction}"}

    amount = max(1, min(int(amount), 20))

    with _ComScope():
        client, uia_mod = _get_uia_client()
        target_el = None
        target_hwnd = hwnd

        if ref_id:
            target_el, entry, err = _resolve_uia_element_from_ref(client, uia_mod, ref_id)
            if err or target_el is None or entry is None:
                return {"ok": False, "error": "stale_element_ref", "message": err}
            target_hwnd = entry.hwnd
        else:
            resolved_hwnd, _, err = _resolve_target_hwnd(window_title=window_title, hwnd=hwnd)
            if err or resolved_hwnd is None:
                return {"ok": False, "error": "window_not_found", "message": err}
            ok, uipi_err = _check_window_accessible(resolved_hwnd)
            if not ok:
                return {"ok": False, "error": "elevated_window_blocked", "message": uipi_err}
            target_hwnd = resolved_hwnd
            win_el = client.ElementFromHandle(target_hwnd)
            # Find first scrollable container inside window
            arr = win_el.FindAll(uia_mod.TreeScope_Subtree, client.CreateTrueCondition())
            for i in range(min(arr.Length if arr else 0, 80)):
                cand = arr.GetElement(i)
                try:
                    if cand.GetCurrentPattern(uia_mod.UIA_ScrollPatternId):
                        target_el = cand
                        break
                except Exception:
                    pass

        if target_el is not None:
            try:
                sp_raw = target_el.GetCurrentPattern(uia_mod.UIA_ScrollPatternId)
                if sp_raw:
                    sp = sp_raw.QueryInterface(uia_mod.IUIAutomationScrollPattern)
                    # ScrollAmount: LargeDecrement=0, SmallDecrement=1, NoAmount=2, LargeIncrement=3, SmallIncrement=4
                    h_amt, v_amt = 2, 2
                    if direction_l == "up":
                        v_amt = 1
                    elif direction_l == "down":
                        v_amt = 4
                    elif direction_l == "left":
                        h_amt = 1
                    elif direction_l == "right":
                        h_amt = 4
                    for _ in range(amount):
                        sp.Scroll(h_amt, v_amt)
                    return {
                        "ok": True,
                        "method": "ScrollPattern",
                        "direction": direction_l,
                        "amount": amount,
                    }
            except Exception:
                pass

    # Fallback: PageUp/PageDown/Arrow key to focused target window
    if target_hwnd:
        focus_window(hwnd=target_hwnd)
        key_map = {"up": "PageUp", "down": "PageDown", "left": "Left", "right": "Right"}
        for _ in range(min(amount, 5)):
            _send_key_chord(key_map[direction_l])
        return {
            "ok": True,
            "method": "KeyboardFallback",
            "direction": direction_l,
            "amount": min(amount, 5),
        }

    return {"ok": False, "error": "scroll_failed", "message": "No scrollable target found"}


# ---------------------------------------------------------------------------
# Window management & window screenshot fallback
# ---------------------------------------------------------------------------


def focus_window(window_title: str | None = None, hwnd: int | None = None) -> dict[str, Any]:
    target_hwnd, title, err = _resolve_target_hwnd(window_title=window_title, hwnd=hwnd)
    if err or target_hwnd is None:
        return {"ok": False, "error": "window_not_found", "message": err or "Window not found"}
    ok, uipi_err = _check_window_accessible(target_hwnd)
    if not ok:
        return {"ok": False, "error": "elevated_window_blocked", "message": uipi_err}

    if win32gui.IsIconic(target_hwnd):
        win32gui.ShowWindow(target_hwnd, win32con.SW_RESTORE)
    try:
        win32gui.SetForegroundWindow(target_hwnd)
    except Exception:
        # Windows foreground lock fallback: AttachThreadInput + BringWindowToTop
        attached = False
        fg_tid = 0
        cur_tid = 0
        try:
            fg = win32gui.GetForegroundWindow()
            cur_tid = win32api.GetCurrentThreadId()
            if fg and win32gui.IsWindow(fg):
                fg_tid, _ = win32process.GetWindowThreadProcessId(fg)
            if fg_tid and fg_tid != cur_tid:
                attached = bool(ctypes.windll.user32.AttachThreadInput(fg_tid, cur_tid, True))
            win32gui.ShowWindow(target_hwnd, win32con.SW_SHOW)
            win32gui.BringWindowToTop(target_hwnd)
            win32gui.SetForegroundWindow(target_hwnd)
        except Exception:
            try:
                _send_key_chord("Alt")
                win32gui.BringWindowToTop(target_hwnd)
                win32gui.SetForegroundWindow(target_hwnd)
            except Exception as exc:
                return {"ok": False, "error": "focus_failed", "message": str(exc)}
        finally:
            if attached and fg_tid and cur_tid:
                try:
                    ctypes.windll.user32.AttachThreadInput(fg_tid, cur_tid, False)
                except Exception:
                    pass

    return {"ok": True, "hwnd": int(target_hwnd), "window_title": title}


def window_state(
    state: str,
    window_title: str | None = None,
    hwnd: int | None = None,
) -> dict[str, Any]:
    target_hwnd, title, err = _resolve_target_hwnd(window_title=window_title, hwnd=hwnd)
    if err or target_hwnd is None:
        return {"ok": False, "error": "window_not_found", "message": err or "Window not found"}
    ok, uipi_err = _check_window_accessible(target_hwnd)
    if not ok:
        return {"ok": False, "error": "elevated_window_blocked", "message": uipi_err}

    state_l = state.strip().lower()
    cmd_map = {
        "maximize": win32con.SW_MAXIMIZE,
        "minimize": win32con.SW_MINIMIZE,
        "restore": win32con.SW_RESTORE,
    }
    if state_l not in cmd_map:
        return {"ok": False, "error": "invalid_state", "message": "state must be maximize, minimize, or restore"}

    win32gui.ShowWindow(target_hwnd, cmd_map[state_l])
    return {"ok": True, "hwnd": int(target_hwnd), "window_title": title, "state": state_l}


def move_resize_window(
    x: int | None = None,
    y: int | None = None,
    width: int | None = None,
    height: int | None = None,
    window_title: str | None = None,
    hwnd: int | None = None,
) -> dict[str, Any]:
    target_hwnd, title, err = _resolve_target_hwnd(window_title=window_title, hwnd=hwnd)
    if err or target_hwnd is None:
        return {"ok": False, "error": "window_not_found", "message": err or "Window not found"}
    ok, uipi_err = _check_window_accessible(target_hwnd)
    if not ok:
        return {"ok": False, "error": "elevated_window_blocked", "message": uipi_err}

    left, top, right, bottom = win32gui.GetWindowRect(target_hwnd)
    nx = left if x is None else int(x)
    ny = top if y is None else int(y)
    nw = (right - left) if width is None else max(120, int(width))
    nh = (bottom - top) if height is None else max(80, int(height))

    win32gui.MoveWindow(target_hwnd, nx, ny, nw, nh, True)
    return {
        "ok": True,
        "hwnd": int(target_hwnd),
        "window_title": title,
        "rect": {"x": nx, "y": ny, "width": nw, "height": nh},
    }


def close_window(window_title: str | None = None, hwnd: int | None = None) -> dict[str, Any]:
    """Close a specific window politely via WM_CLOSE (requires explicit window_title or hwnd)."""
    target_hwnd, title, err = _resolve_target_hwnd(
        window_title=window_title, hwnd=hwnd, require_explicit=True
    )
    if err or target_hwnd is None:
        return {"ok": False, "error": "window_not_found", "message": err or "Window not found"}
    ok, uipi_err = _check_window_accessible(target_hwnd)
    if not ok:
        return {"ok": False, "error": "elevated_window_blocked", "message": uipi_err}

    win32gui.PostMessage(target_hwnd, win32con.WM_CLOSE, 0, 0)
    return {"ok": True, "hwnd": int(target_hwnd), "window_title": title, "signal": "WM_CLOSE"}


def _encode_bgra_to_png(width: int, height: int, bgra: bytes) -> bytes:
    """Encode 32-bit BGRA bitmap buffer to a valid RGB PNG without Pillow."""
    # Convert BGRA bottom-up/top-down? CreateCompatibleBitmap + GetBitmapBits(True) returns top-down BGRA.
    stride = width * 4
    scanlines = bytearray()
    for row in range(height):
        scanlines.append(0)  # PNG filter type 0 (None)
        row_start = row * stride
        row_bytes = bgra[row_start : row_start + stride]
        # Convert B,G,R,A -> R,G,B
        rgb = bytearray(width * 3)
        rgb[0::3] = row_bytes[2::4]
        rgb[1::3] = row_bytes[1::4]
        rgb[2::3] = row_bytes[0::4]
        scanlines.extend(rgb)

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack("!I", len(payload)) + tag + payload + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(scanlines), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


def take_window_screenshot(
    window_title: str | None = None,
    hwnd: int | None = None,
    filename: str | None = None,
    include_base64: bool = False,
) -> dict[str, Any]:
    """Capture a PNG screenshot of a specific application window via GDI PrintWindow/BitBlt."""
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}

    target_hwnd, title, err = _resolve_target_hwnd(window_title=window_title, hwnd=hwnd)
    if err or target_hwnd is None:
        return {"ok": False, "error": "window_not_found", "message": err or "Window not found"}
    ok, uipi_err = _check_window_accessible(target_hwnd)
    if not ok:
        return {"ok": False, "error": "elevated_window_blocked", "message": uipi_err}

    if win32gui.IsIconic(target_hwnd):
        return {
            "ok": False,
            "error": "window_minimized",
            "message": f"Window '{title}' is minimized; restore it before capturing a screenshot.",
        }

    left, top, right, bottom = win32gui.GetWindowRect(target_hwnd)
    width = max(1, right - left)
    height = max(1, bottom - top)

    hwnd_dc = win32gui.GetWindowDC(target_hwnd)
    mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
    save_dc = mfc_dc.CreateCompatibleDC()
    bitmap = win32ui.CreateBitmap()
    try:
        bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        save_dc.SelectObject(bitmap)
        # PW_RENDERFULLCONTENT = 2 captures DWM / DirectComposition windows cleanly
        rendered = ctypes.windll.user32.PrintWindow(target_hwnd, save_dc.GetSafeHdc(), 2)
        if not rendered:
            desktop_dc = win32gui.GetDC(0)
            desktop_mfc = win32ui.CreateDCFromHandle(desktop_dc)
            try:
                save_dc.BitBlt((0, 0), (width, height), desktop_mfc, (left, top), win32con.SRCCOPY)
            finally:
                desktop_mfc.DeleteDC()
                win32gui.ReleaseDC(0, desktop_dc)

        bmp_str = bitmap.GetBitmapBits(True)
    finally:
        win32gui.DeleteObject(bitmap.GetHandle())
        save_dc.DeleteDC()
        mfc_dc.DeleteDC()
        win32gui.ReleaseDC(target_hwnd, hwnd_dc)

    png_bytes = _encode_bgra_to_png(width, height, bmp_str)

    pictures_dir = Path(os.environ.get("USERPROFILE", ".")) / "Pictures" / "Screenshots"
    pictures_dir.mkdir(parents=True, exist_ok=True)
    if not filename:
        filename = f"window_{target_hwnd}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
    else:
        filename = Path(filename).name
        if not filename.lower().endswith(".png"):
            filename += ".png"

    dest_path = pictures_dir / filename
    dest_path.write_bytes(png_bytes)

    result: dict[str, Any] = {
        "ok": True,
        "hwnd": int(target_hwnd),
        "window_title": title,
        "path": str(dest_path),
        "width": width,
        "height": height,
        "size_bytes": len(png_bytes),
    }
    if include_base64:
        result["image_base64"] = base64.b64encode(png_bytes).decode("ascii")
    return result
