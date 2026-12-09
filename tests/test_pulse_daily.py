"""User-requested daily sources get cards without a model deciding to omit them."""

import json
from datetime import datetime

from test_pulse import pulse
from test_pulse_followup import live  # noqa: F401
from test_pulse_mail import NOW, ZONE, snapshot


def daily_sources(home):
    at = datetime.fromtimestamp(NOW - 11 * 3600, ZONE).isoformat()
    (home / "nyx-daily.json").write_text(json.dumps({
        "dream": {"at": at, "ok": True, "wrote_back": True,
                  "dream": "🌙 梦境 2026-11-18；一夜新增 186 条记忆（agent 61、user 71）；"
                           "像新事实的几句：电视 ADB 又断了，等你唤醒电视。",
                  "stats": {"added_24h": 186, "proposals": 58, "applied": 0}},
        "health": {"at": at, "ok": False, "alerts": [{"key": "entity_index", "text": "index incomplete"}]},
    }), encoding="utf-8")
    snapshot(home)


def test_tick_publishes_fixed_daily_cards_without_a_model(live, monkeypatch):
    daily_sources(live.home)
    live.store.set("time_zone", "Europe/Amsterdam")
    live.store.set("brief_time", "07:00")
    # The source writer can run alongside this suite. This test owns the
    # fixed-card path, not the independent stale-build/delivery contracts.
    monkeypatch.setattr(pulse, "build_stamp", lambda: pulse._build)
    # Reading Hermes's optional compaction wording imports its process
    # bootstrap, which would provision a runtime for this scratch home.
    monkeypatch.setattr(pulse.compaction_skip, "_notices", {})
    for name in ("_maybe_memory", "_maybe_probe", "_maybe_followup", "_maybe_moment", "_maybe_brief", "_maybe_report"):
        monkeypatch.setattr(pulse, name, lambda *args: False)
    assert pulse._hosts_chats()
    pulse.tick(NOW)
    assert live.store.get("last_tick_at") == NOW
    cards = live.store.cards()
    dreams = [card for card in cards if card["title"].startswith("Nyx 每日摘要")]
    assert len(dreams) == 1
    assert "186" in dreams[0]["news"] and "58" in dreams[0]["news"]
    assert "实际应用 0" in dreams[0]["news"]
    assert "告警" in dreams[0]["news"]
    # The night itself is readable on the card, without the opening line that
    # only repeats the numbers above it.
    assert "电视 ADB 又断了" in dreams[0]["news"]
    assert "梦境 2026-11-18" not in dreams[0]["news"]
    mail = [card for card in cards if card["title"].startswith("每日邮件概览")]
    assert len(mail) == 1
    assert "example" in mail[0]["news"]


def test_dream_card_reads_the_count_back_when_the_stat_is_missing(live):
    """Nyx's file states the night's count in words even when a writer leaves
    added_24h out; the card must not say "未知" over it."""
    at = datetime.fromtimestamp(NOW - 11 * 3600, ZONE).isoformat()
    (live.home / "nyx-daily.json").write_text(json.dumps({
        "dream": {"at": at, "ok": True, "wrote_back": True,
                  "dream": "🌙 梦境 2026-11-18；一夜新增 38 条记忆（agent 13）；像新事实的几句：每周一 9:00 的贵金属体检。",
                  "stats": {"proposals": 31, "applied": 0}},
    }), encoding="utf-8")
    live.store.set("brief_time", "07:00")
    pulse.daily.publish(live.home, live.store, ZONE, NOW)
    dreams = [c for c in live.store.cards() if c["title"].startswith("Nyx 每日摘要")]
    assert len(dreams) == 1
    assert "新增 38 条记忆" in dreams[0]["news"]
    assert "每周一 9:00 的贵金属体检" in dreams[0]["news"]
    assert "未知" not in dreams[0]["news"]


def test_daily_card_publication_is_idempotent_even_after_dismissal(live):
    daily_sources(live.home)
    live.store.set("brief_time", "07:00")
    first = pulse.daily.publish(live.home, live.store, ZONE, NOW)
    assert len(first) == 2
    for card_id in first:
        live.store.dismiss_card(card_id, True, NOW + 10)
    assert pulse.daily.publish(live.home, live.store, ZONE, NOW + 30) == []
    assert len(live.store.cards()) == 2


def test_explicit_mail_action_language_gets_a_once_only_review_card(live):
    data = snapshot(live.home)
    message = data["accounts"][0]["messages"][0]
    message.update(priority=170, body_status="read", subject="Tax office document",
                   excerpt="Mogelijk moet u actie ondernemen. Read your official document.")
    (live.home / "pulse-mail.json").write_text(json.dumps(data), encoding="utf-8")
    live.store.set("brief_time", "07:00")
    pulse.daily.publish(live.home, live.store, ZONE, NOW)
    reviews = [c for c in live.store.cards() if str(c.get("subject") or "").startswith("mail-review:")]
    assert len(reviews) == 1
    assert "待核实" in reviews[0]["news"]
    assert "Tax office document" in reviews[0]["news"]
    assert "不代表尚未办理" in reviews[0]["news"]
    assert pulse.daily.publish(live.home, live.store, ZONE, NOW + 30) == []


def test_mail_review_does_not_reopen_explicitly_handled_or_unreadable_content(live):
    data = snapshot(live.home)
    message = data["accounts"][0]["messages"][0]
    message.update(priority=170, body_status="read", excerpt="Please confirm the details.",
                   context="[Sent] I have already confirmed the details.")
    (live.home / "pulse-mail.json").write_text(json.dumps(data), encoding="utf-8")
    live.store.set("brief_time", "07:00")
    pulse.daily.publish(live.home, live.store, ZONE, NOW)
    assert not [c for c in live.store.cards() if str(c.get("subject") or "").startswith("mail-review:")]


def test_no_fixed_cards_appear_when_off_before_brief_or_with_stale_data(live):
    daily_sources(live.home)
    live.store.set("enabled", False)
    assert pulse.daily.publish(live.home, live.store, ZONE, NOW) == []
    live.store.set("enabled", True)
    live.store.set("brief_time", "15:00")
    assert pulse.daily.publish(live.home, live.store, ZONE, NOW) == []
    live.store.set("brief_time", "07:00")
    assert pulse.daily.publish(live.home, live.store, ZONE, NOW + 48 * 3600) == []
    assert live.store.cards() == []
