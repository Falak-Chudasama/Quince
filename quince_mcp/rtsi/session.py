"""
RTSI Session dataclass and SessionManager.

Session state lives in memory only — never persisted to disk.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from quince_mcp.rtsi.render import sanitize_untrusted_inline
from quince_mcp.rtsi.states import State
from quince_mcp.rtsi.verification import TaskAcceptanceCriteria, compile_task_criteria

_REDACT_TRACE_RE = re.compile(
    r"(?i)((?:password|passcode|otp|pin|cvv|secret|token|api[_-]?key|bearer)\s*[:= ]\s*)([^\s,;\"'&]+)"
)


@dataclass
class ActionRecord:
    tool_id: str
    args: dict[str, Any]
    ref_desc: str      # program-built string e.g. 'click [e14] button "Send"'
    signature: str     # (tool_id, normalized_args, url_path, generation) hash


@dataclass
class HistoryItem:
    step: int
    action: str           # program-built e.g. 'click [e14] button "Send"'
    summary_line: str     # from state_change.summary_line
    comparison: str | None  # LLM-produced text (or None for READ/tab ops)
    effect: str           # from state_change.effect


@dataclass
class PendingUser:
    kind: str             # "confirmation" | "question"
    tool_id: str          # the action to re-execute on yes (confirmation only)
    arguments: dict[str, Any]
    token: str            # one-shot confirmation token (confirmation only)
    question: str         # the spoken question
    attempts: int
    expires_at: float


@dataclass
class RtsiSession:
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    task_id: str = field(default_factory=lambda: str(uuid.uuid4())[:12])
    trace_id: str = field(default_factory=lambda: str(uuid.uuid4())[:12])
    state: State = State.ENTRY
    paused: bool = False
    exits_open: bool = False
    tab_id: int | None = None
    goal: str = ""
    criteria: TaskAcceptanceCriteria = field(default_factory=TaskAcceptanceCriteria)
    observation_id: int = 0
    observation_generation: int | None = None
    ref_desc: dict[str, str] = field(default_factory=dict)   # ref -> 'role "name"'
    step: int = 0
    internal_transitions: int = 0
    successful_mutations: int = 0
    read_actions: int = 0
    tab_navigated: bool = False
    search_submitted: bool = False
    declined_count: int = 0
    verification_rejections: int = 0
    observed_evidence: list[dict[str, str]] = field(default_factory=list)
    irreversible_locks: set[str] = field(default_factory=set)
    failure_streak: int = 0
    bad_call_counter: int = 0
    history: list[HistoryItem] = field(default_factory=list)
    last_state_change: dict[str, Any] | None = None
    last_action: ActionRecord | None = None
    last_causal_outcome: str | None = None
    last_target_role: str | None = None
    unsubmitted_search: bool = False
    premature_exit_rejected: bool = False
    current_state_fingerprint: str = ""
    action_history: list[tuple[str, str, str, str]] = field(default_factory=list)
    blocked_dead_actions: set[tuple[str, str, str]] = field(default_factory=set)
    recovery_directive: str = ""
    consecutive_read_count: int = 0
    stall_level: int = 0
    url_checkpoints: list[str] = field(default_factory=list)
    pending_screenshot: dict[str, Any] | None = None
    pending: PendingUser | None = None
    repeat_counter: dict[str, int] = field(default_factory=dict)  # sig -> count
    started_at: float = field(default_factory=time.time)
    last_activity: float = field(default_factory=time.time)
    outcome: str | None = None
    trace_events: list[dict[str, Any]] = field(default_factory=list)

    def record_trace_event(self, kind: str, **details: Any) -> None:
        clean_details: dict[str, Any] = {}
        for k, v in details.items():
            if isinstance(v, str):
                clean_details[k] = _REDACT_TRACE_RE.sub(r"\1[REDACTED]", sanitize_untrusted_inline(v, 180))
            else:
                clean_details[k] = v
        self.trace_events.append({
            "ts": round(time.time(), 3),
            "step": self.step,
            "state": self.state.value,
            "kind": kind,
            **clean_details,
        })
        if len(self.trace_events) > 80:
            self.trace_events = self.trace_events[-80:]

    def set_goal(self, goal: str) -> None:
        self.goal = str(goal or "").strip()
        self.criteria = compile_task_criteria(self.goal)

    def record_observation(self, url: str = "", title: str = "", text: str = "") -> None:
        clean_url = sanitize_untrusted_inline(url, 180)
        clean_title = sanitize_untrusted_inline(title, 100)
        # Strip repetitive structural header lines so visited-page memory preserves actual prices/facts
        body_lines = [
            ln.strip()
            for ln in str(text or "").splitlines()
            if ln.strip() and not ln.strip().startswith(("[PAGE]", "[VIEWPORT]", "[FOCUS]", "[MODAL]", "<<<UNTRUSTED", "<<<END_UNTRUSTED", "[RECOVERY]", "[HINT]"))
        ]
        compact_body = " ".join(body_lines) if body_lines else str(text or "")
        clean_text = sanitize_untrusted_inline(compact_body, 280)
        if not (clean_url or clean_text):
            return
        entry = {"url": clean_url, "title": clean_title, "excerpt": clean_text}
        if self.observed_evidence and self.observed_evidence[-1] == entry:
            return
        # Update existing entry for same URL with richer text rather than diluting history
        if clean_url:
            for existing in self.observed_evidence:
                if existing.get("url") == clean_url:
                    if len(clean_text) >= len(existing.get("excerpt", "")):
                        existing["title"] = clean_title or existing.get("title", "")
                        existing["excerpt"] = clean_text
                    return
        self.observed_evidence.append(entry)
        if len(self.observed_evidence) > 12:
            self.observed_evidence = self.observed_evidence[-12:]

    def visited_page_notes(self, current_url: str = "", max_items: int = 4) -> list[str]:
        """Return compact sanitized notes of previously visited URLs for multi-page tasks."""
        notes: list[str] = []
        clean_cur = sanitize_untrusted_inline(current_url, 180)
        for item in self.observed_evidence:
            u = item.get("url", "")
            ex = item.get("excerpt", "")
            if not u or u == clean_cur or not ex:
                continue
            notes.append(f"{u} -> {ex[:160]}")
        return notes[-max_items:]

    def touch(self) -> None:
        self.last_activity = time.time()

    def record_url_checkpoint(self, url: str) -> None:
        clean = (url or "").strip()
        if not clean or clean.startswith(("about:", "chrome:")):
            return
        if not self.url_checkpoints or self.url_checkpoints[-1] != clean:
            self.url_checkpoints.append(clean)
            if len(self.url_checkpoints) > 8:
                self.url_checkpoints = self.url_checkpoints[-8:]

    def is_oscillating(self) -> bool:
        """Detect A -> B -> A -> B cycling without forward navigation/DOM progress."""
        if len(self.action_history) < 4:
            return False
        a, b, c, d = self.action_history[-4:]
        is_cycle = (a[0], a[1]) == (c[0], c[1]) and (b[0], b[1]) == (d[0], d[1]) and (a[0], a[1]) != (b[0], b[1])
        if not is_cycle:
            return False
        return all(x[2] in ("NO_EFFECT", "SCROLLED") for x in (a, b, c, d))

    def record_rolling_action(
        self,
        tool_name: str,
        target_ref: str,
        causal_outcome: str,
        state_fingerprint: str,
        max_len: int = 20,
    ) -> None:
        """Record (tool_name, target_ref, causal_outcome, state_fingerprint) in rolling history."""
        self.action_history.append((tool_name, target_ref, causal_outcome, state_fingerprint))
        if len(self.action_history) > max_len:
            self.action_history = self.action_history[-max_len:]

    def consecutive_no_effect_count(self) -> int:
        """Count trailing consecutive NO_EFFECT actions in rolling history."""
        count = 0
        for entry in reversed(self.action_history):
            if entry[2] == "NO_EFFECT":
                count += 1
            else:
                break
        return count

    def consecutive_scroll_count(self) -> int:
        """Count trailing consecutive scroll actions without interacting with any page control."""
        count = 0
        for entry in reversed(self.action_history):
            if entry[0] == "root--browser--scroll":
                count += 1
            else:
                break
        return count

    def is_expired(self, max_duration_s: int, idle_timeout_s: int) -> tuple[bool, str]:
        now = time.time()
        if now - self.started_at > max_duration_s:
            return True, "duration_limit"
        if now - self.last_activity > idle_timeout_s:
            return True, "expired"
        return False, ""

    def add_history(
        self,
        action: str,
        summary_line: str,
        comparison: str | None,
        effect: str,
    ) -> None:
        self.history.append(HistoryItem(
            step=self.step,
            action=action,
            summary_line=summary_line,
            comparison=comparison,
            effect=effect,
        ))


class SessionManager:
    """
    Holds at most one active RTSI session at a time with lightweight safe checkpoint
    persistence (never stores tokens or sensitive field values) so restarts surface
    explicit interrupted-task state without auto-replaying stale sensitive operations.
    """

    def __init__(self, checkpoint_path: Path | None = None) -> None:
        self._session: RtsiSession | None = None
        if checkpoint_path is not None:
            self._checkpoint_path: Path | None = checkpoint_path
        else:
            env_path = os.environ.get("QUINCE_RTSI_CHECKPOINT_FILE", "").strip()
            self._checkpoint_path = Path(env_path) if env_path else (Path(tempfile.gettempdir()) / "quince_rtsi_checkpoint.json")

    @property
    def active(self) -> RtsiSession | None:
        return self._session

    def save_checkpoint(self, session: RtsiSession | None = None) -> None:
        target = session or self._session
        if target is None or self._checkpoint_path is None:
            return
        payload = {
            "session_id": target.id,
            "task_id": target.task_id,
            "trace_id": target.trace_id,
            "goal": sanitize_untrusted_inline(target.goal, 200),
            "state": target.state.value,
            "paused": target.paused,
            "outcome": target.outcome,
            "step": target.step,
            "tab_id": target.tab_id,
            "url_checkpoints": list(target.url_checkpoints[-5:]),
            "updated_at": time.time(),
        }
        try:
            self._checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
            self._checkpoint_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def pop_interrupted_checkpoint(self) -> dict[str, Any] | None:
        if self._checkpoint_path is None or not self._checkpoint_path.exists():
            return None
        try:
            data = json.loads(self._checkpoint_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        if data.get("state") != State.ENDED.value and not data.get("outcome"):
            # Previous process restarted or terminated before session ended cleanly
            data["status"] = "interrupted"
            try:
                self._checkpoint_path.unlink(missing_ok=True)
            except OSError:
                pass
            return data
        return None

    def begin(self) -> RtsiSession:
        """Start a new session, ending any existing one."""
        if self._session is not None:
            self._session.outcome = "superseded"
            self.save_checkpoint(self._session)
        session = RtsiSession()
        self._session = session
        self.save_checkpoint(session)
        return session

    def end(self, outcome: str = "ended") -> RtsiSession | None:
        session = self._session
        if session is not None:
            session.outcome = outcome
            self.save_checkpoint(session)
            self._session = None
        return session

    def get_or_none(self) -> RtsiSession | None:
        return self._session
