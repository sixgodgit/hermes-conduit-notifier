"""Cached mailbox evidence reaches both Pulse turns without mailbox I/O."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from test_pulse import SID, pulse
from test_pulse_followup import live  # noqa: F401

ZONE = ZoneInfo("Europe/Amsterdam")
NOW = datetime(2026, 11, 18, 14, 0, tzinfo=ZONE).timestamp()


def snapshot(home, *, at=NOW, accounts=None):
    account = {
        "name": "example", "ok": True, "scanned": 3, "complete": True,
        "unread": 2, "unread_recent": 1, "body_failures": 0, "omitted": 2,
        "messages": [{
            "id": "42", "subject": "Please review the renewal proposal",
            "sender": "Example office <office@example.org>",
            "at": datetime.fromtimestamp(NOW - 3600, ZONE).isoformat(),
            "unread": False, "flagged": False, "priority": 40,
            "excerpt": "Please review the renewal proposal before Friday.",
            "context": "No later reply was found in the inspected thread.",
            "has_attachment": True, "thread_complete": False,
        }],
    }
    data = {
        "version": 1, "at": datetime.fromtimestamp(at, ZONE).isoformat(),
        "since": datetime.fromtimestamp(NOW - 14 * 86400, ZONE).isoformat(),
        "unread_since": datetime.fromtimestamp(NOW - 86400, ZONE).isoformat(),
        "accounts": [account] if accounts is None else accounts,
    }
    (home / "pulse-mail.json").write_text(json.dumps(data), encoding="utf-8")
    return data


def test_mail_evidence_reaches_report_and_morning_brief(live):
    snapshot(live.home)
    gathered = pulse.report.gather(live.home, live.store, home_chat_id=SID, now=NOW)
    brief = pulse.brief.context(live.home, live.store, [], home_chat_id=SID, now=NOW, zone=ZONE)
    for text in (gathered.text, brief):
        assert "Please review the renewal proposal" in text
        assert "office@example.org" in text
        assert "42" in text
        assert "Friday" in text


def test_stale_or_future_snapshot_never_repeats_mail_as_current(live):
    for at in (NOW - 9 * 3600, NOW + 600):
        snapshot(live.home, at=at)
        text = pulse.report.mail.section(live.home, ZONE, NOW)
        assert "stale" in text.lower() or "invalid" in text.lower()
        assert "Please review the renewal proposal" not in text
        assert "unread in the past 24 hours" not in text


def test_corrupt_snapshot_and_partial_mailbox_reads_are_not_silent(live):
    path = live.home / "pulse-mail.json"
    assert pulse.report.mail.section(live.home, ZONE, NOW) == ""
    path.write_text("{broken", encoding="utf-8")
    assert "unreadable" in pulse.report.mail.section(live.home, ZONE, NOW).lower()
    data = snapshot(live.home)
    data["accounts"][0].update(complete=False, body_failures=2)
    data["accounts"].append({"name": "offline", "ok": False, "error": "timeout"})
    path.write_text(json.dumps(data), encoding="utf-8")
    text = pulse.report.mail.section(live.home, ZONE, NOW)
    assert "offline: unavailable" in text
    assert "LIMITED metadata coverage" in text
    assert "2 preview reads failed" in text
    assert "Please review the renewal proposal" in text


def test_odd_rows_and_large_previews_cannot_break_or_expand_a_report(live):
    data = snapshot(live.home)
    original = data["accounts"][0]["messages"][0]
    data["accounts"][0]["messages"] = [
        {**original, "id": str(n), "priority": "bad" if n == 0 else n,
         "excerpt": "mail text " * 5000, "context": "thread " * 5000} for n in range(50)
    ] + [None, "not a message"]
    (live.home / "pulse-mail.json").write_text(json.dumps(data), encoding="utf-8")
    text = pulse.report.mail.section(live.home, ZONE, NOW)
    assert len(text) <= pulse.report.mail.BUDGET
    assert "omitted" in text
    assert "partial thread context" in text
