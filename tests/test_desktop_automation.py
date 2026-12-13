from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import pytest

from quince_mcp.tools.desktop import uia
from quince_mcp.tool_tree import TOOL_TREE


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows UI Automation requires Windows")


_CONTROLLED_APP_SCRIPT = """
import ctypes
import win32con
import win32gui

wc = win32gui.WNDCLASS()
wc.lpszClassName = "QuinceControlledTestClass"
wc.hbrBackground = win32con.COLOR_WINDOW + 1

edits = {}
status_hwnd = 0

def wnd_proc(hwnd, msg, wparam, lparam):
    if msg == win32con.WM_COMMAND:
        ctrl_id = wparam & 0xFFFF
        if ctrl_id == 102:
            txt = win32gui.GetWindowText(edits["input"])
            win32gui.SetWindowText(status_hwnd, "Status: Applied " + txt)
    elif msg == win32con.WM_DESTROY:
        win32gui.PostQuitMessage(0)
        return 0
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

wc.lpfnWndProc = wnd_proc
atom = win32gui.RegisterClass(wc)
hwnd = win32gui.CreateWindowEx(
    0, atom, "QuinceControlledTestApp",
    win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
    120, 120, 440, 260, 0, 0, 0, None,
)
edits["input"] = win32gui.CreateWindowEx(
    win32con.WS_EX_CLIENTEDGE, "EDIT", "",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_TABSTOP | 0x0080,
    20, 20, 260, 28, hwnd, 101, 0, None,
)
win32gui.CreateWindowEx(
    0, "BUTTON", "Apply Action",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.BS_PUSHBUTTON | win32con.WS_TABSTOP,
    20, 60, 140, 32, hwnd, 102, 0, None,
)
win32gui.CreateWindowEx(
    0, "BUTTON", "Enable Option",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.BS_AUTOCHECKBOX | win32con.WS_TABSTOP,
    20, 105, 160, 24, hwnd, 103, 0, None,
)
status_hwnd = win32gui.CreateWindowEx(
    0, "STATIC", "Status: Ready",
    win32con.WS_CHILD | win32con.WS_VISIBLE,
    20, 145, 360, 24, hwnd, 104, 0, None,
)
win32gui.UpdateWindow(hwnd)
print(f"READY:{hwnd}", flush=True)
win32gui.PumpMessages()
"""


def _spawn_controlled_window() -> tuple[subprocess.Popen[str], int]:
    proc = subprocess.Popen(
        [sys.executable, "-c", _CONTROLLED_APP_SCRIPT],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        line = proc.stdout.readline().strip()
        if line.startswith("READY:"):
            return proc, int(line.split(":", 1)[1])
        if proc.poll() is not None:
            break
    proc.terminate()
    pytest.skip("Controlled Win32 test window could not initialize in this session")


def test_desktop_tools_registered_in_tool_tree() -> None:
    expected = [
        "root--desktop",
        "root--desktop--get-ui-tree",
        "root--desktop--find-ui-elements",
        "root--desktop--get-ui-element",
        "root--desktop--wait-for-element",
        "root--desktop--take-window-screenshot",
        "root--desktop--invoke-element",
        "root--desktop--set-element-value",
        "root--desktop--toggle-element",
        "root--desktop--select-element-option",
        "root--desktop--send-keys",
        "root--desktop--scroll-window",
        "root--desktop--focus-window",
        "root--desktop--window-state",
        "root--desktop--move-resize-window",
        "root--desktop--close-window",
    ]
    for tid in expected:
        assert tid in TOOL_TREE


def test_controlled_local_app_uia_lifecycle_screenshot_and_stale_ref(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proc, hwnd = _spawn_controlled_window()
    try:
        focus = uia.focus_window(hwnd=hwnd)
        assert focus["ok"] is True, f"focus_window failed: {focus}"

        tree = uia.get_ui_tree(hwnd=hwnd, max_depth=4, max_elements=80)
        assert tree["ok"] is True
        assert tree["element_count"] >= 3

        edits = uia.find_ui_elements(role="Edit", hwnd=hwnd)
        assert edits["ok"] is True and edits["count"] >= 1
        edit_ref = edits["elements"][0]["ref_id"]

        btns = uia.find_ui_elements(query="Apply Action", role="Button", hwnd=hwnd)
        assert btns["ok"] is True and btns["count"] >= 1
        btn_ref = btns["elements"][0]["ref_id"]

        inspected = uia.get_ui_element(btn_ref)
        assert inspected["ok"] is True
        assert "Apply Action" in inspected["name"]

        set_res = uia.set_element_value(edit_ref, "UIAWorks", clear_first=True)
        assert set_res["ok"] is True

        inv_res = uia.invoke_element(btn_ref)
        assert inv_res["ok"] is True

        waited = uia.wait_for_element(query="Status: Applied UIAWorks", hwnd=hwnd, timeout_seconds=3.0)
        assert waited["ok"] is True and waited["found"] is True

        missing_wait = uia.wait_for_element(query="NonExistentControlXYZ", hwnd=hwnd, timeout_seconds=0.3, poll_interval=0.1)
        assert missing_wait["ok"] is False and missing_wait["error"] == "timeout"

        moved = uia.move_resize_window(x=140, y=140, width=480, height=300, hwnd=hwnd)
        assert moved["ok"] is True
        assert moved["rect"]["width"] == 480

        # Redirect Pictures/Screenshots under tmp_path for test cleanliness
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        shot = uia.take_window_screenshot(hwnd=hwnd, filename="controlled_win.png")
        assert shot["ok"] is True
        shot_path = Path(shot["path"])
        assert shot_path.exists()
        assert shot_path.read_bytes()[:4] == b"\x89PNG"

        closed = uia.close_window(hwnd=hwnd)
        assert closed["ok"] is True
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=5)

    # After closing target window, old element ref MUST cleanly report stale_element_ref
    stale = uia.get_ui_element(btn_ref)
    assert stale["ok"] is False
    assert stale["error"] == "stale_element_ref"


def test_desktop_refuses_uac_elevated_window_and_password_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    # Elevated target window (High integrity RID 0x3000) while caller is Medium (0x2000) must refuse cleanly
    monkeypatch.setattr(uia.win32gui, "IsWindow", lambda _h: True)
    monkeypatch.setattr(uia.win32process, "GetWindowThreadProcessId", lambda _h: (1, 9999))
    monkeypatch.setattr(
        uia,
        "_get_process_integrity_rid",
        lambda pid: 0x3000 if pid == 9999 else 0x2000,
    )
    ok, msg = uia._check_window_accessible(123456)
    assert ok is False
    assert "elevat" in (msg or "").lower()

    # Password field safeguard in set_element_value
    class _FakePasswordEl:
        CurrentIsPassword = True
        CurrentIsEnabled = True

    monkeypatch.setattr(uia, "_get_uia_client", lambda: (object(), object()))
    monkeypatch.setattr(
        uia,
        "_resolve_uia_element_from_ref",
        lambda _c, _m, _r: (
            _FakePasswordEl(),
            uia.ElementRefEntry("d1", 1, (1,), "Password", 50004, "Edit", "pwd", 1, time.time()),
            None,
        ),
    )
    pw_res = uia.set_element_value("d1", "supersecret")
    assert pw_res["ok"] is False
    assert pw_res["error"] == "password_field_blocked"
