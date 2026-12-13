"""
Benchmark & verification tests for RTSI judge policies (adaptive vs always vs merged)
and unified execution budgets.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
import pytest

from quince_mcp.bridge.config import BridgeSettings
from quince_mcp.rtsi.machine import RtsiMachine
from quince_mcp.rtsi.states import State


def _snap(url: str, title: str, text: str) -> dict:
    return {
        "text": f"[PAGE] {title} | {url}\n{text}",
        "generation": 1,
        "page": {"url": url, "title": title},
        "observation_meta": {"url": url, "title": title},
    }


def _sc(outcome: str, before: str, after: str, title: str) -> dict:
    navigated = outcome == "NAVIGATED"
    effect = "navigated" if navigated else ("dom_changed" if outcome == "DOM_UPDATED" else "none")
    return {
        "state_change": {
            "effect": effect,
            "causal_outcome": outcome,
            "navigated": navigated,
            "navigation_kind": "full" if navigated else "none",
            "before": {"url": before, "title": "Before"},
            "after": {"url": after, "title": title, "generation": 2},
            "no_visible_change": outcome == "NO_EFFECT",
            "wait": {"settled": True, "reason": "quiet", "elapsed_ms": 120},
        }
    }


@pytest.mark.asyncio
async def test_benchmark_adaptive_vs_always_and_merged_policy():
    # Multi-step browser search task measured under default adaptive vs always vs merged
    async def run_scenario(policy: str, merged: bool = False) -> tuple[int, str, dict]:
        side_effects = [
            {"ok": True},
            {"tabs": []},
            {"tab_id": 1, "url": "https://shop.example/", "title": "Shop"},
            _snap("https://shop.example/", "Shop", '[e1] searchbox "Search"'),
            _sc("NAVIGATED", "https://shop.example/", "https://shop.example/s?k=ssd", "Results"),
            _snap("https://shop.example/s?k=ssd", "Results", '[e2] link "SSD 1TB"'),
        ]
        if policy == "always":
            side_effects.append(_snap("https://shop.example/s?k=ssd", "Results", '[e2] link "SSD 1TB"'))
            if not merged:
                side_effects.append(_snap("https://shop.example/s?k=ssd", "Results", '[e2] link "SSD 1TB"'))
        side_effects.append(_snap("https://shop.example/s?k=ssd", "Results", '[e2] link "SSD 1TB"'))
        side_effects.append({"ok": True})

        bridge = MagicMock()
        bridge.is_connected = True
        bridge.connected_info = {"version": "1.0"}
        bridge.call = AsyncMock(side_effect=side_effects)

        settings = BridgeSettings(
            judge_policy=policy,
            merge_compare_judge=merged,
            termination_ends_loop=True,
        )
        m = RtsiMachine(bridge=bridge, settings=settings)
        calls = 0

        async def call_step(tid: str, args: dict):
            nonlocal calls
            calls += 1
            return await m.handle(tid, args, describe_root_fn=AsyncMock())

        await call_step("root--browser", {"goal": "Search Shop for ssd"})
        await call_step("root--browser--open-tab", {"url": "https://shop.example/"})
        await call_step("root--browser--type-text", {"ref": "e1", "text": "ssd", "submit": True})
        if policy == "always":
            if merged:
                term = await call_step(
                    "root--browser--record-comparison",
                    {
                        "comparison": "Searched for ssd and loaded results",
                        "next_decision": "successful-termination",
                        "decision_summary": "Found SSD 1TB",
                    },
                )
            else:
                await call_step("root--browser--record-comparison", {"comparison": "Loaded results"})
                term = await call_step("root--browser--successful-termination", {"result_summary": "Found SSD 1TB"})
        else:
            term = await call_step("root--browser--successful-termination", {"result_summary": "Found SSD 1TB"})

        return calls, term["result"]["rtsi_outcome"]["status"], term["result"]["rtsi_outcome"]

    adaptive_calls, adaptive_status, adaptive_outcome = await run_scenario("adaptive")
    merged_calls, merged_status, _ = await run_scenario("always", merged=True)
    always_calls, always_status, _ = await run_scenario("always", merged=False)

    assert adaptive_status == merged_status == always_status == "success"
    assert adaptive_outcome["completion_status"] == "completed"
    # Adaptive reduces inference hops relative to always (4 calls vs 5 calls here; 3x reduction per step)
    assert adaptive_calls < always_calls
    assert merged_calls < always_calls


@pytest.mark.asyncio
async def test_adaptive_never_skips_compare_on_no_effect_even_without_flag():
    bridge = MagicMock()
    bridge.is_connected = True
    bridge.connected_info = {"version": "1.0"}
    bridge.call = AsyncMock(return_value={"state_change": {"effect": "none", "wait": {"settled": True}}})

    settings = BridgeSettings()  # default must be adaptive
    assert settings.judge_policy == "adaptive"

    m = RtsiMachine(bridge=bridge, settings=settings)
    sess = m._sessions.begin()
    sess.state = State.DECIDE
    sess.tab_id = 1

    res = await m.handle("root--browser--click", {"ref": "e5"}, describe_root_fn=AsyncMock())
    assert sess.state == State.COMPARE
    assert res["rtsi"]["browser_actions"] == 1
    assert res["rtsi"]["internal_transitions"] >= 1
    assert res["rtsi"]["verification_reserved"] == 2
