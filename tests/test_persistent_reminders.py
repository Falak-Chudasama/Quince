from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quince_mcp.tools.productivity.reminders import ReminderStore


def test_reminder_persists_across_restarts_and_recovers_overdue_once(tmp_path: Path) -> None:
    db_path = tmp_path / "reminders.db"
    notifications: list[tuple[str, str]] = []

    store1 = ReminderStore(
        db_path=db_path,
        notify_fn=lambda title, body: notifications.append((title, body)),
    )
    created = store1.create_reminder(
        title="Pay Electricity Bill",
        due_at="2025-01-10T10:00:00+05:30",
        notes="Amount due Rs 1420",
        timezone_name="Asia/Kolkata",
        recurrence="once",
    )
    rid = created["reminder_id"]
    assert rid.startswith("rem-")
    assert created["status"] == "scheduled"

    # Simulate fresh process / server restart with a brand new ReminderStore reading same SQLite DB
    store2 = ReminderStore(
        db_path=db_path,
        notify_fn=lambda title, body: notifications.append((title, body)),
    )
    listed = store2.list_reminders()
    assert listed["count"] == 1
    assert listed["reminders"][0]["reminder_id"] == rid
    assert listed["reminders"][0]["overdue"] is True

    # Recover overdue reminders -> sends notification once
    now_ts = datetime(2025, 1, 10, 12, 0, tzinfo=timezone.utc).timestamp()
    fired_first = store2.process_due_reminders(now_ts=now_ts)
    assert len(fired_first) == 1
    assert fired_first[0]["overdue"] is True
    assert len(notifications) == 1
    assert "Pay Electricity Bill" in notifications[0][1]

    # Duplicate-notification prevention across another tick / restart
    store3 = ReminderStore(
        db_path=db_path,
        notify_fn=lambda title, body: notifications.append((title, body)),
    )
    fired_second = store3.process_due_reminders(now_ts=now_ts + 5)
    assert fired_second == []
    assert len(notifications) == 1


def test_timezone_recurrence_snooze_complete_and_cancel(tmp_path: Path) -> None:
    db_path = tmp_path / "reminders_rec.db"
    notifications: list[tuple[str, str]] = []
    store = ReminderStore(
        db_path=db_path,
        notify_fn=lambda title, body: notifications.append((title, body)),
    )

    # Asia/Kolkata (+05:30) 2026-06-15 09:30 -> UTC 04:00
    rec = store.create_reminder(
        title="Morning Standup",
        due_at="2026-06-15T09:30:00",
        timezone_name="Asia/Kolkata",
        recurrence="daily",
    )
    expected_utc = datetime(2026, 6, 15, 4, 0, tzinfo=timezone.utc).timestamp()
    assert abs(rec["due_utc_ts"] - expected_utc) < 1.0
    assert "+05:30" in rec["due_at_local"]

    # Process notification -> recurring daily advances to next day without marking completed
    fired = store.process_due_reminders(now_ts=expected_utc + 10)
    assert len(fired) == 1
    after = store.get_reminder(rec["reminder_id"])
    assert after["status"] == "scheduled"
    assert abs(after["due_utc_ts"] - (expected_utc + 86400)) < 1.0

    # Snooze moves due time ahead by 20 minutes from now_ts
    snooze_now = expected_utc + 86400 - 120
    snoozed = store.snooze_reminder(rec["reminder_id"], minutes=20, now_ts=snooze_now)
    assert snoozed["status"] == "snoozed"
    assert abs(snoozed["due_utc_ts"] - (snooze_now + 1200)) < 1.0

    # Weekdays skips Saturday/Sunday (2026-06-19 is Friday -> next should be Monday 2026-06-22)
    fri_rem = store.create_reminder(
        title="Weekday Check-in",
        due_at="2026-06-19T09:00:00Z",
        timezone_name="UTC",
        recurrence="weekdays",
    )
    mon_expected = datetime(2026, 6, 22, 9, 0, tzinfo=timezone.utc).timestamp()
    completed_fri = store.complete_reminder(
        fri_rem["reminder_id"],
        now_ts=datetime(2026, 6, 19, 9, 5, tzinfo=timezone.utc).timestamp(),
    )
    assert abs(completed_fri["due_utc_ts"] - mon_expected) < 1.0

    # One-shot reminder complete + cancel
    one = store.create_reminder(title="Call Bank", due_at="2026-06-20T12:00:00Z", timezone_name="UTC")
    done_one = store.complete_reminder(one["reminder_id"])
    assert done_one["status"] == "completed"

    two = store.create_reminder(title="Cancel Me", due_at="2026-06-21T12:00:00Z", timezone_name="UTC")
    cancelled = store.cancel_reminder(two["reminder_id"])
    assert cancelled["status"] == "cancelled"
    active = store.list_reminders(include_completed=False)
    active_ids = {r["reminder_id"] for r in active["reminders"]}
    assert one["reminder_id"] not in active_ids
    assert two["reminder_id"] not in active_ids
