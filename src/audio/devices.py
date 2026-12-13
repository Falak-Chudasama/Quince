from __future__ import annotations

import re
import threading
from typing import Any

import sounddevice as sd

from src.errors import AudioDeviceError
from src.logging_setup import get_logger

logger = get_logger("audio.devices")

_PORTAUDIO_LOCK = threading.RLock()

_HEADPHONE_KEYWORDS = (
    "headphone",
    "headphones",
    "headset",
    "earbud",
    "earbuds",
    "earphone",
    "earphones",
    "airpods",
    "buds",
    "hands-free",
)

_NON_HEADPHONE_HINTS = (
    "microphone array",
    "speakers (",
    "nvidia high definition",
    "amd high definition",
    "digital audio",
    "stereo mix",
)


def list_devices() -> list[dict]:
    with _PORTAUDIO_LOCK:
        return list(sd.query_devices())


def refresh_portaudio_devices() -> None:
    """Re-initialize PortAudio so newly connected/removed Bluetooth/USB headphones appear."""
    with _PORTAUDIO_LOCK:
        try:
            sd._terminate()
        except Exception:
            pass
        try:
            sd._initialize()
        except Exception as exc:
            logger.warning("PortAudio re-initialize failed cleanly: %s", exc)


def get_live_audio_endpoints() -> list[dict[str, Any]] | None:
    """Query live Windows Core Audio active endpoints without disturbing open PortAudio streams."""
    try:
        from quince_mcp.tools.system.audio_devices import list_audio_devices as _win_list

        res = _win_list(direction="all")
        if isinstance(res, dict) and res.get("ok") and isinstance(res.get("devices"), list):
            return list(res["devices"])
    except Exception:
        pass
    return None


def is_headphone_device_name(name: str | None) -> bool:
    """True when endpoint name represents headphones, headset, earbuds, or earphones."""
    low = str(name or "").strip().lower()
    if not low:
        return False
    if any(kw in low for kw in _HEADPHONE_KEYWORDS):
        return True
    return False


def device_group_key(name: str | None) -> str:
    """Extract normalized hardware product identifier e.g. 'OnePlus Nord Buds 3r'."""
    s = str(name or "").strip()
    m = re.search(r"\(([^()]+)\)\s*$", s)
    if m:
        inner = m.group(1).strip().lower()
        if inner and inner not in ("realtek(r) audio", "high definition audio device"):
            return inner
    cleaned = re.sub(
        r"^(?:headphones|headset|earphones|microphone|speakers)\s+",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip().lower()
    return cleaned


def is_auto_device_spec(spec: str | None) -> bool:
    val = str(spec or "").strip().lower()
    return val in ("", "auto", "headphone", "headphones")


def _host_api_name(device: dict) -> str:
    host_api_index = device.get("hostapi")
    if host_api_index is None:
        return ""

    try:
        return str(sd.query_hostapis(host_api_index).get("name", ""))
    except Exception:
        return ""


def _matches(device: dict, name_substring: str) -> bool:
    return name_substring.strip().lower() in str(device.get("name", "")).lower()


def _matches_host_api(device: dict, host_api_substring: str | None) -> bool:
    if not host_api_substring:
        return True

    return host_api_substring.strip().lower() in _host_api_name(device).lower()


def find_input_device(name_substring: str, host_api: str | None = None) -> int:
    matches: list[tuple[int, dict]] = []

    for index, device in enumerate(list_devices()):
        if device.get("max_input_channels", 0) <= 0:
            continue
        if not _matches(device, name_substring):
            continue
        if not _matches_host_api(device, host_api):
            continue
        matches.append((index, device))

    if not matches:
        raise AudioDeviceError(
            f"No input device matching name={name_substring!r}, host_api={host_api!r} was found."
        )

    index, device = matches[0]
    logger.info(
        "Resolved input device #%d: name=%r host_api=%r",
        index,
        device.get("name"),
        _host_api_name(device),
    )
    return index


def find_output_device(name_substring: str, host_api: str | None = None) -> int:
    matches: list[tuple[int, dict]] = []

    for index, device in enumerate(list_devices()):
        if device.get("max_output_channels", 0) <= 0:
            continue
        if not _matches(device, name_substring):
            continue
        if not _matches_host_api(device, host_api):
            continue
        matches.append((index, device))

    if not matches:
        raise AudioDeviceError(
            f"No output device matching name={name_substring!r}, host_api={host_api!r} was found."
        )

    index, device = matches[0]
    logger.info(
        "Resolved output device #%d: name=%r host_api=%r",
        index,
        device.get("name"),
        _host_api_name(device),
    )
    return index


def resolve_input_device(
    name_substring: str | None,
    fallback_to_default: bool,
    host_api: str | None = None,
) -> int | None:
    if is_auto_device_spec(name_substring):
        return None

    try:
        return find_input_device(str(name_substring), host_api)
    except AudioDeviceError:
        if fallback_to_default:
            logger.warning(
                "Configured input device %r / host API %r not found; falling back to system default.",
                name_substring,
                host_api,
            )
            return None
        raise


def resolve_output_device(
    name_substring: str | None,
    fallback_to_default: bool,
    host_api: str | None = None,
) -> int | None:
    if is_auto_device_spec(name_substring):
        return None

    try:
        return find_output_device(str(name_substring), host_api)
    except AudioDeviceError:
        if fallback_to_default:
            logger.warning(
                "Configured output device %r / host API %r not found; falling back to system default.",
                name_substring,
                host_api,
            )
            return None
        raise


def device_still_matches(
    device_index: int | None,
    name_substring: str | None,
    host_api: str | None = None,
) -> bool:
    if device_index is None or not name_substring:
        return True

    devices = list_devices()

    if device_index >= len(devices):
        return False

    device = devices[device_index]
    return _matches(device, name_substring) and _matches_host_api(device, host_api)


class StickyHeadphoneTracker:
    """
    Dynamically routes input & output to connected headphones while sticking to the
    first connected headphone device whenever multiple headphones are attached.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sticky_names: dict[str, str | None] = {"input": None, "output": None}
        self._sticky_group: str | None = None

    @staticmethod
    def _portaudio_candidates(
        flow: str,
        host_api: str | None,
        devices: list[dict] | None = None,
    ) -> list[tuple[int, str]]:
        dev_list = devices if devices is not None else list_devices()
        out: list[tuple[int, str]] = []
        ch_key = "max_input_channels" if flow == "input" else "max_output_channels"
        for idx, d in enumerate(dev_list):
            if d.get(ch_key, 0) <= 0:
                continue
            if not _matches_host_api(d, host_api):
                continue
            out.append((idx, str(d.get("name") or "")))
        return out

    @staticmethod
    def _windows_name_candidates(flow: str, endpoints: list[dict[str, Any]]) -> list[str]:
        out: list[str] = []
        for ep in endpoints:
            if ep.get("direction") != flow:
                continue
            if ep.get("state", "active") != "active":
                continue
            name = str(ep.get("name") or "").strip()
            if name:
                out.append(name)
        return out

    def select_target_name(
        self,
        *,
        flow: str,
        configured_spec: str | None,
        host_api: str | None,
        live_endpoints: list[dict[str, Any]] | None = None,
        portaudio_devices: list[dict] | None = None,
    ) -> str | None:
        """
        Determine desired device name (`None` = system default). In auto mode:
        - Prefer headphones/headsets over built-in speakers/mics.
        - Stick to the currently pinned headphone name/group while it remains connected.
        """
        if not is_auto_device_spec(configured_spec):
            return str(configured_spec).strip()

        with self._lock:
            if live_endpoints is not None:
                all_names = self._windows_name_candidates(flow, live_endpoints)
            else:
                all_names = [n for _, n in self._portaudio_candidates(flow, host_api, portaudio_devices)]

            hp_names = [n for n in all_names if is_headphone_device_name(n)]
            if not hp_names:
                self._sticky_names[flow] = None
                if flow == "output":
                    # Check if any input headphone still exists before clearing shared group
                    pass
                return None

            current = self._sticky_names.get(flow)
            if current and any(n.lower() == current.lower() for n in hp_names):
                exact = next(n for n in hp_names if n.lower() == current.lower())
                return exact

            # If the paired sibling flow already locked onto a headphone group, match it if present
            if self._sticky_group:
                for n in hp_names:
                    if device_group_key(n) == self._sticky_group:
                        self._sticky_names[flow] = n
                        return n

            chosen = hp_names[0]
            self._sticky_names[flow] = chosen
            grp = device_group_key(chosen)
            if grp:
                self._sticky_group = grp
            return chosen

    def sync_group_if_none(self, live_endpoints: list[dict[str, Any]] | None = None) -> None:
        with self._lock:
            if live_endpoints is not None:
                all_hp = [
                    str(ep.get("name") or "")
                    for ep in live_endpoints
                    if ep.get("state", "active") == "active" and is_headphone_device_name(ep.get("name"))
                ]
            else:
                all_hp = [str(d.get("name") or "") for d in list_devices() if is_headphone_device_name(d.get("name"))]
            if not all_hp:
                self._sticky_group = None
                self._sticky_names = {"input": None, "output": None}
            elif self._sticky_group and not any(device_group_key(n) == self._sticky_group for n in all_hp):
                self._sticky_group = None

    def resolve_index_for_auto(
        self,
        *,
        flow: str,
        configured_spec: str | None,
        host_api: str | None,
        fallback_to_default: bool,
    ) -> tuple[int | None, str | None]:
        """Resolve exact PortAudio device index and resolved device name for Microphone/PCMPlayer."""
        if not is_auto_device_spec(configured_spec):
            idx = (
                resolve_input_device(configured_spec, fallback_to_default, host_api)
                if flow == "input"
                else resolve_output_device(configured_spec, fallback_to_default, host_api)
            )
            return idx, (str(configured_spec).strip() if idx is not None else None)

        live_eps = get_live_audio_endpoints()
        self.sync_group_if_none(live_eps)
        target_name = self.select_target_name(
            flow=flow,
            configured_spec=configured_spec,
            host_api=host_api,
            live_endpoints=live_eps,
        )
        if not target_name:
            return None, None

        try:
            idx = (
                find_input_device(target_name, host_api)
                if flow == "input"
                else find_output_device(target_name, host_api)
            )
            return idx, target_name
        except AudioDeviceError:
            # Windows Core Audio saw the device before PortAudio's cache refreshed; caller may refresh
            return None, target_name


shared_headphone_tracker = StickyHeadphoneTracker()
