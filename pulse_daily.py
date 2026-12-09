"""Deterministic daily source cards requested by the user, not model picks.

The normal report still decides which emails warrant action. These two
small screen-only cards guarantee that the daily Nyx result and unread
coverage are visible even on a day with nothing actionable. A conservative
review queue also preserves explicit mail action notices without relying on
model availability. The store's transactional attempt marks deduplicate
source dates and review message IDs across processes and ticks.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any

from . import pulse_mail as mail
from . import pulse_nyx as nyx
from . import pulse_store as store

MARK = "daily_source_cards"
# The dream's own words on the card: enough to read it there, not the whole
# night (the report's section keeps its longer clip).
DR_DREAM_CLIP = 300


def _load(home: Path, name: str) -> dict:
    try:
        data = json.loads((Path(home) / name).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _fresh(value: Any, zone: tzinfo, now: float, age: float) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(value))
        if at.tzinfo is not None and -300 <= now - at.timestamp() <= age:
            return at.astimezone(zone)
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _number(data: dict, key: str) -> str:
    value = data.get(key)
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else "未知"


def _added(dream: dict, stats: dict) -> str:
    """Memories added in the night: the stat when it's there, else read back
    from the dream's own line ("一夜新增 38 条记忆"), never "未知" over a
    number the file states in words."""
    value = stats.get("added_24h")
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    match = re.search(r"新增\s*(\d+)\s*条", str(dream.get("dream") or ""))
    return match.group(1) if match else "未知"


def _body(dream: dict) -> str:
    """The night, as Nyx wrote it, without the opening line that repeats the
    card's numbers."""
    text = " ".join(str(dream.get("dream") or "").split())
    if not text:
        text = " ".join(str(dream.get("summary") or "").split())
    text = re.sub(r"^🌙\s*梦境[^；;]*[；;]\s*", "", text)
    return text if len(text) <= DR_DREAM_CLIP else text[:DR_DREAM_CLIP - 1] + "…"


def _nyx(home: Path, zone: tzinfo, now: float) -> tuple[str, str, str] | None:
    data = _load(home, nyx.FILE)
    dream = data.get("dream")
    if not isinstance(dream, dict):
        return None
    at = _fresh(dream.get("at"), zone, now, nyx.FRESH_S)
    if at is None:
        return None
    stats = dream.get("stats")
    if not isinstance(stats, dict):
        stats = {}
    news = (f"{at:%m-%d %H:%M} 的梦境：新增 {_added(dream, stats)} 条记忆，"
            f"提出 {_number(stats, 'proposals')} 条整合提案，实际应用 {_number(stats, 'applied')} 条。")
    if stats.get("applied") == 0:
        news += "提案尚未应用。"
    if dream.get("wrote_back") is True:
        news += "梦境摘要已写回记忆。"
    elif dream.get("wrote_back") is False:
        news += "摘要未写回记忆。"
    body = _body(dream)
    if body:
        news += f"梦境：{body}"
    health = data.get("health")
    if not isinstance(health, dict):
        health = {}
    check = _fresh(health.get("at"), zone, now, nyx.FRESH_S)
    alerts = [a for a in health.get("alerts", []) if isinstance(a, dict)] if isinstance(health.get("alerts"), list) else []
    if check is None:
        news += "巡检结果缺失或已过期。"
    elif alerts:
        names = {"secrets": "疑似明文凭证记录", "entity_index": "实体索引", "fts_index": "全文索引"}
        keys = [names.get(str(a.get("key")), "其他检查项") for a in alerts[:4]]
        news += f"{check:%H:%M} 巡检仍有 {len(alerts)} 项告警：{'、'.join(keys)}。"
    elif health.get("ok") is True:
        news += f"{check:%H:%M} 巡检正常。"
    else:
        news += f"{check:%H:%M} 巡检未通过，详情待核实。"
    return f"nyx:{at.date()}", f"Nyx 每日摘要 · {at:%m-%d}", news


def _mail(home: Path, zone: tzinfo, now: float) -> tuple[str, str, str] | None:
    data = _load(home, mail.FILE)
    at = _fresh(data.get("at"), zone, now, 8 * 3600)
    accounts = data.get("accounts")
    if at is None or not isinstance(accounts, list) or not accounts:
        return None
    parts = []
    for account in accounts[:10]:
        if not isinstance(account, dict):
            continue
        name = " ".join(str(account.get("name") or "未知账户").split())[:40]
        if account.get("ok") is not True:
            parts.append(f"{name}：读取失败")
            continue
        coverage = "元数据完整" if account.get("complete") else "范围受限"
        parts.append(f"{name}：最近24小时未读 {_number(account, 'unread_recent')} 封，"
                     f"扫描 {_number(account, 'scanned')} 封（{coverage}）")
    if not parts:
        return None
    news = f"截至 {at:%m-%d %H:%M}；最近14天收件箱：" + "；".join(parts) + "。"
    news += "未读不等于待办；需要回复、付款或确认期限的邮件由日间报告筛选，正文与附件覆盖有限。"
    return f"mail:{at.date()}", f"每日邮件概览 · {at:%m-%d}", news


def _reviews(home: Path, zone: tzinfo, now: float) -> list[tuple[str, str, str]]:
    """A conservative review queue, not a claim that the mail is unfinished.

    Explicit action language survives a model outage or the generic pick
    router's rejection of date-less plain cards. Every message appears once.
    """
    data = _load(home, mail.FILE)
    if _fresh(data.get("at"), zone, now, 8 * 3600) is None:
        return []
    accounts = data.get("accounts")
    if not isinstance(accounts, list):
        return []
    action = re.compile(r"mogelijk moet u actie|action required|please (?:reply|review|send|confirm)|"
                        r"payment (?:is )?due|reactie (?:nodig|gevraagd)|请(?:回复|确认|补充)|需要.{0,4}(?:处理|回复)", re.I)
    resolved = re.compile(r"no action (?:is )?required|geen actie (?:nodig|vereist)|"
                          r"already (?:paid|replied|confirmed|supplied|provided)|"
                          r"hartelijk dank voor uw bezwaar|succesvol afgerond|已(?:付款|办结|处理完成)", re.I)
    candidates = []
    for account in accounts:
        if not isinstance(account, dict) or account.get("ok") is not True:
            continue
        messages = account.get("messages")
        for message in messages if isinstance(messages, list) else []:
            if not isinstance(message, dict) or message.get("body_status") != "read":
                continue
            priority = message.get("priority")
            if not isinstance(priority, int) or priority < 80:
                continue
            excerpt = str(message.get("excerpt") or "")
            context = str(message.get("context") or "")
            if not action.search(excerpt) or resolved.search(excerpt + " " + context):
                continue
            at = _fresh(message.get("at"), zone, now, 14 * 86400)
            if at is not None:
                candidates.append((priority, at, account, message))
    out = []
    for _, at, account, message in sorted(candidates, key=lambda row: (row[0], row[1]), reverse=True)[:4]:
        name = mail._clip(account.get("name"), 40)
        identifier = mail._clip(message.get("id"), 40)
        subject = mail._clip(message.get("subject"), 180)
        news = (f"待核实邮件：{subject}（{name}/INBOX/{identifier}，{at:%m-%d}）。"
                f"原文摘录：{mail._clip(message.get('excerpt'), 260)} "
                "邮件提到可能需要采取行动；不代表尚未办理，具体事项、期限和附件仍须核实。")
        out.append((f"mail-review:{name}:{identifier}", "邮件待核实", news))
    return out


def publish(home: Path, pulse_store: store.PulseStore, zone: tzinfo, now: float) -> list[int]:
    """Publish each source once per date, at/after the configured brief time.

    No model calls, push notifications, message sends or mailbox writes.
    A dismissed card is not recreated by the next tick.
    """
    if not pulse_store.get("enabled"):
        return []
    if datetime.fromtimestamp(now, zone).strftime("%H:%M") < (pulse_store.get("brief_time") or "07:00"):
        return []
    ids = []
    results = [_nyx(home, zone, now), _mail(home, zone, now), *_reviews(home, zone, now)]
    for result in results:
        if result is None:
            continue
        key, title, news = result
        review = key.startswith("mail-review:")
        row = {"kind": store.NOTICED, "item_id": None, "level": "screen", "title": title,
               "news": news, "why": "按你的要求固定展示的只读证据；待核实不等于尚未办理，也不是模型推测。",
               "topic": "follow-up" if review else "fact",
               "subject": key if review else f"daily-source:{key}", "created_at": now}
        if review:
            row["look"] = json.dumps({"shape": "plain", "line": title, "detail": news, "facts": {},
                                      "actions": [{"does": "ask", "label": "核实邮件",
                                                   "say": f"只读核实这封邮件及相关上下文，不改已读状态、不发信：{news}"}]},
                                     ensure_ascii=False)
        mark = "mail_review_cards" if review else MARK
        ids.extend(pulse_store.add_cards([row], attempt=key, marks=(mark,), keep=2000 if review else 90, now=now))
    return ids
