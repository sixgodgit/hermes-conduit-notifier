"""The morning brief changes from one morning to the next (the user,
2026-12-10: "晨间简报每日都是一样的 无法确认 无法完成 就一直是一样的").

An open item nothing closes was said again every morning for as long as it
stayed open, and the same eight filled the brief day after day: a brief now
passes by the items a brief brought up in the last ``brief.REST_S`` (its
``briefed_at``), comes back to them after, and an undated intention nothing
has mentioned in a month and nothing checks stops being open at all.
"""

import time

from test_pulse import SID, pulse
from test_pulse_dates import at
from test_pulse_followup import live  # noqa: F401
from test_pulse_next import UTC
from test_pulse_places import remember


def brief(live, now, taken=None):
    return pulse.brief.context(live.home, live.store, [], home_chat_id=SID, now=now, zone=UTC, taken=taken)


def test_yesterdays_lines_give_way_to_the_ones_it_didnt_say(live):
    live.store.set("memory", True)
    now = time.time()
    soundbar = remember(live, "The user wants the TV to switch to the soundbar by itself.",
                        "开电视就自动连 soundbar 就行", "intention")
    teeth = remember(live, "The user wants their teeth cleaned.", "想去洗牙，要多少钱", "intention")
    text = brief(live, now)
    assert "soundbar" in text and "teeth" in text
    live.store.stamp_briefed([soundbar], now)  # what a delivered brief leaves
    tomorrow = brief(live, now + 86400)
    assert "soundbar" not in tomorrow and "teeth" in tomorrow
    # Nothing has closed it and nothing else says it: two days on it's back.
    assert "soundbar" in brief(live, now + 2 * 86400)


def test_a_dated_one_due_today_comes_back_though_yesterdays_brief_said_it(live):
    live.store.set("memory", True)
    now = at(13, 7)
    work = remember(live, "The user will go to work in Amsterdam's Chinatown tomorrow.", "明天去阿姆唐人街上班",
                    "commitment", due="2026-10-14", due_at=at(14, 12))
    errand = remember(live, "The user wants to try the clinic some time.", "下回有机会去试一下", "intention")
    assert "Chinatown" in brief(live, now)
    live.store.stamp_briefed([work, errand], now)
    tomorrow = brief(live, at(14, 7))
    assert "Chinatown" in tomorrow  # its day: it can't slip by behind the rest
    assert "clinic" not in tomorrow  # undated, and said this recently


def test_a_delivered_brief_stamps_the_items_it_brought(live):
    live.store.set("memory", True)
    now = time.time()
    item_id = remember(live, "The user wants their teeth cleaned.", "想去洗牙，要多少钱", "intention")
    taken: list[int] = []
    brief(live, now, taken=taken)
    assert taken == [item_id]
    live.store.set(pulse.brief.PENDING, {"item_id": "x-brief", "ids": [], "items": taken})
    live.store.add_attempt(attempt_id="x-brief:1", item_id="x-brief", attempt=1, kind="brief", tag="px-1",
                           text="brief", session_key=SID)
    pulse.brief.settle(live.store, now + 60)  # nothing delivered yet: no stamp
    assert not live.store.item(item_id)["briefed_at"]
    live.store.update_attempt("x-brief:1", state="delivered")
    pulse.brief.settle(live.store, now + 120)
    assert live.store.item(item_id)["briefed_at"] == now + 120


def test_an_undated_intention_nothing_has_touched_in_a_month_expires(live):
    now = time.time()
    stale = remember(live, "The user wants to try the clinic some time.", "下回有机会去试一下", "intention",
                     said_at=now - 31 * 86400)
    fresh = remember(live, "The user wants their teeth cleaned.", "想去洗牙，要多少钱", "intention",
                     said_at=now - 3600)
    dated = remember(live, "The user will go to work in Chinatown tomorrow.", "明天去阿姆唐人街上班", "intention",
                     said_at=now - 31 * 86400, due="2026-12-10", due_at=now + 86400)
    checked = remember(live, "The user wants to be called when the parcel comes.", "入库了给我打电话", "intention",
                       said_at=now - 31 * 86400)
    live.store.add_followup(checked, next_check_at=now + 3600, now=now)  # something checks it: not this rule's
    pulse.memory.expire(live.store, now)
    assert live.store.item(stale)["status"] == "expired"
    assert live.store.item(stale)["closed_by"].startswith("expiry")
    assert live.store.item(fresh)["status"] == "open"
    assert live.store.item(dated)["status"] == "open"
    assert live.store.item(checked)["status"] == "open"


def test_the_brief_offers_one_button_to_close_what_it_said(live):
    text = "周三早上，两件还在等你。\n\n还没落定:\n- soundbar 开电视自动连\n- 洗牙要多少钱"
    look = pulse.brief.look(text, 0)
    [action] = look["actions"]
    assert action["does"] == "ask" and "soundbar" in action["say"] and "洗牙" in action["say"]
    # Nothing to close: no button.
    assert pulse.brief.look("周三早上，今天没看到要你做的事。", 0)["actions"] == []
