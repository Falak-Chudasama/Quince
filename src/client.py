from __future__ import annotations
import asyncio
import json
import queue
import threading
from typing import Any
import websockets
from rich.markup import escape

from src.audio.microphone import Microphone
from src.audio.player import PCMPlayer
from src.audio.watchdog import run_device_watchdog
from src.config import Settings
from src.errors import AudioStreamError, ConnectionLostError
from src.input.hotkey import PushToTalkHotkey
from src.logging_setup import get_logger
from src.transport.connection import BasketConnection
from src.transport.event_handler import BasketEventHandler
from src.transport.protocol import (
    build_cancel_message,
    build_start_message,
    build_stop_message,
    build_text_message,
)
from src.ui.status import StatusLine, print_banner
from src.ui.theme import console

"""
QuinceClient: wires together the microphone, player, hotkey, and
Basket connection. This file is orchestration only — the actual audio
I/O, device pinning, and wire protocol live in their own modules.

Turn state machine, in plain terms:
  idle -> (hotkey down)  -> recording -> (hotkey up) -> pipeline busy
  pipeline busy -> (Basket streams TTS audio) -> playback active
  playback active -> (hotkey down) -> interrupted + recording (same press)
  pipeline busy -> (pipeline.completed from Basket) -> idle

A single press-and-hold always means "listen to me now": if Quince is
speaking or still mid-pipeline, that same key-down interrupts it and
starts capturing the new prompt in one motion — there is no separate
"interrupt-only" gesture to learn.

Disconnection handling: if the Basket connection drops at any point,
the client clears turn state, closes the socket, and loops back into
BasketConnection.connect_with_retry — the mic and hotkey stay live the
whole time, so the user can simply try again once reconnected.
"""

logger = get_logger("client")


class QuinceClient:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

        self._loop: asyncio.AbstractEventLoop | None = None

        self.microphone = Microphone(settings.audio)
        self.player = PCMPlayer(settings.tts, settings.audio)
        self.connection = BasketConnection(settings.basket)
        self.status = StatusLine()

        # ----------------------------------------------------
        # Turn state
        # ----------------------------------------------------
        self._recording = threading.Event()
        self._pipeline_busy = threading.Event()
        self._playback_active = threading.Event()
        self._playback_interrupted = threading.Event()
        self._awaiting_user = threading.Event()
        self._awaiting_user_info: dict[str, Any] | None = None
        self._shutdown = asyncio.Event()

        # Bumped every time a turn starts. A "cancelled" or
        # "pipeline.completed" event from Basket carries no turn
        # identifier of its own, so if the interrupt-and-record fast
        # path has already moved local state on to a new turn by the
        # time a stale server event for the *old* turn arrives, this
        # token lets the callback recognise it's stale and ignore it
        # instead of clearing the new turn's state out from under it.
        self._turn_token = 0
        self._pending_cancel_token: int | None = None
        self._ptt_lock: asyncio.Lock | None = None

        self._llm_text_parts: list[str] = []

        # Callbacks for GUI or external observers
        self.on_user_message_cb: Any = None
        self.on_llm_token_cb: Any = None
        self.on_llm_final_cb: Any = None
        self.on_status_change_cb: Any = None

        self.event_handler = BasketEventHandler(
            self.player,
            on_turn_finished=self._on_turn_finished,
            on_cancelled=self._on_cancelled,
            on_llm_token=self._on_llm_token,
            on_llm_final=self._on_llm_final,
            on_stt_final=self._on_stt_final,
            on_rtsi_speak=self._on_rtsi_speak,
            on_await_user=self._on_await_user,
            on_tts_started=self._on_tts_started,
            on_tts_completed=self._on_tts_completed,
        )

        self.status.add_listener(lambda snap: self._notify_status(snap.turn, snap.connection))

        self.hotkey = PushToTalkHotkey(
            record_key=self._settings.input.push_to_talk_hotkey.split("+")[-1].strip(),
            on_should_start_recording=lambda: self._schedule(self._start_recording()),
            on_should_stop_recording=lambda: self._schedule(self._stop_recording()),
            on_should_interrupt_and_record=lambda: self._schedule(self._interrupt_and_start_recording()),
            is_pipeline_busy=self._pipeline_busy.is_set,
            is_playback_active=self._playback_active.is_set,
            is_recording=self._recording.is_set,
        )

    # ================================================================
    # ASYNC BRIDGE (hotkey callbacks fire on a non-asyncio thread)
    # ================================================================

    def _schedule(self, coroutine) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        future = asyncio.run_coroutine_threadsafe(coroutine, loop)

        def _log_if_failed(fut) -> None:
            try:
                fut.result()
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Scheduled Quince operation failed.")

        future.add_done_callback(_log_if_failed)

    # ================================================================
    # TURN LIFECYCLE
    # ================================================================

    def _ensure_ptt_lock(self) -> asyncio.Lock:
        if self._ptt_lock is None:
            self._ptt_lock = asyncio.Lock()
        return self._ptt_lock

    async def _start_recording_locked(self) -> None:
        if self._recording.is_set() or self._pipeline_busy.is_set():
            logger.info("Ignoring start: already recording or previous turn still active.")
            return

        if not self.connection.is_connected:
            logger.warning("Cannot start recording: not connected to Basket.")
            return

        if getattr(self.microphone, "_stream", None) is None:
            try:
                self.microphone.open()
            except AudioStreamError as exc:
                logger.warning("Cannot start recording: microphone unavailable (%s).", exc)
                return

        self._turn_token += 1
        turn_token = self._turn_token

        self.microphone.enable()
        self._llm_text_parts.clear()
        self._playback_interrupted.clear()
        self.player.resume()
        self._playback_active.clear()

        message = build_start_message(
            stt=self._settings.stt,
            llm=self._settings.llm,
            tts=self._settings.tts,
            sample_rate=self._settings.audio.sample_rate,
        )

        try:
            await self.connection.send(json.dumps(message))
        except ConnectionLostError:
            logger.warning("Lost connection to Basket while starting a turn.")
            self.microphone.disable()
            return

        if turn_token != self._turn_token:
            return

        self._pipeline_busy.set()
        self._recording.set()
        self.status.set(turn="recording")
        logger.info("Recording — release %s to stop.", self._settings.input.push_to_talk_hotkey)

    async def _start_recording(self) -> None:
        async with self._ensure_ptt_lock():
            await self._start_recording_locked()

    async def _stop_recording(self) -> None:
        async with self._ensure_ptt_lock():
            if not self._recording.is_set():
                return

            self._recording.clear()
            self._awaiting_user.clear()
            self._awaiting_user_info = None
            self.microphone.disable()

            try:
                await self.connection.send(json.dumps(build_stop_message()))
                self.status.set(turn="thinking")
                logger.info("Recording stopped — Basket is processing the turn.")
            except ConnectionLostError:
                logger.warning("Lost connection to Basket while stopping a turn.")
                self._pipeline_busy.clear()
                self.status.set(turn="idle")

    async def _interrupt_and_start_recording(self) -> None:
        async with self._ensure_ptt_lock():
            if self._pipeline_busy.is_set():
                if self._awaiting_user.is_set():
                    logger.info("Starting voice reply for rtsi.await_user (no cancel sent).")
                    if self._playback_active.is_set():
                        self._playback_interrupted.set()
                        self.player.interrupt()
                        self._playback_active.clear()
                    self._recording.clear()
                    self._pipeline_busy.clear()
                    self.microphone.disable()
                else:
                    logger.info("Interrupting current Quince turn to start a new one.")
                    self._playback_interrupted.set()
                    self.player.interrupt()
                    self._pending_cancel_token = self._turn_token

                    try:
                        await self.connection.send(json.dumps(build_cancel_message()))
                    except ConnectionLostError:
                        logger.debug("Could not send cancel (already disconnected).")

                    self._recording.clear()
                    self._pipeline_busy.clear()
                    self._playback_active.clear()
                    self.microphone.disable()

            await self._start_recording_locked()

    def _on_turn_finished(self) -> None:
        self._recording.clear()
        self._pipeline_busy.clear()
        self._playback_active.clear()
        self._awaiting_user.clear()
        self._awaiting_user_info = None
        self.microphone.disable()
        self.status.set(turn="idle")

    def _on_rtsi_speak(self, text: str) -> None:
        if self.on_llm_final_cb is not None:
            self.on_llm_final_cb(text)

    def _on_await_user(self, payload: dict[str, Any]) -> None:
        self._awaiting_user.set()
        self._awaiting_user_info = payload
        if not self._playback_active.is_set() and not self._recording.is_set():
            self.status.set(turn="awaiting_user")

    def _on_tts_started(self, _data: Any) -> None:
        if not self._recording.is_set():
            self._playback_interrupted.clear()
            self.player.resume()

    def _on_tts_completed(self) -> None:
        self._playback_active.clear()
        if self._recording.is_set():
            return
        if self._awaiting_user.is_set():
            self.status.set(turn="awaiting_user")
        elif self._pipeline_busy.is_set():
            # Keep turn active across multiple TTS bursts until pipeline.completed
            self.status.set(turn="thinking")

    def _on_cancelled(self) -> None:
        # A "cancelled" ack can arrive after the user has already
        # pressed-and-held again, which locally starts a brand new
        # turn without waiting for this ack (see
        # _interrupt_and_start_recording). By that point self._turn_token
        # has already advanced, so a token captured when the cancel was
        # *sent* tells us whether this ack is for a turn that's still
        # current or one that's since been superseded.
        if self._pending_cancel_token is not None and self._pending_cancel_token != self._turn_token:
            logger.debug("Ignoring stale cancellation for a superseded turn.")
            self._pending_cancel_token = None
            return
        self._pending_cancel_token = None
        self._on_turn_finished()

    def _on_llm_token(self, token: str) -> None:
        self._llm_text_parts.append(token)
        if self.on_llm_token_cb is not None:
            self.on_llm_token_cb(token)

    def _on_stt_final(self, text: str) -> None:
        if self.on_user_message_cb is not None:
            self.on_user_message_cb(text, "voice")

    def _notify_status(self, turn: str, connection: str) -> None:
        if self.on_status_change_cb is not None:
            self.on_status_change_cb(turn, connection)

    def _on_llm_final(self, text: str) -> None:
        # The spoken output is the actual TTS audio arriving as binary
        # frames; this is printed purely for visibility/debugging.
        # Escaped because `text` is arbitrary LLM output and may itself
        # contain bracket sequences that would otherwise be parsed as
        # (and potentially break on) Rich markup.
        if self.on_llm_final_cb is not None:
            self.on_llm_final_cb(text)
        console.print(f"  [quince.secondary]▸[/] [quince.dim]{escape(text)}[/]")

    async def send_text_prompt(self, text: str, *, synthesize_speech: bool = True) -> None:
        text = text.strip()
        if not text:
            return

        if not self.connection.is_connected:
            logger.warning("Cannot send text prompt: not connected to Basket.")
            return

        if self.on_user_message_cb is not None:
            self.on_user_message_cb(text, "text")

        if self._pipeline_busy.is_set():
            if self._awaiting_user.is_set():
                self._awaiting_user.clear()
                self._awaiting_user_info = None
                if self._playback_active.is_set():
                    self._playback_interrupted.set()
                    self.player.interrupt()
                    self._playback_active.clear()
                self._recording.clear()
                self._pipeline_busy.clear()
                self.microphone.disable()
            else:
                logger.info("Interrupting active turn to send text prompt.")
                self._playback_interrupted.set()
                self.player.interrupt()
                self._pending_cancel_token = self._turn_token
                try:
                    await self.connection.send(json.dumps(build_cancel_message()))
                except ConnectionLostError:
                    pass
                self._recording.clear()
                self._pipeline_busy.clear()
                self._playback_active.clear()
                self.microphone.disable()

        self._turn_token += 1
        turn_token = self._turn_token

        self._llm_text_parts.clear()
        self._playback_interrupted.clear()
        self.player.resume()
        self._playback_active.clear()

        message = build_text_message(
            text,
            llm=self._settings.llm,
            tts=self._settings.tts,
            synthesize_speech=synthesize_speech,
        )

        try:
            await self.connection.send(json.dumps(message))
        except ConnectionLostError:
            logger.warning("Lost connection to Basket while sending text prompt.")
            self._pipeline_busy.clear()
            self.status.set(turn="idle")
            return

        if turn_token != self._turn_token:
            return

        self._pipeline_busy.set()
        self.status.set(turn="thinking")
        logger.info("Text prompt sent: %r (synthesize_speech=%s)", text, synthesize_speech)

    def submit_text(self, text: str, *, synthesize_speech: bool = True) -> None:
        """Thread-safe submission helper for GUI or other input handlers."""
        self._schedule(self.send_text_prompt(text, synthesize_speech=synthesize_speech))

    # ================================================================
    # MICROPHONE -> BASKET
    # ================================================================

    async def _microphone_sender(self) -> None:
        logger.info("Microphone sender started.")

        while not self._shutdown.is_set():
            try:
                chunk = await asyncio.to_thread(self.microphone.queue.get, True, 0.5)
            except queue.Empty:
                continue  # nothing captured in this window; re-check shutdown and retry

            if not self.microphone.is_enabled or not self.connection.is_connected:
                continue

            try:
                await self.connection.send(chunk)
            except ConnectionLostError:
                logger.warning("Lost connection to Basket while sending microphone audio.")
                # Do not return: the outer reconnect loop will re-establish
                # the connection and this task will resume sending once
                # is_connected is true again.
                continue

    # ================================================================
    # BASKET -> CLIENT
    # ================================================================

    async def _receive_loop(self) -> None:
        socket = self.connection.socket
        if socket is None:
            return

        logger.info("Basket receive loop started.")

        try:
            async for message in socket:
                if isinstance(message, bytes):
                    self.event_handler.handle_binary(
                        message,
                        playback_interrupted=self._playback_interrupted.is_set(),
                    )
                    if not self._playback_interrupted.is_set():
                        if not self._playback_active.is_set():
                            self.status.set(turn="speaking")
                        self._playback_active.set()
                    continue

                event = self.event_handler.handle_text(message)

                if event is not None and event.type == "started":
                    self._playback_active.clear()

        except websockets.exceptions.ConnectionClosed as exc:
            raise ConnectionLostError(f"Basket connection closed: {exc}") from exc

        # The async iterator also ends silently (no exception) on a
        # clean, server-initiated close — e.g. Basket restarting or
        # closing the socket normally. That is still a disconnection
        # from the client's point of view and must trigger the same
        # reconnect path as an abrupt drop, not be mistaken for a
        # locally-requested shutdown.
        if not self._shutdown.is_set():
            raise ConnectionLostError("Basket closed the connection.")

    # ================================================================
    # ONE CONNECTED SESSION
    # ================================================================

    async def _run_session(self) -> None:
        """
        Runs the sender + receiver for exactly one live connection.
        Returns normally on clean shutdown, raises ConnectionLostError
        if the socket drops so the caller can reconnect.

        The receive loop blocks on the socket and will not wake up on
        its own when a shutdown is requested, so it is raced against
        the shutdown event here; whichever finishes first decides the
        outcome, and the loser is cancelled.
        """

        sender_task = asyncio.create_task(self._microphone_sender())
        receive_task = asyncio.create_task(self._receive_loop())
        shutdown_task = asyncio.create_task(self._shutdown.wait())

        try:
            done, pending = await asyncio.wait(
                {receive_task, shutdown_task},
                return_when=asyncio.FIRST_COMPLETED,
            )

            for task in pending:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

            if shutdown_task in done and receive_task not in done:
                # Shutdown was requested while still connected: close the
                # socket ourselves so nothing is left half-open, and
                # return normally (this is not a disconnection).
                await self.connection.close()
                return

            # receive_task finished first: propagate whatever it raised
            # (ConnectionLostError) or its normal return (shutdown was
            # already set by the time it noticed).
            receive_task.result()

        finally:
            sender_task.cancel()
            try:
                await sender_task
            except asyncio.CancelledError:
                pass

            # A dropped connection mid-turn should not leave the UI
            # thinking Quince is still recording or speaking.
            self._recording.clear()
            self._pipeline_busy.clear()
            self._playback_active.clear()
            self._awaiting_user.clear()
            self._awaiting_user_info = None
            self.microphone.disable()
            self.status.set(turn="idle")

    # ================================================================
    # MAIN LOOP (owns reconnection)
    # ================================================================

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()

        print_banner(
            hotkey=self._settings.input.push_to_talk_hotkey,
            ws_url=self._settings.basket.ws_url,
            voice=self._settings.tts.voice,
        )

        mic_ok = False
        try:
            self.microphone.open()
            mic_ok = True
        except AudioStreamError as exc:
            logger.warning("Microphone setup failed (%s). Voice push-to-talk disabled; CLI text input active.", exc)

        player_ok = False
        try:
            self.player.open()
            player_ok = True
        except AudioStreamError as exc:
            logger.warning("Audio player setup failed (%s). Audio playback disabled.", exc)

        try:
            self.hotkey.install()
        except Exception as exc:
            logger.warning("Could not install push-to-talk hotkey (%s): %s", self._settings.input.push_to_talk_hotkey, exc)
        self.status.start()
        self.status.set(turn="idle", connection="connecting")

        watchdog_task = asyncio.create_task(
            run_device_watchdog(
                self.microphone,
                self.player,
                self._settings.audio,
                self._shutdown,
                is_busy_fn=lambda: self._recording.is_set() or self._playback_active.is_set(),
            )
        )

        try:
            while not self._shutdown.is_set():
                self.status.set(connection="connecting")
                socket = await self.connection.connect_with_retry(self._shutdown)

                if socket is None:
                    self.status.set(connection="disconnected")
                    logger.error("Could not connect to Basket; Quince is shutting down.")
                    break

                self.status.set(connection="connected")
                if mic_ok:
                    logger.info("Push-to-talk active: hold %s", self._settings.input.push_to_talk_hotkey)

                try:
                    await self._run_session()
                    break

                except ConnectionLostError as exc:
                    self.status.set(turn="idle", connection="disconnected")
                    logger.warning("%s — attempting to reconnect.", exc)
                    await self.connection.close()
                    if not self._settings.basket.reconnect:
                        break
                    continue

        finally:
            self._shutdown.set()
            watchdog_task.cancel()
            try:
                await watchdog_task
            except asyncio.CancelledError:
                pass

            try:
                self.hotkey.uninstall()
            except Exception:
                pass
            await self.connection.close()
            if player_ok:
                self.player.close()
            if mic_ok:
                self.microphone.close()
            self.status.set(turn="idle", connection="disconnected")
            self.status.stop()
            logger.info("Quince client shut down cleanly.")

    def request_shutdown(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._shutdown.set)
