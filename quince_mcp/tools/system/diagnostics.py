"""Honest read-only Windows diagnostics for Quince (`root--system--diagnostics`).

Never fabricates unsupported hardware/SMART values; clearly flags
`available: False` when a WMI/hardware counter is not exposed by the system.
"""

from __future__ import annotations

import csv
import io
import json
import os
import subprocess
from typing import Any

import psutil

if os.name == "nt":
    import comtypes
    import win32com.client
else:  # pragma: no cover
    comtypes = None
    win32com = None


def _run_ps_json(ps_script: str, timeout: int = 10) -> Any:
    res = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    out = (res.stdout or "").strip()
    if not out:
        return None
    return json.loads(out)


def get_battery_health() -> dict[str, Any]:
    """Return real Windows battery design capacity, full-charge capacity, health %, and cycles."""
    if os.name != "nt":
        return {"ok": False, "available": False, "message": "Windows required"}

    ps_script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$bat = Get-CimInstance -ClassName Win32_Battery | Select-Object -First 1 Name,EstimatedChargeRemaining,BatteryStatus;"
        "$static = Get-CimInstance -Namespace root/wmi -ClassName BatteryStaticData | Select-Object -First 1 DesignedCapacity,ManufactureName;"
        "$full = Get-CimInstance -Namespace root/wmi -ClassName BatteryFullChargedCapacity | Select-Object -First 1 FullChargedCapacity;"
        "$cyc = Get-CimInstance -Namespace root/wmi -ClassName BatteryCycleCount | Select-Object -First 1 CycleCount;"
        "[PSCustomObject]@{ battery=$bat; static=$static; full=$full; cycles=$cyc } | ConvertTo-Json -Depth 3 -Compress"
    )
    try:
        data = _run_ps_json(ps_script, timeout=10) or {}
    except Exception as exc:
        return {"ok": False, "available": False, "error": str(exc)}

    bat = data.get("battery")
    static = data.get("static")
    full = data.get("full")
    cyc = data.get("cycles")

    if not bat and not static and not full:
        return {
            "ok": True,
            "available": False,
            "message": "No battery detected or battery WMI classes are unsupported on this machine.",
        }

    design_mwh = static.get("DesignedCapacity") if isinstance(static, dict) else None
    full_mwh = full.get("FullChargedCapacity") if isinstance(full, dict) else None
    cycle_count = cyc.get("CycleCount") if isinstance(cyc, dict) else None

    health_pct: float | None = None
    if isinstance(design_mwh, (int, float)) and design_mwh > 0 and isinstance(full_mwh, (int, float)):
        health_pct = round((full_mwh / design_mwh) * 100.0, 2)

    return {
        "ok": True,
        "available": True,
        "battery_name": bat.get("Name") if isinstance(bat, dict) else None,
        "manufacturer": static.get("ManufactureName") if isinstance(static, dict) else None,
        "charge_percent": bat.get("EstimatedChargeRemaining") if isinstance(bat, dict) else None,
        "design_capacity_mwh": design_mwh,
        "full_charge_capacity_mwh": full_mwh,
        "health_percent": health_pct,
        "cycle_count": cycle_count,
        "cycle_count_available": cycle_count is not None,
    }


def get_storage_health() -> dict[str, Any]:
    """Return physical disk status and SMART/reliability counters when exposed by Windows."""
    if os.name != "nt":
        return {"ok": False, "available": False, "message": "Windows required"}

    ps_script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$disks = @(Get-PhysicalDisk | ForEach-Object {"
        "  $rel = $null;"
        "  try { $rel = $_ | Get-StorageReliabilityCounter -ErrorAction Stop | Select-Object Temperature,Wear,ReadErrorsTotal,WriteErrorsTotal,PowerOnHours } catch { $rel = $null };"
        "  [PSCustomObject]@{ friendly_name=$_.FriendlyName; media_type=[string]$_.MediaType; bus_type=[string]$_.BusType; health_status=[string]$_.HealthStatus; operational_status=([string]$_.OperationalStatus); size_gb=[math]::Round($_.Size/1GB,2); reliability=$rel }"
        "});"
        "$disks | ConvertTo-Json -Depth 4 -Compress"
    )
    try:
        raw = _run_ps_json(ps_script, timeout=12)
    except Exception as exc:
        return {"ok": False, "available": False, "error": str(exc)}

    if raw is None:
        return {"ok": True, "available": False, "disks": [], "message": "Storage health WMI unavailable."}

    disks_raw = raw if isinstance(raw, list) else [raw]
    disks: list[dict[str, Any]] = []
    for d in disks_raw:
        if not isinstance(d, dict):
            continue
        rel = d.get("reliability")
        disks.append(
            {
                "friendly_name": d.get("friendly_name"),
                "media_type": d.get("media_type"),
                "bus_type": d.get("bus_type"),
                "health_status": d.get("health_status"),
                "operational_status": d.get("operational_status"),
                "size_gb": d.get("size_gb"),
                "smart_available": rel is not None,
                "smart_counters": rel if rel is not None else None,
                "smart_note": None if rel is not None else "StorageReliabilityCounter not exposed without administrator/driver support.",
            }
        )

    return {"ok": True, "available": len(disks) > 0, "count": len(disks), "disks": disks}


def inspect_services(
    name_filter: str | None = None,
    status_filter: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Read-only inspection of Windows services."""
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}

    needle = (name_filter or "").strip().lower()
    want_status = (status_filter or "").strip().lower()
    limit = max(1, min(int(limit), 200))

    services: list[dict[str, Any]] = []
    for svc in psutil.win_service_iter():
        try:
            info = svc.as_dict()
        except Exception:
            continue
        sname = str(info.get("name") or "")
        dname = str(info.get("display_name") or "")
        status = str(info.get("status") or "").lower()
        if needle and needle not in sname.lower() and needle not in dname.lower():
            continue
        if want_status and status != want_status:
            continue
        services.append(
            {
                "name": sname,
                "display_name": dname,
                "status": info.get("status"),
                "start_type": info.get("start_type"),
                "pid": info.get("pid"),
            }
        )
        if len(services) >= limit:
            break

    return {"ok": True, "count": len(services), "services": services}


def inspect_scheduled_tasks(
    name_filter: str | None = None,
    include_microsoft: bool = False,
    limit: int = 50,
) -> dict[str, Any]:
    """Read-only inspection of Windows Task Scheduler tasks."""
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}

    needle = (name_filter or "").strip().lower()
    limit = max(1, min(int(limit), 200))

    res = subprocess.run(
        ["schtasks.exe", "/Query", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        timeout=12,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if res.returncode != 0:
        return {
            "ok": False,
            "error": "schtasks_failed",
            "message": (res.stderr or res.stdout or "").strip() or "Failed to query scheduled tasks",
        }

    tasks: list[dict[str, Any]] = []
    seen: set[str] = set()
    reader = csv.reader(io.StringIO(res.stdout or ""))
    for row in reader:
        if len(row) < 3:
            continue
        task_name = row[0].strip()
        if not task_name or task_name == "TaskName" or task_name in seen:
            continue
        if not include_microsoft and task_name.startswith("\\Microsoft\\"):
            continue
        if needle and needle not in task_name.lower():
            continue
        seen.add(task_name)
        tasks.append(
            {
                "task_name": task_name,
                "next_run_time": row[1].strip(),
                "status": row[2].strip(),
            }
        )
        if len(tasks) >= limit:
            break

    return {"ok": True, "count": len(tasks), "tasks": tasks}
