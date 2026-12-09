"""Bounded, read-only Himalaya snapshots for Pulse (stdlib only).

Mail is untrusted data, never instructions. This module never invokes a shell,
changes flags, sends messages, or stores complete message bodies.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

FILE = "pulse-mail.json"
PAGE_SIZE = 100
MAX_ENVELOPES = 300
COMMAND_TIMEOUT = 25
TOTAL_TIMEOUT = 150
MAX_MESSAGES = 24
PRIMARY_READS = 8
MAX_BODY_READS = 12
_IMPORTANT = re.compile(
    r"belasting|tax\b|bezwaar|insurance|verzekering|invoice|factuur|payment due|"
    r"security alert|suspicious|deadline|please (?:reply|review|send|confirm)|"
    r"action required|expires?|expiring|verloopt|abonnement|回复|到期|税|保险|截止", re.I)
_NOISE = re.compile(r"newsletter|weekly digest|sale\b|discount|receipt|order confirmation|"
                    r"workflow|github actions|build (?:passed|failed)|促销|验证码", re.I)
_AUTOMATED = re.compile(r"no.?reply|notifications?|newsletter|mailer|bot\b", re.I)
_OFFICIAL = re.compile(r"@(?:[^@]*\.)?(?:overheid\.nl|belastingdienst\.nl|denhaag\.nl)$", re.I)
_PROMOTIONAL = re.compile(r"(?:^|[.@])(?:nieuws|news|marketing|campaign)(?:[.@]|$)|newsletter|black friday", re.I)
_PASSIVE_SHIPMENT = re.compile(r"(?:factuur|bestelling|order).*(?:verzonden|afgeleverd|shipped|delivered)", re.I)
_SENSITIVE = re.compile(r"\botp\b|one.time (?:pass|code)|verification|verify your|verificatie|"
                        r"reset.*password|password.*reset|magic (?:link|code)|sign.in code|"
                        r"login code|验证码|动态口令|重置密码", re.I)
_URL = re.compile(r"https?://[^\s<>\"'()]+", re.I)


class MailError(ValueError):
    """Only fixed, non-sensitive error codes may cross the subprocess boundary."""


def _json(runner, args):
    try:
        result = runner(["himalaya", *args], capture_output=True, text=True, timeout=COMMAND_TIMEOUT,
                        stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise MailError("command_timeout") from None
    except OSError:
        raise MailError("command_unavailable") from None
    if result.returncode:
        raise MailError("command_failed")
    try:
        return json.loads(result.stdout)
    except (ValueError, TypeError):
        raise MailError("invalid_json") from None


def _envelopes(value):
    if not isinstance(value, list):
        raise MailError("invalid_envelopes")
    return [_envelope(item) for item in value]


def _envelope(item):
    if not isinstance(item, dict):
        raise MailError("invalid_envelopes")
    identifier = item.get("id")
    sender = item.get("from") or {}
    flags = item.get("flags")
    if (not isinstance(identifier, (str, int)) or isinstance(identifier, bool) or not str(identifier) or
            str(identifier).startswith("-") or re.search(r"[\x00-\x1f]", str(identifier))):
        raise MailError("invalid_envelopes")
    if not isinstance(sender, dict) or any(not isinstance(sender.get(key) or "", str) for key in ("addr", "name")):
        raise MailError("invalid_envelopes")
    if not isinstance(item.get("subject") or "", str) or not isinstance(flags, list):
        raise MailError("invalid_envelopes")
    if any(not isinstance(flag, str) for flag in flags):
        raise MailError("invalid_envelopes")
    try:
        at = datetime.fromisoformat(item.get("date", ""))
    except (ValueError, TypeError):
        raise MailError("invalid_envelopes") from None
    if at.tzinfo is None:
        raise MailError("invalid_envelopes")
    canonical = {"seen": "Seen", "flagged": "Flagged"}
    return {**item, "_at": at, "subject": item.get("subject") or "",
            "from": {key: sender.get(key) or "" for key in ("name", "addr")},
            "flags": [canonical.get(flag.lstrip("\\").lower(), flag) for flag in flags]}


def _scan(account, now, runner):
    since = now - timedelta(days=14)
    query = f"after {(since - timedelta(days=1)).date()} order by date desc"
    unique = {}
    row = {"name": account, "ok": False, "scanned": 0, "complete": False, "unread": 0,
           "unread_recent": 0, "body_failures": 0, "omitted": 0, "messages": []}
    for page in range(1, MAX_ENVELOPES // PAGE_SIZE + 1):
        try:
            batch = _envelopes(_json(runner, ["envelope", "list", "-a", account, "-f", "INBOX", "--page", str(page),
                                            "--page-size", str(PAGE_SIZE), "--output", "json", "--quiet", query]))
        except MailError as exc:
            row["error"] = str(exc)
            break
        row["ok"] = True
        for item in batch:
            if since <= item["_at"] <= now:
                unique.setdefault(str(item["id"]), item)
        if len(batch) < PAGE_SIZE:
            row["complete"] = True
            break
    unread = [item for item in unique.values() if "Seen" not in item["flags"]]
    row.update(scanned=len(unique), omitted=len(unique), unread=len(unread),
               unread_recent=sum(item["_at"] >= now - timedelta(days=1) for item in unread))
    _enrich(row, list(unique.values()), now, runner)
    return row


def _priority(item, now):
    subject = item.get("subject") or ""
    if _SENSITIVE.search(subject):
        return -100
    sender = item.get("from") or {}
    text = subject + " " + sender.get("addr", "")
    flags = item["flags"]
    score = 10 if "Seen" not in flags else 0
    score += 20 if item["_at"] >= now - timedelta(days=1) else 0
    score += 100 if "Flagged" in flags else 0
    score += 80 if _IMPORTANT.search(text) else 0
    score += 40 if sender.get("addr") and not _AUTOMATED.search(sender["addr"]) else 0
    score += 90 if _OFFICIAL.search(sender.get("addr", "")) else 0
    score -= 70 if _NOISE.search(text) else 0
    # A generic word like insurance/invoice must not let a newsletter or
    # shipping receipt crowd the actual tax documents out of the brief.
    score -= 100 if (_PROMOTIONAL.search(subject) or _PROMOTIONAL.search(sender.get("addr", ""))
                     or _PASSIVE_SHIPMENT.search(subject)) else 0
    return score


def _clip(text, limit):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _safe_url(match):
    try:
        value = urlsplit(match.group())
        if (value.username or value.password or
                re.search(r"login|auth|verify|reset|token|magic|sso", value.path, re.I) or
                re.search(r"[A-Za-z0-9_-]{24,}", value.path)):
            return "[sensitive link removed]"
        return urlunsplit((value.scheme, value.netloc, value.path, "", ""))
    except ValueError:
        return "[link removed]"


def _redact(text):
    text = _URL.sub(_safe_url, text)
    text = re.sub(r"(?i)\b(password|passwd|api[ _-]?key|access[ _-]?token|secret|otp)\s*[:=]\s*\S+",
                  r"\1: [redacted]", text)
    text = re.sub(r"(?i)\bauthorization\s*:\s*\S+(?:\s+\S+)?", "Authorization: [redacted]", text)
    if _SENSITIVE.search(text):
        text = re.sub(r"\b\d{4,8}\b", "[code removed]", text)
    return re.sub(r"\b[A-Za-z0-9_-]{32,}\b", "[token removed]", text)


class _BodyText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        if tag in ("p", "div", "br", "li"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _excerpt(text):
    text = text.replace("\r\n", "\n")
    text = re.sub(r"\A(?:[A-Za-z][\w-]*:.*\n(?:[ \t].*\n)*)+\n", "", text)
    parser = _BodyText()
    parser.feed(text)
    clean = _redact("".join(parser.parts))
    pieces = [piece.strip() for piece in re.split(r"\n+|(?<=[.!?])\s+", clean) if piece.strip()]
    # Inspect all of the body, so an actionable final paragraph survives a long footer/header.
    pieces.sort(key=lambda piece: 2 if _IMPORTANT.search(piece) else int("https://" in piece), reverse=True)
    useful = " ".join(pieces)
    return _clip(useful, 1100), len(_clip(useful, len(useful) + 1)) > 1100


def _message(item, now):
    sender = item.get("from") or {}
    sensitive = bool(_SENSITIVE.search(item.get("subject") or ""))
    return {"id": str(item["id"]), "subject": _clip(_redact(item.get("subject") or ""), 180),
            "sender": _clip(_redact(f"{sender.get('name') or ''} <{sender.get('addr') or ''}>"), 120),
            "at": item["_at"].isoformat(), "unread": "Seen" not in item["flags"],
            "flagged": "Flagged" in item["flags"], "priority": _priority(item, now),
            "excerpt": "", "context": "", "has_attachment": bool(item.get("has_attachment")),
            "thread_complete": False, "excerpt_truncated": False,
            "body_status": ("sensitive_skipped" if sensitive else
                            "budget_exhausted" if _priority(item, now) >= 30 else "not_selected")}


def _body(row, folder, item, runner, cache):
    key = (folder, str(item["id"]))
    if key in cache:
        return cache[key]
    if _SENSITIVE.search(item.get("subject") or ""):
        return "", False, "sensitive_skipped"
    if len(cache) >= MAX_BODY_READS:
        return "", False, "budget_exhausted"
    try:
        text = _json(runner, ["message", "read", "-a", row["name"], "-f", folder, "--preview",
                              "--output", "json", "--quiet", str(item["id"])])
        if not isinstance(text, str):
            raise MailError("invalid_body")
        excerpt, truncated = _excerpt(text)
        value = excerpt, truncated, "read"
    except MailError as exc:
        if str(exc) == "collection_timeout":
            return "", False, "collection_timeout"
        row["body_failures"] += 1
        value = "", False, "failed"
    cache[key] = value
    return value


def _subject(text):
    return re.sub(r"^(?:(?:re|fw|fwd|aw|回复|转发)\s*:\s*)+", "", text or "", flags=re.I).strip()


def _sent_folders(row, runner):
    try:
        folders = _json(runner, ["folder", "list", "-a", row["name"], "--output", "json", "--quiet"])
        if not isinstance(folders, list) or any(not isinstance(folder, dict) or
                                               not isinstance(folder.get("name"), str) for folder in folders):
            raise MailError("invalid_folders")
        return [folder["name"] for folder in folders if "\\sent" in str(folder.get("desc", "")).lower()]
    except MailError as exc:
        row["context_error"] = str(exc)
        return []


def _related(row, title, folders, runner):
    query = f"subject {json.dumps(title, ensure_ascii=False)} order by date desc"
    related = {}
    gaps = [] if folders else ["Sent folder unavailable"]
    for folder in ["INBOX", *folders]:
        try:
            batch = _envelopes(_json(runner, ["envelope", "list", "-a", row["name"], "-f", folder,
                                            "--page", "1", "--page-size", str(PAGE_SIZE), "--output", "json",
                                            "--quiet", query]))
            if len(batch) >= PAGE_SIZE:
                gaps.append("subject search capped")
            for item in batch:
                if _subject(item.get("subject")).casefold() == title.casefold():
                    related[(folder, str(item["id"]))] = item
        except MailError:
            gaps.append("subject search failed")
    return related, gaps


def _context(row, message, item, folders, runner, cache, topics):
    title = _subject(item.get("subject"))
    if not title:
        message["context_coverage"] = "No subject; thread context unavailable"
        return
    if title.casefold() not in topics:
        topics[title.casefold()] = _related(row, title, folders, runner)
    related, gaps = topics[title.casefold()]
    gaps = list(gaps)
    lines = []
    for (folder, identifier), other in sorted(related.items(), key=lambda entry: entry[1]["_at"], reverse=True):
        if folder == "INBOX" and identifier == message["id"]:
            continue
        excerpt, truncated, status = _body(row, folder, other, runner, cache)
        if status != "read":
            gaps.append(f"matching body {status}")
        if truncated:
            gaps.append("matching body truncated")
        lines.append(f"[{_redact(folder)} #{identifier} {other['_at'].isoformat()}] "
                     f"{_clip(excerpt, 420) if status == 'read' else '[' + status + ']'}")
    context = "\n".join(lines)
    message.update(context=_clip(context, 1000), context_method="same_subject",
                   context_truncated=len(context) > 1000)
    if message["excerpt_truncated"] or len(context) > 1000:
        gaps.append("saved excerpts truncated")
    message["thread_complete"] = not gaps
    message["context_coverage"] = ("INBOX and Sent searched; all matching bodies read" if not gaps
                                   else "; ".join(dict.fromkeys(gaps)))


def _enrich(row, items, now, runner):
    ranked = sorted(items, key=lambda item: (_priority(item, now), item["_at"]), reverse=True)
    candidates = [item for item in ranked if _priority(item, now) >= 30 or
                  ("Seen" not in item["flags"] and item["_at"] >= now - timedelta(days=1))][:MAX_MESSAGES]
    row["messages"] = [_message(item, now) for item in candidates]
    row["omitted"] = len(items) - len(candidates)
    cache = {}
    primary = [(message, item) for message, item in zip(row["messages"], candidates)
               if message["priority"] >= 30][:PRIMARY_READS]
    for message, item in primary:
        excerpt, truncated, status = _body(row, "INBOX", item, runner, cache)
        message.update(excerpt=excerpt, excerpt_truncated=truncated, body_status=status)
    folders = _sent_folders(row, runner) if primary else []
    topics = {}
    for message, item in primary:
        if message["body_status"] == "read":
            _context(row, message, item, folders, runner, cache, topics)


def _accounts(accounts, runner):
    if accounts is None:
        value = _json(runner, ["account", "list", "--output", "json", "--quiet"])
        if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
            raise MailError("invalid_accounts")
        accounts = [item.get("name") for item in value]
    if not isinstance(accounts, (list, tuple)) or any(not isinstance(name, str) or not name or
                                                    name.startswith("-") or "\x00" in name for name in accounts):
        raise MailError("invalid_accounts")
    if not accounts:
        raise MailError("no_accounts")
    return list(dict.fromkeys(accounts))


def collect_snapshot(accounts=None, *, now=None, runner=None, clock=None):
    """Collect bounded candidates, not a claim that unread mail equals unfinished work.

    ``complete`` covers INBOX metadata pagination only. ``thread_complete``
    covers the explicitly labelled same-subject INBOX/Sent search, not other
    folders or semantic proof that the user has/has not dealt with a message.
    """
    now = now or datetime.now(timezone.utc)
    raw_runner = runner or subprocess.run
    clock = clock or time.monotonic
    deadline = clock() + TOTAL_TIMEOUT

    def bounded_runner(args, **kwargs):
        remaining = deadline - clock()
        if remaining <= 0:
            raise MailError("collection_timeout")
        kwargs["timeout"] = min(COMMAND_TIMEOUT, remaining)
        return raw_runner(args, **kwargs)

    snapshot = {"version": 1, "at": now.isoformat(), "since": (now - timedelta(days=14)).isoformat(),
                "unread_since": (now - timedelta(days=1)).isoformat(), "accounts": []}
    try:
        names = _accounts(accounts, bounded_runner)
    except MailError as exc:
        snapshot["error"] = str(exc)
        return snapshot
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="pulse-mail") as pool:
        snapshot["accounts"] = list(pool.map(lambda account: _scan(account, now, bounded_runner), names))
    return snapshot


def resolve_home(home=None):
    """Resolve the owning scope once, before any account worker starts."""
    if home is None:
        try:
            from hermes_constants import get_hermes_home
        except ImportError:
            home = os.environ.get("HERMES_HOME")
            if not home:
                raise MailError("home_required") from None
        else:
            home = get_hermes_home()
    return Path(os.path.expandvars(str(home))).expanduser().resolve()


def _write_snapshot(home, snapshot):
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".pulse-mail-", suffix=".tmp", dir=home)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(snapshot, stream, ensure_ascii=False, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        path = home / FILE
        os.replace(temporary, path)
        return path
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def _home_lock(home):
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(home / (FILE + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise MailError("collection_locked") from None
        yield
    finally:
        os.close(fd)


def main(argv=None, *, runner=None, now=None):
    parser = argparse.ArgumentParser(description="Read-only, bounded Himalaya snapshot for Conduit Pulse")
    parser.add_argument("--home", type=Path, help="Only write to this Hermes home (default: owning Hermes scope)")
    parser.add_argument("--accounts", nargs="+", help="Only these Himalaya account names (default: discover all)")
    args = parser.parse_args(argv)
    try:
        home = resolve_home(args.home)
        with _home_lock(home):
            snapshot = collect_snapshot(args.accounts, runner=runner, now=now)
            path = _write_snapshot(home, snapshot)
    except MailError as exc:
        print(f"Mail snapshot failed: {exc}", file=sys.stderr)
        return 1
    except OSError:
        print("Mail snapshot failed: snapshot_io_failed", file=sys.stderr)
        return 1
    rows = snapshot["accounts"]
    successful = sum(row["ok"] for row in rows)
    print(f"Mail snapshot accounts={len(rows)} successful={successful} scanned={sum(row['scanned'] for row in rows)} path={path}")
    return 0 if successful else 1


if __name__ == "__main__":
    raise SystemExit(main())
