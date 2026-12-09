"""What Nyx, the memory system, did: the daily check and the night's dream.

Nyx runs on this host as Hermes's memory provider, and its two daily jobs
(``~/.hermes/scripts/nyx_health_daily.py`` at 06:30,
``nyx_dream_nightly.py`` at 03:00) each record their result in one small JSON
file, ``nyx-daily.json`` in the profile's home. They record it because a
cron job here has no chat to deliver to, and Pulse's report reads chats, cron
job health, the Shortcuts inbox and memory files — not a script's stdout. The
file is the seam between the two.

This section is what Pulse's report and morning brief read from it: whether
the check is green, the findings that are still open (a finding seen on
earlier days says since when, so a week-old one is not reported as news), and
one line of the night's dream. Missing or stale entries are said plainly: a
check that stopped running is the failure this section exists to catch.

The jobs write it, so it is only ever read here. Nothing in this module calls
Nyx.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any

FILE = "nyx-daily.json"
# A check older than this is reported as stale rather than as its result.
FRESH_S = 36 * 3600.0
DREAM_CLIP = 420
ALERT_CLIP = 150
MAX_ALERTS = 4
TITLE = "## Nyx, the memory system"


def _load(home: Path) -> dict:
    try:
        data = json.loads((Path(home) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _when(value: Any, zone: tzinfo) -> tuple[float, str]:
    """The entry's instant and how the section names it ("15 Nov 06:30")."""
    try:
        instant = datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError, OverflowError):
        return 0.0, "an unknown time"
    return instant, datetime.fromtimestamp(instant, zone).strftime("%d %b %H:%M")


def _day(value: Any, zone: tzinfo) -> str:
    instant, _ = _when(value, zone)
    return datetime.fromtimestamp(instant, zone).strftime("%d %b") if instant else "an unknown day"


def _clip(text: Any, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _alerts(entry: dict, zone: tzinfo) -> str:
    """The findings still open, each saying since when it has been open."""
    found = [a for a in (entry.get("alerts") or []) if isinstance(a, dict)]
    if not found:
        return ""
    parts = []
    for alert in found[:MAX_ALERTS]:
        seen = int(alert.get("count") or 1)
        since = f" since {_day(alert.get('first_seen'), zone)}" if seen > 1 else " (new)"
        parts.append(_clip(alert.get("text") or alert.get("key"), ALERT_CLIP) + since)
    more = f", and {len(found) - MAX_ALERTS} more" if len(found) > MAX_ALERTS else ""
    return "; ".join(parts) + more


def _check(entry: dict, zone: tzinfo, now: float) -> str:
    instant, when = _when(entry.get("at"), zone)
    if not instant:
        return "- The daily check hasn't recorded a result yet."
    if now - instant > FRESH_S:
        return f"- The daily check last ran {when}, and hasn't since."
    if entry.get("error"):
        return f"- Check {when}: it couldn't run: {_clip(entry['error'], ALERT_CLIP)}"
    findings = _alerts(entry, zone)
    if findings:
        return f"- Check {when}: {findings}"
    if entry.get("ok") is False:
        return f"- Check {when}: failed; no finding details were recorded."
    if entry.get("ok") is not True:
        return f"- Check {when}: result unknown."
    memories = entry.get("memories")
    tail = f"; {memories:,} memories" if isinstance(memories, int) else ""
    return f"- Check {when}: all green{tail}."


def _dream(entry: dict, zone: tzinfo, now: float) -> str:
    instant, when = _when(entry.get("at"), zone)
    if not instant:
        return "- The night's dream hasn't recorded a result yet."
    if now - instant > FRESH_S:
        return f"- The night's dream last ran {when}."
    text = _clip(entry.get("dream") or entry.get("summary"), DREAM_CLIP)
    if not text:
        return f"- Dream {when}: nothing written down."
    wrote = entry.get("wrote_back")
    tail = "" if wrote is not False else " (not kept in memory)"
    return f"- Dream {when}: {text}{tail}"


def section(home: Path, zone: tzinfo, now: float | None = None) -> str:
    """Nyx's line for this report, or "" when this host keeps no Nyx record."""
    data = _load(home)
    if not data:
        return ""
    now = time.time() if now is None else now
    lines = [line for line in (_check(data.get("health") or {}, zone, now),
                               _dream(data.get("dream") or {}, zone, now)) if line]
    return TITLE + "\n" + "\n".join(lines) if lines else ""
