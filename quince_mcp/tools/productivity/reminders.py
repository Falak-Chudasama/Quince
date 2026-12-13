"""SQLite-persistent timezone-aware reminders with recurrence & overdue recovery."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Callable
import uuid

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore
    ZoneInfoNotFoundError = Exception  # type: ignore


VALID_RECURRENCES = {"once", "daily", "weekly", "weekdays", "monthly"}
ACTIVE_STATUSES = {"scheduled", "snoozed"}
TERMINAL_STATUSES = {"completed", "cancelled"}


def _default_db_path() -> Path:
    env_path = os.environ.get("QUINCE_REMINDERS_DB", "").strip()
    if env_path:
        return Path(env_path)
    return Path(__file__).resolve().parents[3] / "data" / "reminders.db"


def _resolve_tz(tz_name: str | None) -> tuple[Any, str]:
    """Resolve a ZoneInfo or local tzinfo reliably on Windows."""
    raw = (tz_name or "local").strip()
    if not raw or raw.lower() == "local":
        local_tz = datetime.now().astimezone().tzinfo or timezone.utc
        label = getattr(local_tz, "key", None) or str(local_tz)
        return local_tz, label
    if raw.upper() == "UTC":
        return timezone.utc, "UTC"
    if ZoneInfo is not None:
        try:
            zi = ZoneInfo(raw)
            return zi, raw
        except ZoneInfoNotFoundError:
            pass
    # Common fallback alias if tzdata isn't installed for Asia/Kolkata
    if raw.lower() in {"asia/kolkata", "ist"}:
        ist = timezone(timedelta(hours=5, minutes=30), name="IST")
        return ist, "Asia/Kolkata"
    raise ValueError(f"Unknown timezone '{raw}'")


def _parse_due_at(due_at: str, tz_name: str | None) -> tuple[datetime, str]:
    """Parse an ISO-8601 datetime string into an aware UTC datetime + resolved tz label."""
    tz_obj, tz_label = _resolve_tz(tz_name)
    text = due_at.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz_obj)
    elif tz_name and tz_name.strip().lower() != "local":
        dt = dt.astimezone(tz_obj)
    return dt.astimezone(timezone.utc), tz_label


def _next_occurrence(due_utc: datetime, recurrence: str, tz_name: str) -> datetime:
    """Compute the next recurrence timestamp respecting local wall-clock time."""
    tz_obj, _ = _resolve_tz(tz_name)
    local_dt = due_utc.astimezone(tz_obj)
    if recurrence == "daily":
        nxt = local_dt + timedelta(days=1)
    elif recurrence == "weekly":
        nxt = local_dt + timedelta(weeks=1)
    elif recurrence == "weekdays":
        nxt = local_dt + timedelta(days=1)
        while nxt.weekday() >= 5:  # Sat=5, Sun=6
            nxt += timedelta(days=1)
    elif recurrence == "monthly":
        year = local_dt.year
        month = local_dt.month + 1
        if month > 12:
            month = 1
            year += 1
        last_day = calendar.monthrange(year, month)[1]
        day = min(local_dt.day, last_day)
        nxt = local_dt.replace(year=year, month=month, day=day)
    else:
        return due_utc
    return nxt.astimezone(timezone.utc)


def _format_local(ts: float, tz_name: str) -> str:
    tz_obj, _ = _resolve_tz(tz_name)
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(tz_obj).isoformat()


def _default_windows_notifier(title: str, message: str) -> dict[str, Any]:
    from quince_mcp.tools.system.handlers import _send_notification

    return _send_notification(title=title, message=message)


@dataclass
class ReminderRecord:
    reminder_id: str
    title: str
    notes: str
    due_utc_ts: float
    timezone: str
    recurrence: str
    status: str
    created_at: float
    updated_at: float
    snoozed_until_ts: float | None = None
    last_notified_due_ts: float | None = None
    completed_at: float | None = None

    def to_dict(self, now_ts: float | None = None) -> dict[str, Any]:
        now = time.time() if now_ts is None else now_ts
        overdue = self.status in ACTIVE_STATUSES and self.due_utc_ts <= now
        return {
            "reminder_id": self.reminder_id,
            "title": self.title,
            "notes": self.notes,
            "due_utc_ts": self.due_utc_ts,
            "due_at_utc": datetime.fromtimestamp(self.due_utc_ts, tz=timezone.utc).isoformat(),
            "due_at_local": _format_local(self.due_utc_ts, self.timezone),
            "timezone": self.timezone,
            "recurrence": self.recurrence,
            "status": self.status,
            "overdue": overdue,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_notified_due_ts": self.last_notified_due_ts,
            "completed_at": self.completed_at,
        }


class ReminderStore:
    """SQLite-backed reminder store with atomic occurrence deduplication."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        notify_fn: Callable[[str, str], Any] | None = None,
    ) -> None:
        self.db_path = Path(db_path) if db_path is not None else _default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._notify_fn = notify_fn or _default_windows_notifier
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS reminders (
                    reminder_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    notes TEXT NOT NULL DEFAULT '',
                    due_utc_ts REAL NOT NULL,
                    timezone TEXT NOT NULL,
                    recurrence TEXT NOT NULL DEFAULT 'once',
                    status TEXT NOT NULL DEFAULT 'scheduled',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    snoozed_until_ts REAL,
                    last_notified_due_ts REAL,
                    completed_at REAL
                );

                CREATE TABLE IF NOT EXISTS fired_occurrences (
                    reminder_id TEXT NOT NULL,
                    due_utc_ts REAL NOT NULL,
                    fired_at REAL NOT NULL,
                    PRIMARY KEY (reminder_id, due_utc_ts),
                    FOREIGN KEY (reminder_id) REFERENCES reminders(reminder_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_reminders_status_due
                    ON reminders(status, due_utc_ts);
                """
            )

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> ReminderRecord:
        return ReminderRecord(
            reminder_id=row["reminder_id"],
            title=row["title"],
            notes=row["notes"],
            due_utc_ts=float(row["due_utc_ts"]),
            timezone=row["timezone"],
            recurrence=row["recurrence"],
            status=row["status"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            snoozed_until_ts=row["snoozed_until_ts"],
            last_notified_due_ts=row["last_notified_due_ts"],
            completed_at=row["completed_at"],
        )

    def create_reminder(
        self,
        title: str,
        due_at: str,
        notes: str = "",
        timezone_name: str = "local",
        recurrence: str = "once",
    ) -> dict[str, Any]:
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Reminder title cannot be empty")
        rec = (recurrence or "once").strip().lower()
        if rec not in VALID_RECURRENCES:
            raise ValueError(f"Invalid recurrence '{recurrence}'. Must be one of {sorted(VALID_RECURRENCES)}")

        due_utc, tz_label = _parse_due_at(due_at, timezone_name)
        now = time.time()
        reminder_id = f"rem-{uuid.uuid4().hex[:12]}"

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO reminders (
                    reminder_id, title, notes, due_utc_ts, timezone,
                    recurrence, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'scheduled', ?, ?)
                """,
                (
                    reminder_id,
                    clean_title,
                    (notes or "").strip(),
                    due_utc.timestamp(),
                    tz_label,
                    rec,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM reminders WHERE reminder_id = ?", (reminder_id,)
            ).fetchone()
        assert row is not None
        return self._row_to_record(row).to_dict(now_ts=now)

    def list_reminders(
        self,
        include_completed: bool = False,
        status: str | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        now = time.time() if now_ts is None else now_ts
        with self._lock, self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM reminders WHERE status = ? ORDER BY due_utc_ts ASC",
                    (status.strip().lower(),),
                ).fetchall()
            elif include_completed:
                rows = conn.execute(
                    "SELECT * FROM reminders ORDER BY due_utc_ts ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM reminders WHERE status NOT IN ('completed', 'cancelled') ORDER BY due_utc_ts ASC"
                ).fetchall()

        items = [self._row_to_record(r).to_dict(now_ts=now) for r in rows]
        return {"reminders": items, "count": len(items)}

    def get_reminder(self, reminder_id: str) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM reminders WHERE reminder_id = ?", (reminder_id,)
            ).fetchone()
        if row is None:
            raise KeyError(f"Reminder '{reminder_id}' not found")
        return self._row_to_record(row).to_dict()

    def update_reminder(
        self,
        reminder_id: str,
        title: str | None = None,
        due_at: str | None = None,
        notes: str | None = None,
        timezone_name: str | None = None,
        recurrence: str | None = None,
    ) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM reminders WHERE reminder_id = ?", (reminder_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Reminder '{reminder_id}' not found")
            rec = self._row_to_record(row)
            if rec.status == "cancelled":
                raise ValueError(f"Cannot update cancelled reminder '{reminder_id}'")

            new_title = rec.title if title is None else (title.strip() or rec.title)
            new_notes = rec.notes if notes is None else notes.strip()
            new_rec = rec.recurrence if recurrence is None else recurrence.strip().lower()
            if new_rec not in VALID_RECURRENCES:
                raise ValueError(f"Invalid recurrence '{new_rec}'")

            if due_at is not None:
                due_utc, tz_label = _parse_due_at(due_at, timezone_name or rec.timezone)
                new_due_ts = due_utc.timestamp()
                new_status = "scheduled"
            else:
                if timezone_name is not None:
                    _, tz_label = _resolve_tz(timezone_name)
                else:
                    tz_label = rec.timezone
                new_due_ts = rec.due_utc_ts
                new_status = rec.status

            now = time.time()
            conn.execute(
                """
                UPDATE reminders
                SET title = ?, notes = ?, due_utc_ts = ?, timezone = ?,
                    recurrence = ?, status = ?, updated_at = ?
                WHERE reminder_id = ?
                """,
                (
                    new_title,
                    new_notes,
                    new_due_ts,
                    tz_label,
                    new_rec,
                    new_status,
                    now,
                    reminder_id,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM reminders WHERE reminder_id = ?", (reminder_id,)
            ).fetchone()
        assert updated is not None
        return self._row_to_record(updated).to_dict(now_ts=now)

    def snooze_reminder(
        self,
        reminder_id: str,
        minutes: int = 15,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        mins = max(1, min(int(minutes), 10080))
        now = time.time() if now_ts is None else now_ts
        new_due = now + mins * 60.0
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM reminders WHERE reminder_id = ?", (reminder_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Reminder '{reminder_id}' not found")
            if row["status"] in TERMINAL_STATUSES:
                raise ValueError(f"Cannot snooze {row['status']} reminder '{reminder_id}'")
            conn.execute(
                """
                UPDATE reminders
                SET due_utc_ts = ?, snoozed_until_ts = ?, status = 'snoozed', updated_at = ?
                WHERE reminder_id = ?
                """,
                (new_due, new_due, now, reminder_id),
            )
            updated = conn.execute(
                "SELECT * FROM reminders WHERE reminder_id = ?", (reminder_id,)
            ).fetchone()
        assert updated is not None
        return self._row_to_record(updated).to_dict(now_ts=now)

    def complete_reminder(self, reminder_id: str, now_ts: float | None = None) -> dict[str, Any]:
        now = time.time() if now_ts is None else now_ts
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM reminders WHERE reminder_id = ?", (reminder_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Reminder '{reminder_id}' not found")
            rec = self._row_to_record(row)
            if rec.recurrence != "once":
                cur_dt = datetime.fromtimestamp(rec.due_utc_ts, tz=timezone.utc)
                nxt_dt = _next_occurrence(cur_dt, rec.recurrence, rec.timezone)
                while nxt_dt.timestamp() <= now:
                    nxt_dt = _next_occurrence(nxt_dt, rec.recurrence, rec.timezone)
                conn.execute(
                    """
                    UPDATE reminders
                    SET due_utc_ts = ?, status = 'scheduled', completed_at = ?, updated_at = ?
                    WHERE reminder_id = ?
                    """,
                    (nxt_dt.timestamp(), now, now, reminder_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE reminders
                    SET status = 'completed', completed_at = ?, updated_at = ?
                    WHERE reminder_id = ?
                    """,
                    (now, now, reminder_id),
                )
            updated = conn.execute(
                "SELECT * FROM reminders WHERE reminder_id = ?", (reminder_id,)
            ).fetchone()
        assert updated is not None
        return self._row_to_record(updated).to_dict(now_ts=now)

    def cancel_reminder(self, reminder_id: str, now_ts: float | None = None) -> dict[str, Any]:
        now = time.time() if now_ts is None else now_ts
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM reminders WHERE reminder_id = ?", (reminder_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Reminder '{reminder_id}' not found")
            conn.execute(
                """
                UPDATE reminders
                SET status = 'cancelled', updated_at = ?
                WHERE reminder_id = ?
                """,
                (now, reminder_id),
            )
            updated = conn.execute(
                "SELECT * FROM reminders WHERE reminder_id = ?", (reminder_id,)
            ).fetchone()
        assert updated is not None
        return self._row_to_record(updated).to_dict(now_ts=now)

    def process_due_reminders(
        self,
        now_ts: float | None = None,
        overdue_grace_seconds: float = 30.0,
    ) -> list[dict[str, Any]]:
        """Fire due and overdue notifications once, recovering safely after restart."""
        now = time.time() if now_ts is None else now_ts
        fired: list[dict[str, Any]] = []

        with self._lock, self._connect() as conn:
            due_rows = conn.execute(
                """
                SELECT * FROM reminders
                WHERE status IN ('scheduled', 'snoozed') AND due_utc_ts <= ?
                ORDER BY due_utc_ts ASC
                """,
                (now,),
            ).fetchall()

            for row in due_rows:
                rec = self._row_to_record(row)
                # Atomic deduplication guard for (reminder_id, due_utc_ts)
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO fired_occurrences (reminder_id, due_utc_ts, fired_at)
                    VALUES (?, ?, ?)
                    """,
                    (rec.reminder_id, rec.due_utc_ts, now),
                )
                if cur.rowcount == 0:
                    continue

                is_overdue = (now - rec.due_utc_ts) > overdue_grace_seconds
                prefix = "Overdue reminder" if is_overdue else "Reminder"
                body = rec.title if not rec.notes else f"{rec.title} — {rec.notes}"

                try:
                    self._notify_fn(prefix, body)
                except Exception:
                    pass

                if rec.recurrence != "once":
                    nxt = _next_occurrence(
                        datetime.fromtimestamp(rec.due_utc_ts, tz=timezone.utc),
                        rec.recurrence,
                        rec.timezone,
                    )
                    while nxt.timestamp() <= now:
                        nxt = _next_occurrence(nxt, rec.recurrence, rec.timezone)
                    conn.execute(
                        """
                        UPDATE reminders
                        SET due_utc_ts = ?, status = 'scheduled',
                            snoozed_until_ts = NULL, last_notified_due_ts = ?, updated_at = ?
                        WHERE reminder_id = ?
                        """,
                        (nxt.timestamp(), rec.due_utc_ts, now, rec.reminder_id),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE reminders
                        SET status = 'notified', last_notified_due_ts = ?, updated_at = ?
                        WHERE reminder_id = ?
                        """,
                        (rec.due_utc_ts, now, rec.reminder_id),
                    )

                fired.append(
                    {
                        "reminder_id": rec.reminder_id,
                        "title": rec.title,
                        "overdue": is_overdue,
                        "due_utc_ts": rec.due_utc_ts,
                        "recurrence": rec.recurrence,
                    }
                )

        return fired

    def start_scheduler(self, poll_seconds: float = 15.0) -> None:
        """Start daemon loop that recovers overdue reminders and checks due alerts."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self.process_due_reminders()

        def _loop() -> None:
            while not self._stop_event.wait(poll_seconds):
                try:
                    self.process_due_reminders()
                except Exception:
                    pass

        self._thread = threading.Thread(
            target=_loop, name="quince-reminder-scheduler", daemon=True
        )
        self._thread.start()

    def stop_scheduler(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)


_DEFAULT_STORE: ReminderStore | None = None
_STORE_LOCK = threading.Lock()


def get_reminder_store() -> ReminderStore:
    global _DEFAULT_STORE
    with _STORE_LOCK:
        if _DEFAULT_STORE is None:
            _DEFAULT_STORE = ReminderStore()
        return _DEFAULT_STORE
