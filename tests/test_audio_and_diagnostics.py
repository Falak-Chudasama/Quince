from __future__ import annotations

import os
from typing import Any

import pytest

from quince_mcp.tools.system import audio_devices, diagnostics
from quince_mcp.tool_tree import TOOL_TREE


def test_audio_and_diagnostics_registered_in_tool_tree() -> None:
    expected = [
        "root--system--audio",
        "root--system--audio--list-audio-devices",
        "root--system--audio--get-audio-device-state",
        "root--system--audio--get-default-input-device",
        "root--system--audio--get-default-output-device",
        "root--system--audio--set-default-input-device",
        "root--system--audio--set-default-output-device",
        "root--system--audio--set-microphone-mute",
        "root--system--diagnostics",
        "root--system--diagnostics--get-battery-health",
        "root--system--diagnostics--get-storage-health",
        "root--system--diagnostics--inspect-services",
        "root--system--diagnostics--inspect-scheduled-tasks",
    ]
    for tid in expected:
        assert tid in TOOL_TREE


@pytest.mark.skipif(os.name != "nt", reason="Core Audio requires Windows")
def test_audio_devices_live_readonly_and_safe_switch_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    listed = audio_devices.list_audio_devices("all")
    assert listed["ok"] is True
    assert listed["count"] >= 1

    def_out = audio_devices.get_default_output_device()
    assert def_out["ok"] is True
    assert def_out["device"]["is_default_output"] is True

    # Invalid/non-existent device ID must fail validation before COM call
    bad = audio_devices.set_default_output_device(device_id="{nonexistent-device-id}")
    assert bad["ok"] is False
    assert bad["error"] == "device_not_found"

    # Mock IPolicyConfig switching so real hardware endpoint doesn't change mid-test
    called_roles: list[tuple[str, int]] = []

    class _FakePolicyConfig:
        def SetDefaultEndpoint(self, dev_id: str, role: int) -> int:
            called_roles.append((dev_id, role))
            return 0

    monkeypatch.setattr(audio_devices.comtypes, "CoCreateInstance", lambda *_a, **_k: _FakePolicyConfig())
    monkeypatch.setattr(
        audio_devices,
        "list_audio_devices",
        lambda direction="all": {
            "ok": True,
            "count": 1,
            "devices": [
                {
                    "device_id": "dev-headset-1",
                    "name": "Headset Microphone (Test)",
                    "direction": "input",
                    "state": "active",
                    "is_default_output": False,
                    "is_default_input": False,
                }
            ],
        },
    )
    switched = audio_devices.set_default_input_device(device_name="Headset Microphone")
    assert switched["ok"] is True
    assert called_roles == [("dev-headset-1", 0), ("dev-headset-1", 1), ("dev-headset-1", 2)]


@pytest.mark.skipif(os.name != "nt", reason="Windows diagnostics require Windows")
def test_honest_diagnostics_live_and_no_fabrication(monkeypatch: pytest.MonkeyPatch) -> None:
    bat = diagnostics.get_battery_health()
    assert bat["ok"] is True
    assert "available" in bat

    storage = diagnostics.get_storage_health()
    assert storage["ok"] is True
    if storage.get("disks"):
        disk0 = storage["disks"][0]
        assert "smart_available" in disk0
        if not disk0["smart_available"]:
            assert disk0["smart_counters"] is None
            assert disk0["smart_note"]

    svcs = diagnostics.inspect_services(limit=5)
    assert svcs["ok"] is True and svcs["count"] <= 5

    tasks = diagnostics.inspect_scheduled_tasks(limit=5)
    assert tasks["ok"] is True and tasks["count"] <= 5

    # Ensure missing hardware counter never fabricates numbers
    monkeypatch.setattr(diagnostics, "_run_ps_json", lambda *_a, **_k: {})
    empty_bat = diagnostics.get_battery_health()
    assert empty_bat["ok"] is True
    assert empty_bat["available"] is False
