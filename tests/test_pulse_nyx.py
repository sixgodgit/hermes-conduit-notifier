"""What Pulse's report says about Nyx: the daily check and the night's dream.

The jobs write ``nyx-daily.json`` into the profile's home (see
``pulse_nyx``); these tests pin what the section says about it, because the
failure this section guards against is silence: a check that stopped running
must read as such, not as a green line that isn't there.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import time
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("pulse_nyx", ROOT / "pulse_nyx.py")
assert _spec is not None and _spec.loader is not None
pulse_nyx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pulse_nyx)

ZONE = ZoneInfo("Europe/Amsterdam")
NOW = datetime(2026, 11, 15, 13, 0, tzinfo=ZONE).timestamp()


def write(home, data: dict) -> None:
    (home / pulse_nyx.FILE).write_text(json.dumps(data), encoding="utf-8")


def at(offset_hours: float) -> str:
    return datetime.fromtimestamp(NOW - offset_hours * 3600, ZONE).isoformat()


def test_no_file_says_nothing(tmp_path):
    assert pulse_nyx.section(tmp_path, ZONE, NOW) == ""


def test_green_check_and_dream(tmp_path):
    write(tmp_path, {
        "health": {"at": at(1), "ok": True, "memories": 9602, "alerts": []},
        "dream": {"at": at(10), "ok": True, "dream": "🌙 梦境：一夜新增 141 条记忆", "wrote_back": True},
    })
    text = pulse_nyx.section(tmp_path, ZONE, NOW)
    assert "all green" in text and "9,602 memories" in text
    assert "141 条记忆" in text


def test_a_finding_says_since_when_it_is_open(tmp_path):
    write(tmp_path, {"health": {"at": at(1), "ok": False, "alerts": [
        {"key": "secrets", "text": "secrets(found=3)", "first_seen": at(48), "count": 4},
        {"key": "fts_index", "text": "fts_index(indexed=1)", "first_seen": at(1), "count": 1},
    ]}})
    text = pulse_nyx.section(tmp_path, ZONE, NOW)
    assert "secrets(found=3) since" in text   # seen before: when it started
    assert "fts_index(indexed=1) (new)" in text  # first sighting is news


def test_a_check_that_stopped_running_is_not_green(tmp_path):
    write(tmp_path, {"health": {"at": at(40), "ok": True, "alerts": []}})
    text = pulse_nyx.section(tmp_path, ZONE, NOW)
    assert "hasn't since" in text and "all green" not in text


def test_a_failed_check_without_details_is_not_green(tmp_path):
    write(tmp_path, {"health": {"at": at(1), "ok": False, "alerts": []}})
    text = pulse_nyx.section(tmp_path, ZONE, NOW)
    assert "all green" not in text
    assert "failed" in text


def test_a_check_that_could_not_run_says_so(tmp_path):
    write(tmp_path, {"health": {"at": at(1), "ok": False, "error": "ModuleNotFoundError: nexsandglass"}})
    text = pulse_nyx.section(tmp_path, ZONE, NOW)
    assert "couldn't run" in text and "ModuleNotFoundError" in text


def test_a_dream_not_kept_in_memory_says_so(tmp_path):
    write(tmp_path, {"dream": {"at": at(2), "dream": "梦境：什么都没发生", "wrote_back": False}})
    text = pulse_nyx.section(tmp_path, ZONE, NOW)
    assert "not kept in memory" in text


def test_missing_stale_and_unreadable_entries_are_all_said(tmp_path):
    write(tmp_path, {"updated_at": at(1)})
    text = pulse_nyx.section(tmp_path, ZONE, NOW)
    assert "hasn't recorded a result yet" in text
    # A broken file is the same as none: the section never breaks a report.
    (tmp_path / pulse_nyx.FILE).write_text("{not json", encoding="utf-8")
    assert pulse_nyx.section(tmp_path, ZONE, NOW) == ""


def test_the_room_a_report_has_is_respected(tmp_path):
    write(tmp_path, {
        "health": {"at": at(1), "ok": False, "alerts": [
            {"key": "k%d" % n, "text": "x" * 400, "first_seen": at(1), "count": 1} for n in range(9)
        ]},
        "dream": {"at": at(2), "dream": "y" * 2000, "wrote_back": True},
    })
    text = pulse_nyx.section(tmp_path, ZONE, NOW)
    assert len(text) < 1200  # clipped: a report's room is finite
    assert time.time() > 0
