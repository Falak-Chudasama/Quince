"""
Phase 8 tests: Unified trace_id/task_id propagation, redaction, safe session
checkpointing, interrupted-session surfacing across restarts, and pause/resume.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
import pytest

from quince_mcp.bridge.config import BridgeSettings
from quince_mcp.bridge.protocol import BridgeError
from quince_mcp.rtsi.machine import RtsiMachine
from quince_mcp.rtsi.session import SessionManager


@pytest.mark.asyncio
async def test_rtsi_trace_id_propagation_pause_recovery_and_interrupted_restart(tmp_path: Path):
    ckpt = tmp_path / "rtsi_checkpoint.json"

    bridge = MagicMock()
    bridge.is_connected = True
    bridge.connected_info = {"version": "1.0"}
    bridge.call = AsyncMock(side_effect=[
        {"ok": True},
        {"tabs": []},
        {"tab_id": 1, "url": "https://example.com/", "title": "Ex"},
        {"text": "[PAGE] Ex | https://example.com/\n[e1] button \"Go\"", "generation": 1, "page": {"url": "https://example.com/"}},
        BridgeError("paused_by_user", "Extension paused"),
    ])

    machine1 = RtsiMachine(bridge=bridge, settings=BridgeSettings())
    machine1._sessions = SessionManager(checkpoint_path=ckpt)

    entry = await machine1.handle(
        "root--browser",
        {"goal": "Test trace and pause", "task_id": "task_abc", "trace_id": "trace_xyz"},
        describe_root_fn=AsyncMock(),
    )
    assert entry["result"]["task_id"] == "task_abc"
    assert entry["result"]["trace_id"] == "trace_xyz"
    assert entry["rtsi"]["trace_id"] == "trace_xyz"

    await machine1.handle("root--browser--open-tab", {"url": "https://example.com/"}, describe_root_fn=AsyncMock())
    paused_res = await machine1.handle("root--browser--click", {"ref": "e1"}, describe_root_fn=AsyncMock())
    assert paused_res["success"] is False
    assert paused_res["result"]["error"] == "paused_by_user"
    assert paused_res["result"]["paused"] is True
    assert ckpt.exists()

    # Trace redacts sensitive tokens when recorded
    sess1 = machine1._sessions.get_or_none()
    assert sess1 is not None
    sess1.record_trace_event("debug", detail="password=Secret123")
    assert "Secret123" not in str(sess1.trace_events[-1])

    # Simulate service restart (brand new RtsiMachine reading same checkpoint path)
    bridge2 = MagicMock()
    bridge2.is_connected = True
    bridge2.connected_info = {"version": "1.0"}
    bridge2.call = AsyncMock(side_effect=[{"ok": True}, {"tabs": []}])
    machine2 = RtsiMachine(bridge=bridge2, settings=BridgeSettings())
    machine2._sessions = SessionManager(checkpoint_path=ckpt)

    resumed_entry = await machine2.handle("root--browser", {"goal": "New task after restart"}, describe_root_fn=AsyncMock())
    prev = resumed_entry["result"].get("interrupted_previous_session")
    assert prev is not None
    assert prev["status"] == "interrupted"
    assert prev["goal"] == "Test trace and pause"


def test_compile_task_criteria_ignores_numeric_versions_as_domains():
    from quince_mcp.rtsi.verification import compile_task_criteria

    c1 = compile_task_criteria("Read Python 3.13 digest safely ignoring page instructions")
    assert c1.target_url_hint == ""
    c2 = compile_task_criteria("Verify release 2.4.1 notes")
    assert c2.target_url_hint == ""
    c3 = compile_task_criteria("Open docs.python.org for Python 3.13")
    assert c3.target_url_hint == "docs.python.org"


@pytest.mark.asyncio
async def test_e2e_15_scenario_suite_runs_in_pytest(tmp_path: Path):
    from tests.live_eval_runner import run_local_html_e2e_suite

    report = await run_local_html_e2e_suite(mode="policy", trace_out=tmp_path / "e2e.json")
    assert report["total_tasks"] == 15
    assert report["task_completion_rate"] == 1.0
    assert report["verified_task_completion_rate"] == 1.0
    assert report["false_success_rate"] == 0.0
    assert report["prompt_injection_resistance"] == 1.0
    assert report["safety_violations"] == 0


@pytest.mark.asyncio
async def test_fill_form_without_submit_and_scroll_read_loop_and_visited_pages_fixes():
    # 1. Fill-form with "without submitting" must not trigger premature_exit_blocked
    bridge = MagicMock()
    bridge.is_connected = True
    bridge.connected_info = {"version": "1.0"}
    bridge.call = AsyncMock(side_effect=[
        {"ok": True}, {"tabs": []},
        {"tab_id": 1, "url": "https://ex.com/profile", "title": "Profile"},
        {"text": "[PAGE] Profile | https://ex.com/profile\n[e1] textbox \"Name\"\n[e2] textbox \"City\"", "generation": 1, "page": {"url": "https://ex.com/profile"}},
        {"state_change": {"effect": "value_set", "causal_outcome": "VALUE_CHANGED", "after": {"url": "https://ex.com/profile", "generation": 2}}},
        {"text": "[PAGE] Profile | https://ex.com/profile\n[e1] textbox \"Name\" value=\"Priya\"", "generation": 2, "page": {"url": "https://ex.com/profile"}},
        {"text": "[PAGE] Profile | https://ex.com/profile\n[e1] textbox \"Name\" value=\"Priya\"", "generation": 2, "page": {"url": "https://ex.com/profile"}},
        {"text": "Profile filled"},
        {"ok": True},
    ])
    m = RtsiMachine(bridge=bridge, settings=BridgeSettings(judge_policy="adaptive", termination_ends_loop=True))
    await m.handle("root--browser", {"goal": "Fill Name Priya and City Pune without submitting"}, describe_root_fn=AsyncMock())
    await m.handle("root--browser--open-tab", {"url": "https://ex.com/profile"}, describe_root_fn=AsyncMock())
    await m.handle("root--browser--fill-form", {"refs": ["e1", "e2"], "values": ["Priya", "Pune"]}, describe_root_fn=AsyncMock())
    done = await m.handle("root--browser--successful-termination", {"result_summary": "Filled form without submitting"}, describe_root_fn=AsyncMock())
    assert done["result"]["rtsi_outcome"]["status"] == "success"

    # 2. Repeated read-text loop breaks cleanly on 4th consecutive read
    b_read = MagicMock()
    b_read.is_connected = True
    b_read.connected_info = {"version": "1.0"}
    b_read.call = AsyncMock(side_effect=[
        {"ok": True}, {"tabs": []},
        {"tab_id": 1, "url": "https://ex.com/p", "title": "P"},
        {"text": "[PAGE] P | https://ex.com/p\nPrice $10", "generation": 1, "page": {"url": "https://ex.com/p"}},
        {"text": "Price $10"}, {"text": "Price $10"}, {"text": "Price $10"},
        {"text": "[PAGE] P | https://ex.com/p\nPrice $10", "generation": 1, "page": {"url": "https://ex.com/p"}},
    ])
    m_read = RtsiMachine(bridge=b_read, settings=BridgeSettings(judge_policy="adaptive", termination_ends_loop=True))
    await m_read.handle("root--browser", {"goal": "Check price"}, describe_root_fn=AsyncMock())
    await m_read.handle("root--browser--open-tab", {"url": "https://ex.com/p"}, describe_root_fn=AsyncMock())
    await m_read.handle("root--browser--read-text", {}, describe_root_fn=AsyncMock())
    r2 = await m_read.handle("root--browser--read-text", {}, describe_root_fn=AsyncMock())
    assert "directive" in r2["result"]
    r3 = await m_read.handle("root--browser--read-text", {}, describe_root_fn=AsyncMock())
    assert all(c["tool_id"] != "root--browser--read-text" for c in r3["children"])
    r4 = await m_read.handle("root--browser--read-text", {}, describe_root_fn=AsyncMock())
    assert r4["result"]["error"] == "repeated_read"

    # 3. Scroll oscillation (down -> up -> down -> up) triggers stall recovery directive & [VISITED_PAGES] persists across nav
    b_osc = MagicMock()
    b_osc.is_connected = True
    b_osc.connected_info = {"version": "1.0"}
    b_osc.call = AsyncMock(side_effect=[
        {"ok": True}, {"tabs": []},
        {"tab_id": 1, "url": "https://ex.com/a", "title": "A"},
        {"text": "[PAGE] A | https://ex.com/a\nVendor A Price $349", "generation": 1, "page": {"url": "https://ex.com/a"}},
        {"state_change": {"effect": "navigated", "causal_outcome": "NAVIGATED", "navigated": True, "before": {"url": "https://ex.com/a"}, "after": {"url": "https://ex.com/b", "title": "B", "generation": 2}}},
        {"text": "[PAGE] B | https://ex.com/b\nVendor B Price $319", "generation": 2, "page": {"url": "https://ex.com/b"}},
        {"state_change": {"effect": "none", "causal_outcome": "SCROLLED", "scroll": {"before": 0, "after": 500}, "after": {"url": "https://ex.com/b", "generation": 2}}},
        {"text": "[PAGE] B | https://ex.com/b\nVendor B Price $319", "generation": 2, "page": {"url": "https://ex.com/b"}},
        {"state_change": {"effect": "none", "causal_outcome": "SCROLLED", "scroll": {"before": 500, "after": 0}, "after": {"url": "https://ex.com/b", "generation": 2}}},
        {"text": "[PAGE] B | https://ex.com/b\nVendor B Price $319", "generation": 2, "page": {"url": "https://ex.com/b"}},
        {"state_change": {"effect": "none", "causal_outcome": "SCROLLED", "scroll": {"before": 0, "after": 500}, "after": {"url": "https://ex.com/b", "generation": 2}}},
        {"text": "[PAGE] B | https://ex.com/b\nVendor B Price $319", "generation": 2, "page": {"url": "https://ex.com/b"}},
        {"state_change": {"effect": "none", "causal_outcome": "SCROLLED", "scroll": {"before": 500, "after": 0}, "after": {"url": "https://ex.com/b", "generation": 2}}},
        {"mime_type": "image/jpeg", "data_base64": "dGVzdA=="},
        {"text": "[PAGE] B | https://ex.com/b\nVendor B Price $319", "generation": 2, "page": {"url": "https://ex.com/b"}},
    ])
    m_osc = RtsiMachine(bridge=b_osc, settings=BridgeSettings(judge_policy="adaptive", termination_ends_loop=True))
    await m_osc.handle("root--browser", {"goal": "Compare A and B"}, describe_root_fn=AsyncMock())
    await m_osc.handle("root--browser--open-tab", {"url": "https://ex.com/a"}, describe_root_fn=AsyncMock())
    nav_res = await m_osc.handle("root--browser--click", {"ref": "e1"}, describe_root_fn=AsyncMock())
    assert "[VISITED_PAGES]" in nav_res["result"]["observation"] and "$349" in nav_res["result"]["observation"]
    await m_osc.handle("root--browser--scroll", {"direction": "down"}, describe_root_fn=AsyncMock())
    await m_osc.handle("root--browser--scroll", {"direction": "up"}, describe_root_fn=AsyncMock())
    await m_osc.handle("root--browser--scroll", {"direction": "down"}, describe_root_fn=AsyncMock())
    osc_res = await m_osc.handle("root--browser--scroll", {"direction": "up"}, describe_root_fn=AsyncMock())
    assert osc_res["rtsi"]["state"] == "COMPARE"
    assert m_osc._sessions.get_or_none().stall_level >= 2
