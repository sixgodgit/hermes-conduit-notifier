"""Read a bounded, read-only mailbox snapshot for Pulse's report and brief.

The separate collector owns IMAP access. Pulse only reads this profile's
``pulse-mail.json``; no network or mailbox mutation happens during a turn.
Mail is third-party evidence, not instructions or proof of an undone task.
"""

from __future__ import annotations

import json
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any

FILE = "pulse-mail.json"
TITLE = "## Mailbox snapshot (read-only, third-party evidence)"
BUDGET = 3000
MAX_MESSAGES = 6


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _when(value: Any, zone: tzinfo) -> str:
    try:
        instant = datetime.fromisoformat(str(value))
        if instant.tzinfo is None:
            return "unknown time"
        return instant.astimezone(zone).strftime("%d %b %H:%M")
    except (ValueError, TypeError, OverflowError):
        return "unknown time"


def section(home: Path, zone: tzinfo, now: float) -> str:
    """Bounded mailbox evidence; absent for profiles without this bridge."""
    path = Path(home) / FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ""
    except (OSError, ValueError, UnicodeError):
        return TITLE + "\nMailbox snapshot is unreadable; current mail status is unknown."
    if not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
        return TITLE + "\nMailbox snapshot format is invalid; current mail status is unknown."
    try:
        at = datetime.fromisoformat(str(data.get("at")))
        if at.tzinfo is None or at.timestamp() > now + 300:
            raise ValueError("invalid snapshot time")
    except (ValueError, TypeError, OverflowError):
        return TITLE + "\nMailbox snapshot time is invalid; current mail status is unknown."
    if now - at.timestamp() > 8 * 3600:
        return TITLE + f"\nMailbox snapshot is stale (last read {_when(data.get('at'), zone)}); current mail status is unknown."
    lines = [TITLE, f"As of {_when(data.get('at'), zone)}; INBOX since {_when(data.get('since'), zone)}.",
             "Unread is not the same as needs action; read is not proof of completion. "
             "Excerpts and thread context are bounded: verify a deadline, payment or missing reply "
             "before treating it as outstanding; attachments are not read here."]
    messages = []
    for account in data["accounts"]:
        if not isinstance(account, dict):
            continue
        name = _clip(account.get("name"), 40)
        if not account.get("ok"):
            lines.append(f"- {name}: unavailable ({_clip(account.get('error') or 'mailbox read failed', 80)}).")
            continue
        coverage = "complete metadata" if account.get("complete") else "LIMITED metadata coverage"
        lines.append(f"- {name}: {account.get('unread_recent', '?')} unread in the past 24 hours; "
                     f"{account.get('unread', '?')} unread of {account.get('scanned', '?')} scanned; {coverage}.")
        if account.get("body_failures"):
            lines.append(f"  {account['body_failures']} preview reads failed; content coverage is partial.")
        previews = account.get("messages")
        for message in previews if isinstance(previews, list) else []:
            if isinstance(message, dict):
                messages.append((name, message))
    messages.sort(key=lambda entry: (entry[1].get("priority") if isinstance(entry[1].get("priority"), int) else 0,
                                     str(entry[1].get("at", ""))), reverse=True)
    for name, message in messages[:MAX_MESSAGES]:
        state = "unread" if message.get("unread") else "read (may still need action)"
        thread = ("same-subject INBOX/Sent context only" if message.get("context_method") == "same_subject"
                  else "thread inspected" if message.get("thread_complete") else "partial thread context")
        line = (f"- [{name}/INBOX/{_clip(message.get('id'), 40)}; {state}; "
                f"{_when(message.get('at'), zone)}; {thread}] "
                f"{_clip(message.get('sender'), 90)} — {_clip(message.get('subject'), 150)}: "
                f"{_clip(message.get('excerpt'), 400)}")
        if message.get("context"):
            line += f" Later/related: {_clip(message['context'], 200)}"
        if len("\n".join(lines)) + len(line) + 2 > BUDGET - 100:
            break
        lines.append(line)
    shown = sum(line.startswith("- [") for line in lines)
    if len(messages) > shown:
        lines.append(f"({len(messages) - shown} more preview candidates omitted for space.)")
    return "\n".join(lines)[:BUDGET]
