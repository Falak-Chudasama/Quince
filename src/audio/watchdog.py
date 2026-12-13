from __future__ import annotations

"""
Dynamic audio device watchdog for Quince.

Polls live Windows Core Audio endpoints every 2s so plugged/paired headphones are
automatically picked up (sticking to the first connected headphone if multiple
are connected) and cleanly restores streams if a headset drops.
"""

import asyncio
from typing import Callable

from src.audio.devices import (
    get_live_audio_endpoints,
    refresh_portaudio_devices,
    shared_headphone_tracker,
)
from src.audio.microphone import Microphone
from src.audio.player import PCMPlayer
from src.config import AudioSettings
from src.logging_setup import get_logger

logger = get_logger("audio.watchdog")


async def run_device_watchdog(
    microphone: Microphone,
    player: PCMPlayer,
    settings: AudioSettings,
    stop_event: asyncio.Event,
    *,
    is_busy_fn: Callable[[], bool] | None = None,
) -> None:
    """Runs until stop_event is set. Safe to cancel at any point."""

    interval = settings.device_watchdog_interval

    if interval <= 0:
        logger.info("Device watchdog disabled (interval <= 0).")
        return

    logger.info("Device watchdog started (checking every %.1fs).", interval)

    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
            break  # stop_event was set
        except asyncio.TimeoutError:
            pass  # normal tick, fall through to the check below

        try:
            live_eps = get_live_audio_endpoints()
            shared_headphone_tracker.sync_group_if_none(live_eps)

            mic_invalid = not microphone.device_still_valid()
            player_invalid = not player.device_still_valid()
            mic_switch = microphone.target_device_changed(live_eps)
            out_switch = player.target_device_changed(live_eps)

            is_busy = bool(is_busy_fn()) if is_busy_fn is not None else False

            if mic_invalid or player_invalid or ((mic_switch or out_switch) and not is_busy):
                logger.info(
                    "Audio topology change detected (mic_invalid=%s player_invalid=%s mic_switch=%s out_switch=%s); switching cleanly.",
                    mic_invalid,
                    player_invalid,
                    mic_switch,
                    out_switch,
                )
                # Close BOTH PortAudio streams before refreshing PortAudio's global device list
                microphone.close()
                player.close()
                refresh_portaudio_devices()
                try:
                    microphone.open()
                except Exception:
                    logger.exception("Failed to reopen microphone device.")
                try:
                    player._closed.clear()
                    player._interrupted.clear()
                    player.open()
                except Exception:
                    logger.exception("Failed to reopen TTS playback device.")
        except Exception:
            logger.exception("Device watchdog tick error.")

    logger.info("Device watchdog stopped.")
