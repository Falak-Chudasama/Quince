"""
RtsiMachine — the deterministic RTSI state machine.

Pure with respect to I/O except through the injected `bridge`.
All state transitions are program-enforced; the LLM only chooses menu items.

NEVER writes to stdout.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
import urllib.parse
from typing import Any, Callable, Coroutine

from quince_mcp.bridge.protocol import BridgeError
from quince_mcp.rtsi.confirm import (
    AMBIGUOUS_RETRY_QUESTION,
    build_confirmation_question,
    parse_yes_no,
)
from quince_mcp.rtsi.prompts import RTSI_MODE_PROMPT
from quince_mcp.rtsi.render import (
    classify_causal_outcome,
    parse_snapshot_refs,
    render_history,
    render_observation,
    render_state_change,
)
from quince_mcp.rtsi.session import ActionRecord, PendingUser, RtsiSession, SessionManager
from quince_mcp.rtsi.speech import get_speak_line
from quince_mcp.rtsi.states import (
    ACT_TOOL_IDS,
    TAB_SELECTION_TOOLS,
    State,
    ToolClass,
    allowed_tools,
    get_tool_class,
)
from quince_mcp.rtsi.verification import (
    classify_termination_outcome,
    validate_browser_url,
    verify_task_completion,
)
from quince_mcp.tools.util import reset_summary, terminate_summary
from quince_mcp.utils.logging_setup import get_logger
from quince_mcp.utils.message import build_message

logger = get_logger("rtsi")


class RtsiMachine:
    """
    Implements the RTSI navigate protocol as a state machine over the existing
    `navigate` tool. All decisions that can be made by program ARE made by program.
    """

    def __init__(self, bridge: Any, settings: Any) -> None:
        self._bridge = bridge
        self._settings = settings
        self._sessions = SessionManager()

    def has_active_session(self) -> bool:
        """Return True while an RTSI session is active (non-ENDED)."""
        sess = self._sessions.get_or_none()
        return sess is not None and sess.state != State.ENDED

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def handle(
        self,
        tool_id: str,
        arguments: dict[str, Any],
        describe_root_fn: Callable[[], Coroutine[Any, Any, list[dict[str, Any]]]],
    ) -> dict[str, Any]:
        """
        Handle any root--browser* navigate call.
        Returns a build_message-shaped dict.
        """
        session = self._sessions.get_or_none()

        # Check expiry on every call.
        if session is not None and session.state != State.ENDED:
            expired, reason = session.is_expired(
                self._settings.max_duration_s, self._settings.idle_timeout_s
            )
            if expired:
                await self._end_session(session, reason)
                return build_message(
                    message="Browser control session expired.",
                    success=False,
                    error="session_expired",
                    terminate=True,
                )

        # Entry into the category.
        if tool_id == "root--browser":
            return await self._handle_entry(session, describe_root_fn, arguments)

        # If no session is active, any other browser tool is stale.
        if session is None or session.state == State.ENDED:
            return build_message(
                message="No active browser session. Navigate to root--browser to start.",
                success=False,
                error="session_ended",
                terminate=True,
            )

        session.touch()

        # Dispatch by state.
        if session.state == State.AWAITING_USER:
            return await self._handle_awaiting_user(session, tool_id, arguments)

        if session.state == State.ENTRY:
            return await self._handle_entry_tool(session, tool_id, arguments)

        if session.state in (State.DECIDE,):
            return await self._handle_decide(session, tool_id, arguments)

        if session.state == State.COMPARE:
            return await self._handle_compare(session, tool_id, arguments)

        if session.state == State.JUDGE:
            return await self._handle_judge(session, tool_id, arguments)

        return build_message(
            message="Unexpected RTSI state.",
            success=False, error="internal_error", terminate=True,
        )

    async def abort_active_session(self, outcome: str = "aborted") -> None:
        """Called by server.py on reset/terminate to clean up any active session."""
        session = self._sessions.get_or_none()
        if session is not None and session.state != State.ENDED:
            await self._end_session(session, outcome)

    # ------------------------------------------------------------------
    # Entry
    # ------------------------------------------------------------------

    async def _handle_entry(
        self,
        old_session: RtsiSession | None,
        describe_root_fn: Callable,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Handle navigate("root--browser") — create session, connect extension."""
        # Check extension connected.
        if not self._bridge.is_connected:
            return build_message(
                message="Chrome extension not connected",
                success=False,
                error="extension_not_connected",
                terminate=True,
            )

        # End old session if any.
        if old_session is not None:
            await self._end_session(old_session, "superseded")

        interrupted_prev = self._sessions.pop_interrupted_checkpoint()
        session = self._sessions.begin()
        if arguments:
            if arguments.get("task_id"):
                session.task_id = str(arguments["task_id"]).strip()[:48]
            if arguments.get("trace_id"):
                session.trace_id = str(arguments["trace_id"]).strip()[:48]
            session.set_goal(
                str(arguments.get("goal") or arguments.get("task") or arguments.get("query") or "")
            )
        session.record_trace_event("session_started", task_id=session.task_id, trace_id=session.trace_id)
        logger.info("RTSI session %s [trace=%s] started", session.id, session.trace_id)

        # Signal extension.
        try:
            await self._bridge.call("session.begin", {"session_id": session.id}, timeout=5.0)
        except Exception as exc:
            logger.warning("session.begin failed: %s", exc)

        # Get tab list.
        try:
            tabs_result = await self._bridge.call("tabs.list", {}, timeout=20.0)
            tabs = tabs_result.get("tabs", [])[:10]
        except Exception:
            tabs = []

        ext_version = self._bridge.connected_info.get("version", "?")

        entry_children = self._build_children_for_state(session)

        result = {
            "session_id": session.id,
            "task_id": session.task_id,
            "trace_id": session.trace_id,
            "tabs": tabs,
            "extension_version": ext_version,
            "hint": "Open a site, or use-current-tab if the user says 'this page'.",
        }
        if interrupted_prev is not None:
            result["interrupted_previous_session"] = {
                "session_id": interrupted_prev.get("session_id"),
                "goal": interrupted_prev.get("goal"),
                "step": interrupted_prev.get("step"),
                "status": "interrupted",
                "url_checkpoints": interrupted_prev.get("url_checkpoints", []),
            }

        extra = {
            "rtsi": self._rtsi_meta(session),
            "mode_prompt": RTSI_MODE_PROMPT,
            "speak": get_speak_line("root--browser"),
        }

        return build_message(
            message="Browser control started.",
            result=result,
            children=entry_children + [terminate_summary, reset_summary],
            was_category_call=True,
            terminate=False,
            success=True,
            extra=extra,
        )

    # ------------------------------------------------------------------
    # ENTRY state tools (tab selection before deciding)
    # ------------------------------------------------------------------

    async def _handle_entry_tool(
        self, session: RtsiSession, tool_id: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        allowed = allowed_tools(State.ENTRY)
        if tool_id not in allowed:
            return self._out_of_state(session, tool_id)

        if tool_id == "root--browser--list-tabs":
            return await self._do_list_tabs(session)

        # Tab selection tools from ENTRY
        return await self._do_tab_selection(session, tool_id, arguments, from_entry=True)

    # ------------------------------------------------------------------
    # DECIDE state
    # ------------------------------------------------------------------

    async def _handle_decide(
        self, session: RtsiSession, tool_id: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        allowed = allowed_tools(State.DECIDE, exits_open=session.exits_open)
        if tool_id not in allowed:
            return self._out_of_state(session, tool_id)

        tc = get_tool_class(tool_id)

        if tool_id == "root--browser--list-tabs":
            return await self._do_list_tabs(session)

        if tool_id in TAB_SELECTION_TOOLS or tool_id == "root--browser--close-tab":
            return await self._do_tab_selection(session, tool_id, arguments, from_entry=False)

        if tc == ToolClass.READ:
            return await self._do_read(session, tool_id, arguments)

        if tc == ToolClass.ACT:
            return await self._do_act(session, tool_id, arguments)

        if tool_id in ("root--browser--successful-termination", "root--browser--unsuccessful-termination"):
            return await self._do_termination(session, tool_id, arguments)

        if tool_id == "root--browser--cross-question":
            return await self._do_cross_question(session, arguments)

        return self._out_of_state(session, tool_id)

    # ------------------------------------------------------------------
    # COMPARE state
    # ------------------------------------------------------------------

    async def _handle_compare(
        self, session: RtsiSession, tool_id: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        if tool_id != "root--browser--record-comparison":
            return self._out_of_state(session, tool_id)

        session.internal_transitions += 1
        comparison = str(arguments.get("comparison", "")).strip()[:280]

        # Record into history.
        last_action = session.last_action
        sc = session.last_state_change or {}
        action_desc = last_action.ref_desc if last_action else ""
        summary_line = sc.get("summary_line", "")
        effect = sc.get("effect", "none")

        session.add_history(action_desc, summary_line, comparison, effect)
        logger.info("RTSI %s COMPARE recorded", session.id)

        # Merged COMPARE+JUDGE path when explicitly enabled and caller supplied next_decision
        if self._settings.merge_compare_judge and arguments.get("next_decision"):
            decision = str(arguments.get("next_decision")).strip()
            if decision == "continue":
                return await self._do_continue(session)
            if decision in ("successful-termination", "unsuccessful-termination"):
                term_id = f"root--browser--{decision}"
                key = "result_summary" if decision == "successful-termination" else "reason"
                term_args = {key: str(arguments.get("decision_summary") or comparison)[:300]}
                return await self._do_termination(session, term_id, term_args)

        # Transition to JUDGE.
        session.state = State.JUDGE
        judge_children = self._build_children_for_state(session)
        judge_msg = (
            "Input text changed but form not submitted yet. Choose continue to press Enter or click the Submit button."
            if session.unsubmitted_search
            else "Comparison recorded. Now judge: continue, terminate, or ask the user."
        )

        sc_text = self._render_sc(sc, action_desc, session.ref_desc)
        result = {
            "state_change_text": sc_text,
            "comparison_history": render_history(session.history),
            "step": session.step,
            "max_steps": self._settings.max_steps,
        }
        extra = {"rtsi": self._rtsi_meta(session)}
        return build_message(
            message=judge_msg,
            result=result,
            children=judge_children,
            was_category_call=True,
            terminate=False,
            success=True,
            extra=extra,
        )

    # ------------------------------------------------------------------
    # JUDGE state
    # ------------------------------------------------------------------

    async def _handle_judge(
        self, session: RtsiSession, tool_id: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        allowed = allowed_tools(State.JUDGE)
        if tool_id not in allowed:
            return self._out_of_state(session, tool_id)

        if tool_id == "root--browser--continue":
            return await self._do_continue(session)

        if tool_id in ("root--browser--successful-termination", "root--browser--unsuccessful-termination"):
            return await self._do_termination(session, tool_id, arguments)

        if tool_id == "root--browser--cross-question":
            return await self._do_cross_question(session, arguments)

        return self._out_of_state(session, tool_id)

    # ------------------------------------------------------------------
    # AWAITING_USER state
    # ------------------------------------------------------------------

    async def _handle_awaiting_user(
        self, session: RtsiSession, tool_id: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        if tool_id != "root--browser--provide-answer":
            return build_message(
                message="Waiting for the user to answer.",
                success=False,
                error="awaiting_user_answer",
                children=[],
                terminate=False,
            )

        if session.pending is None:
            return self._out_of_state(session, tool_id)

        # Check pending expiry.
        if time.time() > session.pending.expires_at:
            expired_pending = session.pending
            session.pending = None
            session.state = State.DECIDE
            session.exits_open = True
            if expired_pending.kind == "question":
                return build_message(
                    message="Question timed out without user answer.",
                    result={"user_answer": None, "timed_out": True, "note": "User did not answer in time; try another approach or report blocked."},
                    children=self._build_children_for_state(session),
                    was_category_call=True, terminate=False, success=True,
                    extra={"rtsi": self._rtsi_meta(session)},
                )
            session.declined_count += 1
            lock_key = self._action_signature(
                expired_pending.tool_id,
                expired_pending.arguments,
                session.current_state_fingerprint,
                session.observation_generation or 0,
            )
            session.irreversible_locks.add(lock_key)
            return build_message(
                message="Confirmation expired; treating as no.",
                result={"user_declined": True, "note": "Confirmation timed out; treated as no. Do not automatically retry."},
                children=self._build_children_for_state(session),
                was_category_call=True, terminate=False, success=True,
                extra={"rtsi": self._rtsi_meta(session)},
            )

        pending = session.pending
        answer = str(arguments.get("answer", "")).strip()
        polarity = parse_yes_no(answer)

        if pending.kind == "confirmation":
            return await self._handle_confirmation_answer(session, pending, polarity, answer)
        else:
            return await self._handle_question_answer(session, pending, polarity, answer)

    async def _handle_confirmation_answer(
        self,
        session: RtsiSession,
        pending: PendingUser,
        polarity: str,
        answer: str,
    ) -> dict[str, Any]:
        if polarity == "yes":
            # Re-send the action once with single-use confirm_token.
            session.pending = None
            args = dict(pending.arguments)
            args["confirm_token"] = pending.token
            return await self._do_act_execute(session, pending.tool_id, args, confirmed_retry=True)

        if polarity == "no":
            session.pending = None
            session.state = State.DECIDE
            session.exits_open = True
            session.declined_count += 1
            lock_key = self._action_signature(
                pending.tool_id,
                pending.arguments,
                session.current_state_fingerprint,
                session.observation_generation or 0,
            )
            session.irreversible_locks.add(lock_key)
            session.add_history(
                f"declined: {pending.tool_id}",
                "User declined the action.",
                None, "none"
            )
            result = {
                "user_declined": True,
                "note": "The user said no. Do not retry that action. Choose a different approach or stop.",
            }
            return build_message(
                message="User declined.",
                result=result,
                children=self._build_children_for_state(session),
                was_category_call=True, terminate=False, success=True,
                extra={"rtsi": self._rtsi_meta(session)},
            )

        # Ambiguous.
        if pending.attempts == 0:
            pending.attempts = 1
            q = AMBIGUOUS_RETRY_QUESTION
            await_user = {"kind": "confirmation", "question": q, "timeout_s": 60}
            return build_message(
                message="Waiting for the user's confirmation.",
                result={"question": q},
                children=[],
                was_category_call=True, terminate=False, success=True,
                extra={
                    "rtsi": self._rtsi_meta(session),
                    "await_user": await_user,
                    "speak": q,
                },
            )
        else:
            # Second ambiguous → treat as no.
            pending.attempts = 2
            return await self._handle_confirmation_answer(session, pending, "no", "")

    async def _handle_question_answer(
        self,
        session: RtsiSession,
        pending: PendingUser,
        polarity: str,
        answer: str,
    ) -> dict[str, Any]:
        # Answer never logged or stored in history.
        session.pending = None

        if not answer:
            session.state = State.DECIDE
            session.exits_open = True
            result = {
                "user_answer": None,
                "note": "The user did not answer.",
            }
        else:
            session.state = State.DECIDE
            session.exits_open = False
            obs = await self._get_observation(session)
            result = {"user_answer": answer}
            if obs is not None:
                result["observation"] = obs
                result["observation_id"] = session.observation_id
                result["observation_meta"] = {}

        return build_message(
            message="User answered.",
            result=result,
            children=self._build_children_for_state(session),
            was_category_call=True, terminate=False, success=True,
            extra={"rtsi": self._rtsi_meta(session), "replaces": "observation"},
        )

    # ------------------------------------------------------------------
    # Individual tool handlers
    # ------------------------------------------------------------------

    async def _do_list_tabs(self, session: RtsiSession) -> dict[str, Any]:
        try:
            result = await self._bridge.call("tabs.list", {}, timeout=20.0)
        except BridgeError as exc:
            return self._bridge_error(session, exc)
        return build_message(
            message="Tab list retrieved.",
            result=result,
            children=self._build_children_for_state(session),
            was_category_call=True, terminate=False, success=True,
            extra={"rtsi": self._rtsi_meta(session)},
        )

    async def _do_tab_selection(
        self, session: RtsiSession, tool_id: str, arguments: dict[str, Any], from_entry: bool
    ) -> dict[str, Any]:
        """Tab-selection actions: always skip Compare/Judge, deliver fresh observation."""
        method_map = {
            "root--browser--open-tab": "tabs.open",
            "root--browser--use-current-tab": "tabs.use_current",
            "root--browser--switch-tab": "tabs.switch",
            "root--browser--close-tab": "tabs.close",
        }
        method = method_map.get(tool_id)
        if method is None:
            return self._out_of_state(session, tool_id)

        session.internal_transitions += 1
        params = self._translate_args(tool_id, arguments)
        if tool_id == "root--browser--open-tab":
            ok_url, url_err = validate_browser_url(params.get("url", ""))
            if not ok_url:
                if not from_entry:
                    session.state = State.DECIDE
                    session.exits_open = True
                return build_message(
                    message=f"Tab URL rejected: {url_err}",
                    result={"ok": False, "error": "blocked_url_scheme", "message": url_err, "recoverable": True},
                    children=self._build_children_for_state(session),
                    was_category_call=True, terminate=False, success=False,
                    extra={"rtsi": self._rtsi_meta(session), "recoverable": True},
                )
        speak = get_speak_line(tool_id, arguments)

        try:
            tab_result = await self._bridge.call(method, params, timeout=20.0)
        except BridgeError as exc:
            # Error stays in ENTRY if from_entry, else DECIDE(exits_open=True).
            if not from_entry:
                session.state = State.DECIDE
                session.exits_open = True
            return build_message(
                message=f"Tab operation failed: {exc.bridge_message}",
                result={
                    "ok": False,
                    "error": exc.code,
                    "message": exc.bridge_message,
                    "data": exc.data,
                    "recoverable": True,
                },
                children=self._build_children_for_state(session),
                was_category_call=True, terminate=False, success=False,
                extra={"rtsi": self._rtsi_meta(session), "recoverable": True},
            )

        # Update session tab_id.
        new_tab_id = tab_result.get("tab_id")
        if tool_id == "root--browser--close-tab":
            new_tab_id = tab_result.get("next_tab_id")

        session.tab_id = new_tab_id
        session.state = State.DECIDE
        session.exits_open = session.tab_id is not None
        session.consecutive_read_count = 0
        session.stall_level = 0
        if isinstance(tab_result.get("url"), str):
            tab_url = tab_result["url"]
            session.record_url_checkpoint(tab_url)
            if not tab_url.startswith(("about:", "chrome:")):
                session.tab_navigated = True
                session.record_observation(url=tab_url, title=str(tab_result.get("title") or ""))

        # Deliver fresh observation.
        obs = await self._get_observation(session) if session.tab_id else None

        result: dict[str, Any] = {**tab_result}
        if obs is not None:
            result["observation"] = obs
            result["observation_id"] = session.observation_id
        elif session.tab_id is None:
            result["note"] = "No tab is controlled now. Open a tab or terminate."

        extra: dict[str, Any] = {"rtsi": self._rtsi_meta(session), "replaces": "observation"}
        self._attach_pending_screenshot(session, extra)
        if speak:
            extra["speak"] = speak

        return build_message(
            message=f"Tab operation done.",
            result=result,
            children=self._build_children_for_state(session),
            was_category_call=True, terminate=False, success=True,
            extra=extra,
        )

    async def _do_read(
        self, session: RtsiSession, tool_id: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """READ tool: snapshot, find, read-text, take-screenshot."""
        if session.tab_id is None:
            return self._no_tab_error(session)

        session.consecutive_read_count += 1
        session.internal_transitions += 1
        session.state = State.DECIDE
        session.exits_open = True

        if session.consecutive_read_count >= 3:
            session.stall_level = max(session.stall_level, 1)
            session.recovery_directive = (
                "Multiple consecutive READ steps without acting. Use the information you already read to click, "
                "navigate, scroll, call cross-question, or finish with successful-termination / unsuccessful-termination."
            )
            if session.consecutive_read_count >= 4 and tool_id != "root--browser--take-screenshot":
                obs = await self._get_observation(session)
                err_res: dict[str, Any] = {
                    "ok": False,
                    "error": "repeated_read",
                    "recoverable": True,
                    "message": session.recovery_directive,
                    "observation_id": session.observation_id,
                }
                if obs is not None:
                    err_res["observation"] = obs
                extra_rr: dict[str, Any] = {"rtsi": self._rtsi_meta(session), "recoverable": True}
                if obs is not None:
                    extra_rr["replaces"] = "observation"
                return build_message(
                    message=session.recovery_directive,
                    result=err_res,
                    children=self._build_children_for_state(session),
                    was_category_call=True, terminate=False, success=False,
                    extra=extra_rr,
                )

        if tool_id == "root--browser--take-screenshot":
            shot = await self._capture_screenshot(session)
            if not shot:
                return build_message(
                    message="Screenshot capture unavailable on this tab.",
                    result={"ok": False, "error": "screenshot_unavailable", "recoverable": True},
                    children=self._build_children_for_state(session),
                    was_category_call=True, terminate=False, success=False,
                    extra={"rtsi": self._rtsi_meta(session), "recoverable": True},
                )
            extra_shot: dict[str, Any] = {"rtsi": self._rtsi_meta(session), "rtsi_screenshot": shot}
            return build_message(
                message="Screenshot captured. Inspect the visual view and choose your next action.",
                result={"ok": True, "captured": True, "url": shot.get("url", ""), "title": shot.get("title", "")},
                children=self._build_children_for_state(session),
                was_category_call=True, terminate=False, success=True,
                extra=extra_shot,
            )

        method_map = {
            "root--browser--refresh-page": "page.snapshot",
            "root--browser--find-in-page": "page.find",
            "root--browser--read-text": "page.read_text",
        }
        method = method_map.get(tool_id)
        if method is None:
            return self._out_of_state(session, tool_id)

        params = {"tab_id": session.tab_id}
        params.update(self._translate_args(tool_id, arguments))

        try:
            read_result = await self._bridge.call(method, params, timeout=8.0)
        except BridgeError as exc:
            session.exits_open = True
            return self._bridge_error(session, exc)

        result: dict[str, Any] = {**read_result}
        session.read_actions += 1

        # refresh-page delivers a new observation.
        if tool_id == "root--browser--refresh-page":
            snap_meta = read_result.get("observation_meta") or read_result.get("page") or {}
            snap_url = str(snap_meta.get("url") or "")
            text = render_observation(
                read_result,
                unsubmitted_search=session.unsubmitted_search,
                recovery_directive=session.recovery_directive,
                visited_notes=session.visited_page_notes(current_url=snap_url),
            )
            session.ref_desc = parse_snapshot_refs(text)
            session.observation_generation = read_result.get("generation")
            session.observation_id += 1
            session.current_state_fingerprint = self._compute_fingerprint(session, snap=read_result)
            if snap_url:
                session.record_url_checkpoint(snap_url)
            session.record_observation(
                url=snap_url,
                title=str(snap_meta.get("title") or ""),
                text=str(read_result.get("text") or ""),
            )
            result["observation"] = text
            result["observation_id"] = session.observation_id
            extra: dict[str, Any] = {"rtsi": self._rtsi_meta(session), "replaces": "observation"}
            if len(session.ref_desc) == 0 and session.stall_level >= 1:
                shot = await self._capture_screenshot(session)
                if shot:
                    extra["rtsi_screenshot"] = shot
        else:
            if tool_id == "root--browser--find-in-page" and isinstance(read_result.get("counts"), dict):
                c = read_result["counts"]
                result["summary"] = (
                    f"{c.get('in_viewport', 0)} in viewport, "
                    f"{c.get('above_viewport', 0)} above viewport, "
                    f"{c.get('below_viewport', 0)} below viewport"
                )
            read_excerpt = str(read_result.get("text") or result.get("summary") or "")
            if read_excerpt:
                cur_u = session.url_checkpoints[-1] if session.url_checkpoints else ""
                session.record_observation(url=cur_u, text=read_excerpt)
            if session.consecutive_read_count >= 2:
                result["directive"] = (
                    session.recovery_directive
                    or "Page text read cleanly. Do not repeat read-text; choose the next action or terminate with your answer."
                )
            extra = {"rtsi": self._rtsi_meta(session)}
            self._attach_pending_screenshot(session, extra)

        return build_message(
            message=result.get("directive") or "Read complete.",
            result=result,
            children=self._build_children_for_state(session),
            was_category_call=True, terminate=False, success=True,
            extra=extra,
        )

    async def _do_act(
        self, session: RtsiSession, tool_id: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Dispatch an ACT tool (non-tab-selection)."""
        if session.tab_id is None:
            return self._no_tab_error(session)

        # Check step cap.
        if session.step >= self._settings.max_steps:
            await self._end_session(session, "step_limit")
            return self._step_limit_response(session)

        # Prevent re-execution of previously declined/expired/uncertain irreversible actions.
        target_ref = str(arguments.get("ref") or arguments.get("container_ref") or "")
        fp = session.current_state_fingerprint
        sig = self._action_signature(tool_id, arguments, fp, session.observation_generation or 0)
        if sig in session.irreversible_locks:
            obs = await self._get_observation(session)
            msg = "This sensitive action was previously declined, expired, or has uncertain execution status. Inspect the page instead of retrying it."
            result_lock: dict[str, Any] = {
                "ok": False,
                "error": "irreversible_action_locked",
                "recoverable": False,
                "message": msg,
                "observation_id": session.observation_id,
            }
            if obs is not None:
                result_lock["observation"] = obs
            extra_lock: dict[str, Any] = {"rtsi": self._rtsi_meta(session), "recoverable": False}
            if obs is not None:
                extra_lock["replaces"] = "observation"
            return build_message(
                message=msg,
                result=result_lock,
                children=self._build_children_for_state(session),
                was_category_call=True,
                terminate=False,
                success=False,
                extra=extra_lock,
            )

        # Stall / repeat-action breaker: temporarily block repeating an identical
        # dead (tool_name, target_ref) against an unchanged state fingerprint.
        if (tool_id, target_ref, fp) in session.blocked_dead_actions:
            count = session.repeat_counter.get(sig, 1) + 1
            session.repeat_counter[sig] = count
            if count >= 5:
                await self._end_session(session, "repeat_limit")
                return self._repeat_limit_response()

            directive = session.recovery_directive or (
                f"Blocked repeating {tool_id.split('--')[-1]} on {target_ref or 'page'} — "
                "it already had NO_EFFECT and the page did not change. "
                "Try scrolling, pressing Escape to dismiss overlays, or choosing a different element."
            )
            session.recovery_directive = directive
            session.state = State.DECIDE
            session.exits_open = True
            obs = await self._get_observation(session)
            result: dict[str, Any] = {
                "ok": False,
                "error": "repeated_dead_action",
                "recoverable": True,
                "message": directive,
                "observation_id": session.observation_id,
            }
            if obs is not None:
                result["observation"] = obs
            extra: dict[str, Any] = {"rtsi": self._rtsi_meta(session), "recoverable": True}
            if obs is not None:
                extra["replaces"] = "observation"
            return build_message(
                message=directive,
                result=result,
                children=self._build_children_for_state(session),
                was_category_call=True,
                terminate=False,
                success=False,
                extra=extra,
            )

        return await self._do_act_execute(session, tool_id, arguments)

    async def _do_act_execute(
        self,
        session: RtsiSession,
        tool_id: str,
        arguments: dict[str, Any],
        *,
        confirmed_retry: bool = False,
    ) -> dict[str, Any]:
        """Execute an ACT tool and route through Compare/Judge or adaptive."""
        method_map = {
            "root--browser--navigate": "tabs.navigate",
            "root--browser--click": "act.click",
            "root--browser--type-text": "act.type",
            "root--browser--press-key": "act.press_key",
            "root--browser--scroll": "act.scroll",
            "root--browser--select-option": "act.select",
            "root--browser--set-checked": "act.set_checked",
            "root--browser--hover": "act.hover",
            "root--browser--fill-form": "act.fill_form",
            "root--browser--wait": "act.wait",
        }
        method = method_map.get(tool_id)
        if method is None:
            return self._out_of_state(session, tool_id)

        params = {"tab_id": session.tab_id}
        params.update(self._translate_args(tool_id, arguments))
        if method == "tabs.navigate" and params.get("action") == "goto":
            ok_url, url_err = validate_browser_url(params.get("url", ""))
            if not ok_url:
                session.state = State.DECIDE
                session.exits_open = True
                return build_message(
                    message=f"Navigation URL rejected: {url_err}",
                    result={"ok": False, "error": "blocked_url_scheme", "message": url_err, "recoverable": True},
                    children=self._build_children_for_state(session),
                    was_category_call=True, terminate=False, success=False,
                    extra={"rtsi": self._rtsi_meta(session), "recoverable": True},
                )

        if session.observation_generation is not None and "expected_generation" not in params:
            params["expected_generation"] = session.observation_generation

        timeout = 15.0
        if method == "act.wait":
            timeout = float(params.get("seconds", 5)) + 5.0
        elif method in ("tabs.navigate", "tabs.open"):
            timeout = 25.0

        if not confirmed_retry:
            session.step += 1
        session.internal_transitions += 1

        # Build action desc for history.
        ref = arguments.get("ref", "")
        ref_name = session.ref_desc.get(ref, ref) if ref else ""
        action_desc = self._build_action_desc(tool_id, arguments, ref_name)
        pre_fp = session.current_state_fingerprint

        try:
            act_result = await self._bridge.call(method, {**params, "_trace_id": session.trace_id}, timeout=timeout)
            session.paused = False
        except asyncio.CancelledError:
            session.record_trace_event("cancelled", tool_id=tool_id)
            await self._end_session(session, "cancelled")
            raise
        except BridgeError as exc:
            session.record_trace_event("bridge_error", tool_id=tool_id, code=exc.code, message=exc.bridge_message)
            if exc.code == "paused_by_user":
                session.paused = True
                self._sessions.save_checkpoint(session)
                session.state = State.DECIDE
                session.exits_open = True
                return build_message(
                    message="Browser automation paused by the user. Resume in the extension and retry or stop.",
                    result={
                        "ok": False,
                        "error": "paused_by_user",
                        "paused": True,
                        "recoverable": True,
                        "message": exc.bridge_message,
                    },
                    children=self._build_children_for_state(session),
                    was_category_call=True, terminate=False, success=False,
                    extra={"rtsi": self._rtsi_meta(session), "recoverable": True},
                )

            session.failure_streak += 1
            if exc.code == "confirmation_required":
                return await self._handle_confirmation_required(session, tool_id, arguments, exc)

            if exc.code == "execution_uncertain" or exc.data.get("recoverable") is False:
                lock_sig = self._action_signature(tool_id, arguments, pre_fp, session.observation_generation or 0)
                session.irreversible_locks.add(lock_sig)
                recoverable = False
            else:
                recoverable = exc.code not in ("extension_not_connected", "session_expired", "session_ended")
            # Error recovery: fresh observation for stale_ref / not_found / covered_by / not_visible / uncertain.
            result: dict[str, Any] = {
                "ok": False,
                "error": exc.code,
                "recoverable": recoverable,
                "message": exc.bridge_message,
                "hint": exc.data.get("hint", ""),
                "data": exc.data,
            }
            if exc.code in ("stale_ref", "not_found", "not_visible", "covered_by", "content_script_timeout", "execution_uncertain"):
                obs = await self._get_observation(session)
                if obs:
                    result["observation"] = obs
                    result["observation_id"] = session.observation_id

            # Check failure streak.
            if session.failure_streak >= 5:
                await self._end_session(session, "failure_limit")
                return self._failure_limit_response(session)

            session.state = State.DECIDE
            session.exits_open = True
            extra_err: dict[str, Any] = {"rtsi": self._rtsi_meta(session), "recoverable": recoverable}
            if "observation" in result:
                extra_err["replaces"] = "observation"
            return build_message(
                message=f"Action failed: {exc.bridge_message}",
                result=result,
                children=self._build_children_for_state(session),
                was_category_call=True, terminate=False, success=False,
                extra=extra_err,
            )

        session.failure_streak = 0

        sc = dict(act_result.get("state_change") or act_result)  # bridge may nest under state_change
        causal_outcome = classify_causal_outcome(sc)
        sc["causal_outcome"] = causal_outcome

        if causal_outcome in ("NAVIGATED", "DOM_UPDATED", "VALUE_CHANGED", "SCROLLED") or method == "tabs.navigate":
            session.successful_mutations += 1

        target_ref = str(arguments.get("ref") or arguments.get("container_ref") or "")
        target_role = (
            (sc.get("target") or {}).get("role")
            or (session.ref_desc.get(target_ref, "").split(" ")[0] if target_ref else "")
            or (sc.get("focus") or {}).get("after_role")
            or ""
        )
        session.last_causal_outcome = causal_outcome
        session.last_target_role = target_role

        # Track unsubmitted search/input edits and explicit submissions accurately.
        is_enter_submit = (
            tool_id == "root--browser--press-key"
            and "enter" in str(params.get("key", "")).lower()
        )
        is_type_submit = (
            tool_id == "root--browser--type-text"
            and bool(params.get("submit"))
        )
        wants_no_submit = any(
            phrase in (session.goal or "").lower()
            for phrase in ("without submitting", "do not submit", "don't submit", "no submit")
        )
        if causal_outcome == "NAVIGATED" or is_type_submit or is_enter_submit:
            session.search_submitted = True
            session.unsubmitted_search = False
            session.premature_exit_rejected = False
            if causal_outcome == "NAVIGATED":
                session.tab_navigated = True
        elif causal_outcome == "VALUE_CHANGED" and tool_id == "root--browser--type-text" and not wants_no_submit:
            session.unsubmitted_search = True
            session.premature_exit_rejected = False
        elif causal_outcome == "DOM_UPDATED" and not sc.get("autocomplete_appeared") and bool((sc.get("dom") or {}).get("added")):
            session.unsubmitted_search = False
            session.premature_exit_rejected = False

        # Update observation generation from state change before computing new fingerprint.
        new_gen = sc.get("after", {}).get("generation") or sc.get("generation")
        if new_gen is not None:
            session.observation_generation = new_gen

        new_fp = self._compute_fingerprint(session, sc=sc)
        session.consecutive_read_count = 0
        after_url = (sc.get("after") or {}).get("url")
        after_title = (sc.get("after") or {}).get("title") or ""
        if after_url:
            session.record_url_checkpoint(str(after_url))
            session.record_observation(url=str(after_url), title=str(after_title))
        rolling_target = (
            f"scroll:{str(params.get('direction', '')).lower()}"
            if tool_id == "root--browser--scroll"
            else target_ref
        )
        session.record_rolling_action(tool_id, rolling_target, causal_outcome, pre_fp)

        # Stall / oscillation / scroll-loop / progressive escalation guard.
        sig = self._action_signature(tool_id, arguments, pre_fp, session.observation_generation or 0)
        no_effect_streak = session.consecutive_no_effect_count()
        scroll_streak = session.consecutive_scroll_count()
        oscillating = session.is_oscillating()
        is_stalled_step = causal_outcome == "NO_EFFECT" or sc.get("no_visible_change") or oscillating or scroll_streak >= 4

        if is_stalled_step:
            if causal_outcome == "NO_EFFECT" or sc.get("no_visible_change"):
                count = session.repeat_counter.get(sig, 0) + 1
                session.repeat_counter[sig] = count
                session.blocked_dead_actions.add((tool_id, target_ref, pre_fp))
                session.blocked_dead_actions.add((tool_id, target_ref, new_fp))
                if count >= 5 or no_effect_streak >= 5:
                    await self._end_session(session, "repeat_limit")
                    return self._repeat_limit_response(session)

            if scroll_streak >= 4 and not oscillating and no_effect_streak == 0:
                session.stall_level = max(session.stall_level, 2)
                directive = (
                    f"{scroll_streak} consecutive scroll actions without reading or clicking a result. "
                    "Stop scrolling — use find-in-page, read-text, click a visible link, or navigate/terminate."
                )
                session.recovery_directive = directive
                sc["loop_warning"] = directive
                sc["recovery_directive"] = directive
                if session.pending_screenshot is None:
                    session.pending_screenshot = await self._capture_screenshot(session)
            elif no_effect_streak >= 3 or (oscillating and (no_effect_streak >= 1 or scroll_streak >= 3)):
                session.stall_level = 2
                prev_checkpoint = session.url_checkpoints[-2] if len(session.url_checkpoints) >= 2 else ""
                back_hint = f" or navigate(action='back') toward {prev_checkpoint}" if prev_checkpoint else ""
                directive = (
                    "Repeated stalled actions / oscillation detected. Escalated to full-page view & screenshot: "
                    f"use find-in-page, scroll, press Escape to close modals{back_hint}, or ask the user via cross-question."
                )
                session.recovery_directive = directive
                sc["loop_warning"] = directive
                sc["recovery_directive"] = directive
                if session.pending_screenshot is None:
                    session.pending_screenshot = await self._capture_screenshot(session)
            elif no_effect_streak >= 2 or oscillating:
                session.stall_level = max(session.stall_level, 1)
                directive = (
                    "2 consecutive actions had NO_EFFECT. Stop repeating dead interactions — "
                    "next observation uses full-page DOM; try find-in-page, scroll, press Escape, or choosing another element."
                )
                session.recovery_directive = directive
                sc["loop_warning"] = directive
                sc["recovery_directive"] = directive
        else:
            session.stall_level = 0
            session.recovery_directive = ""
            session.pending_screenshot = None
            if new_fp != pre_fp:
                session.blocked_dead_actions.clear()

        session.current_state_fingerprint = new_fp

        # Record action & trace event + persist checkpoint.
        session.last_action = ActionRecord(
            tool_id=tool_id,
            args=arguments,
            ref_desc=action_desc,
            signature=sig,
        )
        session.last_state_change = sc
        session.record_trace_event(
            "act_complete",
            tool_id=tool_id,
            causal_outcome=causal_outcome,
            url=str(after_url or ""),
        )
        self._sessions.save_checkpoint(session)

        # Policy routing.
        sc_text = self._render_sc(sc, action_desc, session.ref_desc)
        policy = self._settings.judge_policy

        go_adaptive = False
        if policy == "adaptive":
            go_adaptive = self._is_clean_act(sc)

        force_compare_judge = sc.get("loop_warning") is not None

        if go_adaptive and not force_compare_judge:
            # Skip Compare/Judge — go directly to DECIDE with fresh observation.
            session.state = State.DECIDE
            session.exits_open = True
            obs = await self._get_observation(session)
            result = {
                "state_change_text": sc_text,
                "observation": obs,
                "observation_id": session.observation_id,
            }
            extra_adaptive: dict[str, Any] = {"rtsi": self._rtsi_meta(session), "replaces": "observation"}
            self._attach_pending_screenshot(session, extra_adaptive)
            return build_message(
                message="Action done.",
                result=result,
                children=self._build_children_for_state(session),
                was_category_call=True, terminate=False, success=True,
                extra=extra_adaptive,
            )

        nav_obs: str | None = None
        if sc.get("navigated"):
            nav_obs = await self._get_observation(session)

        # Go to COMPARE -> JUDGE (or merged 1-step COMPARE+JUDGE when enabled via optional args).
        session.state = State.COMPARE

        compare_children = self._build_children_for_state(session)
        result = {
            "state_change_text": sc_text,
            "action": action_desc,
            "instruction": "Write one short comparison of what changed (or that nothing changed).",
        }
        if nav_obs is not None:
            result["observation"] = nav_obs
            result["observation_id"] = session.observation_id
        return build_message(
            message="Action done. Compare what changed.",
            result=result,
            children=compare_children,
            was_category_call=True, terminate=False, success=True,
            extra={"rtsi": self._rtsi_meta(session)},
        )

    async def _do_continue(self, session: RtsiSession) -> dict[str, Any]:
        """JUDGE → continue → DECIDE with fresh observation (auto-escalated on stalls)."""
        session.state = State.DECIDE
        session.exits_open = session.stall_level >= 1
        obs = await self._get_observation(session)
        result = {
            "observation": obs,
            "observation_id": session.observation_id,
        }
        extra: dict[str, Any] = {"rtsi": self._rtsi_meta(session), "replaces": "observation"}
        self._attach_pending_screenshot(session, extra)
        return build_message(
            message="Continuing. Here is the current page.",
            result=result,
            children=self._build_children_for_state(session),
            was_category_call=True, terminate=False, success=True,
            extra=extra,
        )

    async def _do_termination(
        self, session: RtsiSession, tool_id: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Handle successful-termination or unsuccessful-termination with genuine verification."""
        is_success = tool_id == "root--browser--successful-termination"
        summary_key = "result_summary" if is_success else "reason"
        summary = str(arguments.get(summary_key, "")).strip()[:300]

        # Fast-path premature exit check before fetching final snapshot (preserves single-call mock trajectories)
        if is_success and session.unsubmitted_search:
            pre_report = verify_task_completion(session, summary, "", "", "")
            if not pre_report.passed and pre_report.error_code == "premature_exit_blocked":
                session.premature_exit_rejected = True
                session.verification_rejections += 1
                session.state = State.DECIDE
                session.exits_open = True
                obs = await self._get_observation(session)
                result_pre: dict[str, Any] = {
                    "ok": False,
                    "error": "premature_exit_blocked",
                    "recoverable": True,
                    "message": pre_report.reason,
                    "observation_id": session.observation_id,
                    "verification": pre_report.to_dict(),
                }
                if obs is not None:
                    result_pre["observation"] = obs
                extra_pre: dict[str, Any] = {"rtsi": self._rtsi_meta(session), "recoverable": True}
                if obs is not None:
                    extra_pre["replaces"] = "observation"
                return build_message(
                    message=pre_report.reason,
                    result=result_pre,
                    children=self._build_children_for_state(session),
                    was_category_call=True,
                    terminate=False,
                    success=False,
                    extra=extra_pre,
                )

        # Fetch fresh page observation to verify final state and capture supporting evidence
        final_url = ""
        final_title = ""
        final_text = ""
        fresh_snap: dict[str, Any] | None = None
        if session.tab_id is not None:
            try:
                fresh_snap = await self._bridge.call(
                    "page.snapshot",
                    {"tab_id": session.tab_id, "scope": "viewport", "max_chars": 2500},
                    timeout=5.0,
                )
                meta = fresh_snap.get("observation_meta") or fresh_snap.get("page") or {}
                final_url = str(meta.get("url") or "")
                final_title = str(meta.get("title") or "")
                final_text = str(fresh_snap.get("text") or "")
                session.record_observation(url=final_url, title=final_title, text=final_text)
            except Exception as exc:
                logger.debug("Final verification snapshot failed: %s", exc)

        if is_success:
            report = verify_task_completion(session, summary, final_url, final_title, final_text)
            if not report.passed:
                session.verification_rejections += 1
                if session.verification_rejections <= 2 and session.step < self._settings.max_steps:
                    session.state = State.DECIDE
                    session.exits_open = True
                    obs_text = (
                        render_observation(
                            fresh_snap,
                            unsubmitted_search=session.unsubmitted_search,
                            recovery_directive=report.reason,
                        )
                        if fresh_snap is not None
                        else None
                    )
                    if obs_text is not None:
                        session.ref_desc = parse_snapshot_refs(obs_text)
                        session.observation_id += 1
                    result_rej: dict[str, Any] = {
                        "ok": False,
                        "error": report.error_code or "verification_failed",
                        "recoverable": True,
                        "message": report.reason,
                        "observation_id": session.observation_id,
                        "verification": report.to_dict(),
                    }
                    if obs_text is not None:
                        result_rej["observation"] = obs_text
                    extra_rej: dict[str, Any] = {"rtsi": self._rtsi_meta(session), "recoverable": True}
                    if obs_text is not None:
                        extra_rej["replaces"] = "observation"
                    return build_message(
                        message=report.reason,
                        result=result_rej,
                        children=self._build_children_for_state(session),
                        was_category_call=True,
                        terminate=False,
                        success=False,
                        extra=extra_rej,
                    )
        else:
            report = verify_task_completion(session, summary, final_url, final_title, final_text)

        outcome_status, completion_status = classify_termination_outcome(
            is_success=is_success,
            reason=summary if not is_success else report.reason,
            report=report,
            session=session,
        )
        msg_success = outcome_status == "success"

        controlled_tabs = session.tab_id and [session.tab_id] or []
        recent = session.history[-5:] if session.history else []
        rtsi_outcome = {
            "status": outcome_status,
            "completion_status": completion_status,
            "task_id": session.task_id,
            "trace_id": session.trace_id,
            "summary": summary,
            "failure_reason": "" if msg_success else (report.reason or summary),
            "steps": session.step,
            "final_url": final_url,
            "final_title": final_title,
            "controlled_tabs": controlled_tabs,
            "evidence_urls": report.evidence_urls,
            "evidence_excerpts": report.evidence_excerpts,
            "verification": report.to_dict(),
            "trace_events": list(session.trace_events[-25:]),
            "recent_comparisons": [
                {"action": h.action, "comparison": h.comparison}
                for h in recent
            ],
        }

        ends_loop = self._settings.termination_ends_loop
        logger.info(
            "RTSI %s %s (%s) in %d steps — %s",
            session.id, outcome_status, completion_status, session.step, summary[:60]
        )

        await self._end_session(session, outcome_status)

        if ends_loop:
            return build_message(
                message=f"Browser task {'done' if msg_success else 'stopped'}.",
                result={"rtsi_outcome": rtsi_outcome},
                children=[],
                was_category_call=False, terminate=True, success=msg_success or not is_success,
                extra={"rtsi_outcome": rtsi_outcome},
            )
        else:
            # Return root menu for multi-task chaining.
            from quince_mcp.tool_tree import root
            from quince_mcp.server import _describe_children
            root_children = await _describe_children(root)
            root_children.append(terminate_summary)
            return build_message(
                message="Browser task finished.",
                result={"rtsi_outcome": rtsi_outcome},
                children=root_children,
                was_category_call=True, terminate=False, success=msg_success or not is_success,
            )

    async def _do_cross_question(
        self, session: RtsiSession, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Pause and ask the user a question."""
        question = str(arguments.get("question", "")).strip()[:200]
        pending = PendingUser(
            kind="question",
            tool_id="",
            arguments={},
            token="",
            question=question,
            attempts=0,
            expires_at=time.time() + 120,
        )
        session.pending = pending
        session.state = State.AWAITING_USER

        await_user = {"kind": "question", "question": question, "timeout_s": 120}
        extra = {
            "rtsi": self._rtsi_meta(session),
            "await_user": await_user,
            "speak": question,
        }
        return build_message(
            message="Waiting for the user's answer.",
            result={"question": question},
            children=[],
            was_category_call=True, terminate=False, success=True,
            extra=extra,
        )

    async def _handle_confirmation_required(
        self,
        session: RtsiSession,
        tool_id: str,
        arguments: dict[str, Any],
        exc: BridgeError,
    ) -> dict[str, Any]:
        """Risk gate triggered — pause and ask the user."""
        risk_data = exc.data.get("action", {})
        name = risk_data.get("name", arguments.get("ref", "action"))
        host = risk_data.get("host", "this site")
        token = exc.data.get("pending_token", secrets.token_urlsafe(16))

        question = build_confirmation_question(name, host, tool_id)

        pending = PendingUser(
            kind="confirmation",
            tool_id=tool_id,
            arguments=arguments,
            token=token,
            question=question,
            attempts=0,
            expires_at=time.time() + 60,
        )
        session.pending = pending
        session.state = State.AWAITING_USER

        await_user = {"kind": "confirmation", "question": question, "timeout_s": 60}
        extra = {
            "rtsi": self._rtsi_meta(session),
            "await_user": await_user,
            "speak": question,
        }
        return build_message(
            message="Waiting for the user's confirmation.",
            result={"question": question},
            children=[],
            was_category_call=True, terminate=False, success=True,
            extra=extra,
        )

    # ------------------------------------------------------------------
    # Observation delivery
    # ------------------------------------------------------------------

    async def _capture_screenshot(self, session: RtsiSession) -> dict[str, Any] | None:
        if session.tab_id is None:
            return None
        try:
            res = await self._bridge.call("page.screenshot", {"tab_id": session.tab_id}, timeout=8.0)
            if isinstance(res, dict) and res.get("data_base64"):
                return {
                    "mime_type": str(res.get("mime_type") or "image/jpeg"),
                    "data_base64": str(res["data_base64"]),
                    "url": str(res.get("url") or ""),
                    "title": str(res.get("title") or ""),
                }
        except Exception as exc:
            logger.debug("Screenshot capture skipped: %s", exc)
        return None

    @staticmethod
    def _attach_pending_screenshot(session: RtsiSession, extra: dict[str, Any]) -> None:
        if session.pending_screenshot is not None:
            extra["rtsi_screenshot"] = session.pending_screenshot
            session.pending_screenshot = None

    async def _get_observation(self, session: RtsiSession) -> str | None:
        if session.tab_id is None:
            return None
        use_full = session.stall_level >= 1
        scope = "full" if use_full else "viewport"
        max_chars = (
            min(12000, self._settings.snapshot_max_chars * 2)
            if use_full
            else self._settings.snapshot_max_chars
        )
        try:
            snap = await self._bridge.call(
                "page.snapshot",
                {
                    "tab_id": session.tab_id,
                    "scope": scope,
                    "max_chars": max_chars,
                },
                timeout=8.0,
            )
            obs_meta = snap.get("observation_meta") or snap.get("page") or {}
            url = obs_meta.get("url") or (snap.get("page") or {}).get("url")
            title = obs_meta.get("title") or (snap.get("page") or {}).get("title") or ""
            text = render_observation(
                snap,
                unsubmitted_search=session.unsubmitted_search,
                recovery_directive=session.recovery_directive,
                visited_notes=session.visited_page_notes(current_url=str(url or "")),
            )
            session.ref_desc = parse_snapshot_refs(text)
            session.observation_generation = snap.get("generation")
            session.observation_id += 1
            session.current_state_fingerprint = self._compute_fingerprint(session, snap=snap)
            if url:
                session.record_url_checkpoint(str(url))
            session.record_observation(url=str(url or ""), title=str(title), text=str(snap.get("text") or ""))
            if session.stall_level >= 2:
                shot = await self._capture_screenshot(session)
                if shot:
                    session.pending_screenshot = shot
            return text
        except Exception as exc:
            logger.warning("Snapshot failed: %s", exc)
            return None

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _build_children_for_state(self, session: RtsiSession) -> list[dict[str, Any]]:
        """
        Build the children list from the browser tools.py QuinceTool objects
        filtered to the allowed set for the current state.
        """
        from quince_mcp.tools.browser.tools import browser_tool_tree
        state = session.state
        exits = session.exits_open
        allowed = allowed_tools(state, exits_open=exits)

        children = []
        suppress_read = session.state == State.DECIDE and session.consecutive_read_count >= 3
        for tid in sorted(allowed):  # stable order
            if suppress_read and tid == "root--browser--read-text":
                continue
            tool = browser_tool_tree.get(tid)
            if tool is None:
                continue
            if getattr(tool, "hidden", False):
                continue
            children.append({
                "tool_id": tool.tool_id,
                "description": tool.description,
                "feedback": tool.feedback,
                "kind": tool.kind,
                "arguments": tool.arguments,
                "required_arguments": tool.required_arguments,
            })
        return children

    def _rtsi_meta(self, session: RtsiSession) -> dict[str, Any]:
        max_steps = self._settings.max_steps
        policy = (self._settings.judge_policy or "adaptive").lower()
        # Authoritative model-call budget aligned with Basket without over/under-estimating hops:
        # adaptive uses ~1 call per action + reads/verification; always uses up to 3 calls per action.
        verification_reserve = 2
        if policy == "adaptive":
            max_hops = max_steps + 24 + verification_reserve
        elif self._settings.merge_compare_judge:
            max_hops = max_steps * 2 + 16 + verification_reserve
        else:
            max_hops = max_steps * 3 + 10
        return {
            "session_id": session.id,
            "task_id": session.task_id,
            "trace_id": session.trace_id,
            "state": session.state.value,
            "paused": session.paused,
            "step": session.step,
            "browser_actions": session.step,
            "internal_transitions": session.internal_transitions,
            "max_steps": max_steps,
            "max_hops": max_hops,
            "verification_reserved": verification_reserve,
            "judge_policy": policy,
            "observation_id": session.observation_id,
        }

    def _out_of_state(self, session: RtsiSession, tool_id: str) -> dict[str, Any]:
        session.bad_call_counter = getattr(session, "bad_call_counter", 0) + 1
        if session.bad_call_counter >= 3:
            # Force unsuccessful termination.
            session.state = State.ENDED
            session.outcome = "repeated_invalid"
            import asyncio
            asyncio.ensure_future(self._end_session(session, "repeated_invalid"))
            return build_message(
                message="Repeated invalid choices ended the browser task.",
                result={"rtsi_outcome": {"status": "failed", "summary": "Repeated invalid menu choices.", "steps": session.step}},
                children=[terminate_summary, reset_summary],
                was_category_call=True, terminate=False, success=True,
            )
        return build_message(
            message="That option is not available right now. Pick one of the listed options.",
            result={"ok": False, "error": "not_allowed_in_state", "recoverable": True, "state": session.state.value, "tool_id": tool_id},
            children=self._build_children_for_state(session),
            was_category_call=True, terminate=False, success=False,
            extra={"rtsi": self._rtsi_meta(session), "recoverable": True},
        )

    def _bridge_error(self, session: RtsiSession, exc: BridgeError) -> dict[str, Any]:
        recoverable = exc.code not in ("extension_not_connected", "session_expired", "session_ended")
        return build_message(
            message=exc.bridge_message or exc.code,
            result={"ok": False, "error": exc.code, "recoverable": recoverable, "message": exc.bridge_message},
            children=self._build_children_for_state(session),
            was_category_call=True, terminate=False, success=False,
            extra={"rtsi": self._rtsi_meta(session), "recoverable": recoverable},
        )

    def _no_tab_error(self, session: RtsiSession) -> dict[str, Any]:
        session.state = State.DECIDE
        session.exits_open = True
        return build_message(
            message="No tab is currently controlled. Open a tab first.",
            result={"ok": False, "error": "tab_not_controlled", "recoverable": True, "message": "Open a tab first."},
            children=self._build_children_for_state(session),
            was_category_call=True, terminate=False, success=False,
            extra={"rtsi": self._rtsi_meta(session), "recoverable": True},
        )

    def _render_sc(self, sc: dict[str, Any], action_desc: str, ref_desc: dict[str, str] | None = None) -> str:
        raw = self._settings.return_raw_state_change
        return render_state_change(sc, action_desc=action_desc, ref_desc=ref_desc or {}, raw=raw)

    def _build_action_desc(
        self, tool_id: str, arguments: dict[str, Any], ref_name: str
    ) -> str:
        suffix = tool_id.split("--")[-1]
        ref = arguments.get("ref", "")
        if ref and ref_name:
            ref_part = f"[{ref}] {ref_name}"
        elif ref:
            ref_part = f"[{ref}]"
        else:
            ref_part = ""

        if suffix == "click":
            ct = arguments.get("click_type", "single")
            return f"{ct} click {ref_part}".strip()
        if suffix == "type-text":
            submit_flag = arguments.get("submit", arguments.get("press_enter", False))
            base = f"type into {ref_part}".strip()
            return f"{base} (submit)" if submit_flag else base
        if suffix == "press-key":
            return f"press {arguments.get('key','')} {ref_part}".strip()
        if suffix == "scroll":
            c_ref = arguments.get("container_ref") or ref
            c_part = f"[{c_ref}]" if c_ref else ""
            return f"scroll {arguments.get('direction','')} {c_part}".strip()
        if suffix == "select-option":
            return f"select \"{arguments.get('option','')}\" in {ref_part}".strip()
        if suffix == "set-checked":
            return f"set {ref_part} {'on' if arguments.get('checked') else 'off'}".strip()
        if suffix == "hover":
            return f"hover {ref_part}".strip()
        if suffix == "fill-form":
            return f"fill form ({len(arguments.get('refs',[]))} fields)"
        if suffix == "navigate":
            return f"navigate {arguments.get('action','')} {arguments.get('url','')[:60]}".strip()
        if suffix == "wait":
            return f"wait {arguments.get('seconds','')}s"
        return suffix

    def _translate_args(self, tool_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Map MCP tool arguments to bridge protocol params."""
        suffix = tool_id.split("--")[-1]
        out = {}
        if suffix == "open-tab":
            out["url"] = arguments.get("url", "")
            if "active" in arguments:
                out["active"] = arguments["active"]
        elif suffix == "switch-tab":
            out["tab_id"] = arguments.get("tab_id")
        elif suffix == "close-tab":
            out["tab_id"] = arguments.get("tab_id")
        elif suffix == "navigate":
            out["action"] = arguments.get("action", "reload")
            if arguments.get("url"):
                out["url"] = arguments["url"]
        elif suffix == "refresh-page":
            out["scope"] = arguments.get("scope", "viewport")
            out["max_chars"] = self._settings.snapshot_max_chars
        elif suffix == "find-in-page":
            out["query"] = arguments.get("query", "")
            if arguments.get("max_results"):
                out["max_results"] = arguments["max_results"]
        elif suffix == "read-text":
            if arguments.get("ref"):
                out["ref"] = arguments["ref"]
            out["max_chars"] = arguments.get("max_chars", 4000)
        elif suffix == "click":
            out["ref"] = arguments.get("ref", "")
            if arguments.get("click_type"):
                out["click_type"] = arguments["click_type"]
            if arguments.get("confirm_token"):
                out["confirm_token"] = arguments["confirm_token"]
        elif suffix == "type-text":
            clear_val = arguments.get("clear", arguments.get("clear_first", True))
            submit_val = arguments.get("submit", arguments.get("press_enter", False))
            out["ref"] = arguments.get("ref", "")
            out["text"] = arguments.get("text", "")
            out["clear"] = clear_val
            out["submit"] = submit_val
            out["clear_first"] = clear_val
            out["press_enter"] = submit_val
            if arguments.get("confirm_token"):
                out["confirm_token"] = arguments["confirm_token"]
        elif suffix == "press-key":
            out["key"] = arguments.get("key", "")
            if arguments.get("ref"):
                out["ref"] = arguments["ref"]
            if arguments.get("confirm_token"):
                out["confirm_token"] = arguments["confirm_token"]
        elif suffix == "scroll":
            out["direction"] = arguments.get("direction", "down")
            if arguments.get("ref"):
                out["ref"] = arguments["ref"]
            if arguments.get("container_ref"):
                out["container_ref"] = arguments["container_ref"]
            if "pages" in arguments and arguments["pages"] is not None:
                out["pages"] = arguments["pages"]
            for delta_key in ("delta", "delta_y", "pixels"):
                if delta_key in arguments and arguments[delta_key] is not None:
                    out[delta_key] = arguments[delta_key]
        elif suffix == "select-option":
            out["ref"] = arguments.get("ref", "")
            out["option"] = arguments.get("option", "")
        elif suffix == "set-checked":
            out["ref"] = arguments.get("ref", "")
            out["checked"] = arguments.get("checked", False)
            if arguments.get("confirm_token"):
                out["confirm_token"] = arguments["confirm_token"]
        elif suffix == "hover":
            out["ref"] = arguments.get("ref", "")
        elif suffix == "fill-form":
            out["refs"] = arguments.get("refs", [])
            out["values"] = arguments.get("values", [])
        elif suffix == "wait":
            out["seconds"] = arguments.get("seconds", 3)
        return out

    def _compute_fingerprint(
        self,
        session: RtsiSession,
        sc: dict[str, Any] | None = None,
        snap: dict[str, Any] | None = None,
    ) -> str:
        """Compute a deterministic state fingerprint for stall/repeat detection."""
        if snap is not None:
            meta = snap.get("observation_meta") or snap.get("page") or {}
            if meta.get("state_fingerprint"):
                return str(meta["state_fingerprint"])
            url = meta.get("url") or ""
            text = snap.get("text") or ""
            if not url and not text and session.current_state_fingerprint:
                return session.current_state_fingerprint
            gen = snap.get("generation", session.observation_generation or 0)
            text_hash = hashlib.md5(text.encode()).hexdigest()[:8]
            return f"{url}|{gen}|{text_hash}"

        if sc is not None:
            if sc.get("state_fingerprint"):
                return str(sc["state_fingerprint"])
            after = sc.get("after") or {}
            if after.get("state_fingerprint"):
                return str(after["state_fingerprint"])
            url = after.get("url") or ""
            scroll_pos = after.get("scroll", (sc.get("scroll") or {}).get("after", ""))
            gen = after.get("generation", session.observation_generation or 0)
            dom = sc.get("dom") or {}
            focus_after = (sc.get("focus") or {}).get("after", "")
            sig_bits = (
                f"{url}|{scroll_pos}|{gen}|{focus_after}|"
                f"{len(dom.get('added', []))}:{len(dom.get('removed', []))}:{len(dom.get('changed', []))}"
            )
            return hashlib.md5(sig_bits.encode()).hexdigest()[:12]

        return session.current_state_fingerprint

    def _action_signature(
        self,
        tool_id: str,
        arguments: dict[str, Any],
        url_path: str,
        generation: int,
    ) -> str:
        norm = json.dumps(
            {k: v for k, v in sorted(arguments.items()) if k not in ("confirm_token", "expected_generation")},
            sort_keys=True,
        )
        raw = f"{tool_id}|{norm}|{url_path}|{generation}"
        return hashlib.md5(raw.encode()).hexdigest()

    def _is_clean_act(self, sc: dict[str, Any]) -> bool:
        """True if the state change is clean (adaptive policy skip condition)."""
        if not sc.get("ok", True):
            return False
        causal = classify_causal_outcome(sc)
        if causal == "NO_EFFECT":
            return False
        effect = sc.get("effect", "none")
        if effect not in ("dom_changed", "value_set", "navigated", "none"):
            return False
        if effect == "navigated":
            # Only clean for same-origin navigation.
            before_url = sc.get("before", {}).get("url", "")
            after_url = sc.get("after", {}).get("url", "")
            if _origin(before_url) != _origin(after_url):
                return False
        if sc.get("validation_errors"):
            return False
        if sc.get("dialog", {}).get("script_dialog"):
            return False
        if sc.get("no_visible_change"):
            return False
        if sc.get("wait", {}).get("timed_out"):
            return False
        if sc.get("new_tabs"):
            return False
        if sc.get("loop_warning"):
            return False
        return True

    async def _end_session(self, session: RtsiSession, outcome: str) -> None:
        """End the session and call session.end on the extension (best effort)."""
        session.state = State.ENDED
        session.outcome = outcome
        session.record_trace_event("session_ended", outcome=outcome)
        self._sessions.end(outcome)
        try:
            await self._bridge.call(
                "session.end",
                {"session_id": session.id, "outcome": outcome},
                timeout=2.0,
            )
        except Exception:
            pass
        logger.info("RTSI session %s [trace=%s] ended: %s", session.id, session.trace_id, outcome)

    def _step_limit_response(self, session: RtsiSession | None = None) -> dict[str, Any]:
        steps = session.step if session is not None else self._settings.max_steps
        return build_message(
            message="I hit my step limit before finishing.",
            result={
                "rtsi_outcome": {
                    "status": "failed",
                    "completion_status": "partially_completed" if (session and session.successful_mutations > 0) else "failed",
                    "summary": "I hit my step limit before finishing.",
                    "steps": steps,
                    "evidence_urls": list(session.url_checkpoints) if session else [],
                }
            },
            children=[terminate_summary, reset_summary],
            was_category_call=True, terminate=False, success=True,
        )

    def _failure_limit_response(self, session: RtsiSession | None = None) -> dict[str, Any]:
        steps = session.step if session is not None else 0
        return build_message(
            message="Too many consecutive errors; browser task stopped.",
            result={
                "rtsi_outcome": {
                    "status": "failed",
                    "completion_status": "partially_completed" if (session and session.successful_mutations > 0) else "failed",
                    "summary": "Too many consecutive errors.",
                    "steps": steps,
                    "evidence_urls": list(session.url_checkpoints) if session else [],
                }
            },
            children=[terminate_summary, reset_summary],
            was_category_call=True, terminate=False, success=True,
        )

    def _repeat_limit_response(self, session: RtsiSession | None = None) -> dict[str, Any]:
        steps = session.step if session is not None else 0
        return build_message(
            message="Repeated the same action too many times; browser task stopped.",
            result={
                "rtsi_outcome": {
                    "status": "failed",
                    "completion_status": "partially_completed" if (session and session.successful_mutations > 0) else "failed",
                    "summary": "Repeated the same action 5 times with no effect.",
                    "steps": steps,
                    "evidence_urls": list(session.url_checkpoints) if session else [],
                }
            },
            children=[terminate_summary, reset_summary],
            was_category_call=True, terminate=False, success=True,
        )


def _origin(url: str) -> str:
    try:
        p = urllib.parse.urlparse(url)
        return f"{p.scheme}://{p.netloc}"
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_machine: RtsiMachine | None = None
_machine_lock = __import__("threading").Lock()


def get_rtsi_machine() -> RtsiMachine:
    global _machine
    with _machine_lock:
        if _machine is None:
            from quince_mcp.bridge.server import start_bridge

            b = start_bridge()

            from quince_mcp.bridge.config import BridgeSettings

            try:
                settings = BridgeSettings.from_env()
            except Exception:
                settings = BridgeSettings()

            _machine = RtsiMachine(bridge=b, settings=settings)
    return _machine
