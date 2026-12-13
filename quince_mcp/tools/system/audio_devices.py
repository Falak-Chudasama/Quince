"""Windows Core Audio endpoint management for Quince (`root--system--audio`).

Operates via COM (IMMDeviceEnumerator, IPropertyStore, IAudioEndpointVolume,
IPolicyConfig). Validates target device IDs/names before switching defaults and
never modifies Basket's STT/TTS pipeline.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import threading
from typing import Any

if os.name == "nt":
    import comtypes
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown
else:  # pragma: no cover
    comtypes = None  # type: ignore


E_RENDER = 0
E_CAPTURE = 1
E_ALL = 2
DEVICE_STATE_ACTIVE = 0x00000001
STGM_READ = 0

if os.name == "nt":
    CLSID_MMDeviceEnumerator = GUID("{bcde0395-e52f-467c-8e3d-c4579291692e}")
    CLSID_PolicyConfigClient = GUID("{870af99c-171d-4f9e-af0d-e63df40c2bc9}")
    IID_IAudioEndpointVolume = GUID("{5cdf2c82-841e-4546-9722-0cf74078229a}")

    class PROPERTYKEY(ctypes.Structure):
        _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]

    class PROPVARIANT(ctypes.Structure):
        _fields_ = [
            ("vt", wintypes.USHORT),
            ("wReserved1", wintypes.USHORT),
            ("wReserved2", wintypes.USHORT),
            ("wReserved3", wintypes.USHORT),
            ("pwszVal", wintypes.LPWSTR),
            ("pad", ctypes.c_void_p),
        ]

    PKEY_Device_FriendlyName = PROPERTYKEY(
        GUID("{a45c254e-df1c-4efd-8020-67d146a850e0}"), 14
    )

    class IPropertyStore(IUnknown):
        _iid_ = GUID("{886d8eeb-8cf2-4446-8d02-cdba1dbdcf99}")
        _methods_ = [
            COMMETHOD([], HRESULT, "GetCount", (["out"], ctypes.POINTER(wintypes.DWORD), "cProps")),
            COMMETHOD([], HRESULT, "GetAt", (["in"], wintypes.DWORD, "iProp"), (["out"], ctypes.POINTER(PROPERTYKEY), "pkey")),
            COMMETHOD([], HRESULT, "GetValue", (["in"], ctypes.POINTER(PROPERTYKEY), "key"), (["out"], ctypes.POINTER(PROPVARIANT), "pv")),
        ]

    class IAudioEndpointVolume(IUnknown):
        _iid_ = IID_IAudioEndpointVolume
        _methods_ = [
            COMMETHOD([], HRESULT, "RegisterControlChangeNotify", (["in"], ctypes.c_void_p, "pNotify")),
            COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", (["in"], ctypes.c_void_p, "pNotify")),
            COMMETHOD([], HRESULT, "GetChannelCount", (["out"], ctypes.POINTER(wintypes.UINT), "pnChannelCount")),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevel", (["in"], ctypes.c_float, "fLevelDB"), (["in"], ctypes.POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar", (["in"], ctypes.c_float, "fLevel"), (["in"], ctypes.POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], ctypes.POINTER(ctypes.c_float), "pfLevelDB")),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], ctypes.POINTER(ctypes.c_float), "pfLevel")),
            COMMETHOD([], HRESULT, "SetChannelVolumeLevel", (["in"], wintypes.UINT, "nChannel"), (["in"], ctypes.c_float, "fLevelDB"), (["in"], ctypes.POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar", (["in"], wintypes.UINT, "nChannel"), (["in"], ctypes.c_float, "fLevel"), (["in"], ctypes.POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetChannelVolumeLevel", (["in"], wintypes.UINT, "nChannel"), (["out"], ctypes.POINTER(ctypes.c_float), "pfLevelDB")),
            COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar", (["in"], wintypes.UINT, "nChannel"), (["out"], ctypes.POINTER(ctypes.c_float), "pfLevel")),
            COMMETHOD([], HRESULT, "SetMute", (["in"], wintypes.BOOL, "bMute"), (["in"], ctypes.POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetMute", (["out"], ctypes.POINTER(wintypes.BOOL), "pbMute")),
        ]

    class IMMDevice(IUnknown):
        _iid_ = GUID("{d666063f-1587-4e43-81f1-b948e807363f}")
        _methods_ = [
            COMMETHOD([], HRESULT, "Activate", (["in"], ctypes.POINTER(GUID), "iid"), (["in"], wintypes.DWORD, "dwClsCtx"), (["in"], ctypes.c_void_p, "pActivationParams"), (["out"], ctypes.POINTER(ctypes.c_void_p), "ppInterface")),
            COMMETHOD([], HRESULT, "OpenPropertyStore", (["in"], wintypes.DWORD, "stgmAccess"), (["out"], ctypes.POINTER(ctypes.POINTER(IPropertyStore)), "ppProperties")),
            COMMETHOD([], HRESULT, "GetId", (["out"], ctypes.POINTER(wintypes.LPWSTR), "ppstrId")),
            COMMETHOD([], HRESULT, "GetState", (["out"], ctypes.POINTER(wintypes.DWORD), "pdwState")),
        ]

    class IMMDeviceCollection(IUnknown):
        _iid_ = GUID("{0bd7a1be-7a1a-44db-8397-cc5392387b5e}")
        _methods_ = [
            COMMETHOD([], HRESULT, "GetCount", (["out"], ctypes.POINTER(wintypes.UINT), "pcDevices")),
            COMMETHOD([], HRESULT, "Item", (["in"], wintypes.UINT, "nDevice"), (["out"], ctypes.POINTER(ctypes.POINTER(IMMDevice)), "ppDevice")),
        ]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{a95664d2-9614-4f35-a746-de8db63617e6}")
        _methods_ = [
            COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], ctypes.c_int, "dataFlow"), (["in"], wintypes.DWORD, "dwStateMask"), (["out"], ctypes.POINTER(ctypes.POINTER(IMMDeviceCollection)), "ppDevices")),
            COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], ctypes.c_int, "dataFlow"), (["in"], ctypes.c_int, "role"), (["out"], ctypes.POINTER(ctypes.POINTER(IMMDevice)), "ppEndpoint")),
            COMMETHOD([], HRESULT, "GetDevice", (["in"], wintypes.LPCWSTR, "pwstrId"), (["out"], ctypes.POINTER(ctypes.POINTER(IMMDevice)), "ppDevice")),
        ]

    class IPolicyConfig(IUnknown):
        _iid_ = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
        _methods_ = [
            COMMETHOD([], HRESULT, "GetMixFormat", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["out"], ctypes.POINTER(ctypes.c_void_p), "ppFormat")),
            COMMETHOD([], HRESULT, "GetDeviceFormat", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], ctypes.c_int, "bDefault"), (["out"], ctypes.POINTER(ctypes.c_void_p), "ppFormat")),
            COMMETHOD([], HRESULT, "ResetDeviceFormat", (["in"], wintypes.LPCWSTR, "pszDeviceName")),
            COMMETHOD([], HRESULT, "SetDeviceFormat", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], ctypes.c_void_p, "pEndpointFormat"), (["in"], ctypes.c_void_p, "mixFormat")),
            COMMETHOD([], HRESULT, "GetProcessingPeriod", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], ctypes.c_int, "bDefault"), (["out"], ctypes.c_void_p, "pmftDefaultPeriod"), (["out"], ctypes.c_void_p, "pmftMinPeriod")),
            COMMETHOD([], HRESULT, "SetProcessingPeriod", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], ctypes.c_void_p, "pmftPeriod")),
            COMMETHOD([], HRESULT, "GetShareMode", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["out"], ctypes.c_void_p, "pMode")),
            COMMETHOD([], HRESULT, "SetShareMode", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], ctypes.c_void_p, "mode")),
            COMMETHOD([], HRESULT, "GetPropertyValue", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], ctypes.c_int, "bFxStore"), (["in"], ctypes.c_void_p, "key"), (["out"], ctypes.c_void_p, "pv")),
            COMMETHOD([], HRESULT, "SetPropertyValue", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], ctypes.c_int, "bFxStore"), (["in"], ctypes.c_void_p, "key"), (["in"], ctypes.c_void_p, "pv")),
            COMMETHOD([], HRESULT, "SetDefaultEndpoint", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], ctypes.c_int, "role")),
            COMMETHOD([], HRESULT, "SetEndpointVisibility", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], ctypes.c_int, "bVisible")),
        ]


_AUDIO_LOCK = threading.Lock()


class _ComScope:
    def __enter__(self) -> None:
        if comtypes is not None:
            comtypes.CoInitialize()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if comtypes is not None:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


def _read_device_info(
    dev: Any,
    flow: str,
    default_render_id: str | None,
    default_capture_id: str | None,
) -> dict[str, Any]:
    dev_id = dev.GetId()
    state_int = int(dev.GetState())
    name = dev_id
    try:
        props = dev.OpenPropertyStore(STGM_READ)
        pv = props.GetValue(ctypes.byref(PKEY_Device_FriendlyName))
        if pv.vt == 31 and pv.pwszVal:  # VT_LPWSTR
            name = str(pv.pwszVal)
        ctypes.windll.ole32.PropVariantClear(ctypes.byref(pv))
    except Exception:
        pass

    volume_pct: int | None = None
    muted: bool | None = None
    try:
        ptr = dev.Activate(ctypes.byref(IID_IAudioEndpointVolume), 23, None)
        vol = ctypes.cast(ptr, ctypes.POINTER(IAudioEndpointVolume))
        volume_pct = round(float(vol.GetMasterVolumeLevelScalar()) * 100)
        muted = bool(vol.GetMute())
    except Exception:
        pass

    return {
        "device_id": dev_id,
        "name": name,
        "direction": flow,
        "state": "active" if state_int == DEVICE_STATE_ACTIVE else f"state_{state_int}",
        "is_default_output": dev_id == default_render_id,
        "is_default_input": dev_id == default_capture_id,
        "volume_percent": volume_pct,
        "muted": muted,
    }


def _default_endpoint_id(enum: Any, flow_const: int) -> str | None:
    try:
        dev = enum.GetDefaultAudioEndpoint(flow_const, 0)
        return dev.GetId()
    except Exception:
        return None


def _resolve_device(
    devices: list[dict[str, Any]],
    device_id: str | None = None,
    device_name: str | None = None,
) -> dict[str, Any] | None:
    if device_id:
        for d in devices:
            if d["device_id"] == device_id:
                return d
        return None
    if device_name:
        needle = device_name.strip().lower()
        exact = [d for d in devices if d["name"].lower() == needle]
        if exact:
            return exact[0]
        partial = [d for d in devices if needle in d["name"].lower()]
        if partial:
            return partial[0]
    return None


def list_audio_devices(direction: str = "all") -> dict[str, Any]:
    """List active Windows audio render/capture endpoints."""
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}

    dir_l = (direction or "all").strip().lower()
    if dir_l not in {"all", "output", "render", "input", "capture"}:
        return {"ok": False, "error": "invalid_direction", "message": "direction must be all, output, or input"}

    flows: list[tuple[int, str]] = []
    if dir_l in {"all", "output", "render"}:
        flows.append((E_RENDER, "output"))
    if dir_l in {"all", "input", "capture"}:
        flows.append((E_CAPTURE, "input"))

    with _AUDIO_LOCK, _ComScope():
        enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator)
        def_out = _default_endpoint_id(enum, E_RENDER)
        def_in = _default_endpoint_id(enum, E_CAPTURE)

        devices: list[dict[str, Any]] = []
        for flow_const, flow_label in flows:
            coll = enum.EnumAudioEndpoints(flow_const, DEVICE_STATE_ACTIVE)
            count = int(coll.GetCount())
            for i in range(count):
                dev = coll.Item(i)
                devices.append(_read_device_info(dev, flow_label, def_out, def_in))

    return {"ok": True, "count": len(devices), "devices": devices}


def get_audio_device_state(
    device_id: str | None = None,
    device_name: str | None = None,
    direction: str = "output",
) -> dict[str, Any]:
    """Inspect current state, mute status, and volume for an audio endpoint."""
    res = list_audio_devices(direction=direction if not device_id else "all")
    if not res.get("ok"):
        return res
    devices = res["devices"]
    if device_id or device_name:
        match = _resolve_device(devices, device_id=device_id, device_name=device_name)
        if match is None:
            return {
                "ok": False,
                "error": "device_not_found",
                "message": "No active audio device matched the given device_id or device_name.",
            }
        return {"ok": True, "device": match}

    want_out = direction.strip().lower() in {"output", "render"}
    for d in devices:
        if (want_out and d["is_default_output"]) or (not want_out and d["is_default_input"]):
            return {"ok": True, "device": d}

    return {"ok": False, "error": "no_default_device", "message": f"No active default {direction} device"}


def get_default_output_device() -> dict[str, Any]:
    return get_audio_device_state(direction="output")


def get_default_input_device() -> dict[str, Any]:
    return get_audio_device_state(direction="input")


def _set_default_endpoint(
    flow_label: str,
    device_id: str | None = None,
    device_name: str | None = None,
) -> dict[str, Any]:
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}
    if not device_id and not device_name:
        return {"ok": False, "error": "missing_target", "message": "Provide device_id or device_name"}

    listed = list_audio_devices(direction=flow_label)
    if not listed.get("ok"):
        return listed
    target = _resolve_device(listed["devices"], device_id=device_id, device_name=device_name)
    if target is None:
        return {
            "ok": False,
            "error": "device_not_found",
            "message": f"No active {flow_label} device matched '{device_id or device_name}'.",
        }

    with _AUDIO_LOCK, _ComScope():
        pc = comtypes.CoCreateInstance(CLSID_PolicyConfigClient, IPolicyConfig)
        for role in (0, 1, 2):  # eConsole, eMultimedia, eCommunications
            pc.SetDefaultEndpoint(target["device_id"], role)

    target[f"is_default_{flow_label}"] = True
    return {"ok": True, "direction": flow_label, "device": target}


def set_default_output_device(
    device_id: str | None = None,
    device_name: str | None = None,
) -> dict[str, Any]:
    """Switch the Windows default output (playback/render) endpoint after validating it exists."""
    return _set_default_endpoint("output", device_id=device_id, device_name=device_name)


def set_default_input_device(
    device_id: str | None = None,
    device_name: str | None = None,
) -> dict[str, Any]:
    """Switch the Windows default input (microphone/capture) endpoint after validating it exists."""
    return _set_default_endpoint("input", device_id=device_id, device_name=device_name)


def set_microphone_mute(
    muted: bool,
    device_id: str | None = None,
    device_name: str | None = None,
) -> dict[str, Any]:
    """Mute or unmute a Windows capture endpoint via IAudioEndpointVolume."""
    if os.name != "nt":
        return {"ok": False, "error": "unsupported_os", "message": "Windows required"}

    listed = list_audio_devices(direction="input")
    if not listed.get("ok"):
        return listed

    if device_id or device_name:
        target = _resolve_device(listed["devices"], device_id=device_id, device_name=device_name)
    else:
        target = next((d for d in listed["devices"] if d["is_default_input"]), None)

    if target is None:
        return {"ok": False, "error": "device_not_found", "message": "Target microphone device not found"}

    with _AUDIO_LOCK, _ComScope():
        enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator)
        dev = enum.GetDevice(target["device_id"])
        ptr = dev.Activate(ctypes.byref(IID_IAudioEndpointVolume), 23, None)
        vol = ctypes.cast(ptr, ctypes.POINTER(IAudioEndpointVolume))
        vol.SetMute(1 if muted else 0, None)
        confirmed = bool(vol.GetMute())

    return {
        "ok": True,
        "device_id": target["device_id"],
        "name": target["name"],
        "muted": confirmed,
    }
