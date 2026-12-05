"""``im +messages-search`` items -> ``Inbound`` records, plus the intake filter.

The CLI already renders ``content`` to text (mentions substituted by display name, cards flattened
to ``<card ...>``); ``create_time`` is local wall-clock ``YYYY-MM-DD HH:MM``. ``--is-at-me`` also
returns @all messages, so "mentions me" is decided here from ``mentions``.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Any, Optional

_AT_ALL_RE = re.compile(r'<at\s+user_id="all"\s*>.*?</at>', re.IGNORECASE)


@dataclass(frozen=True)
class Inbound:
    message_id: str
    chat_id: str
    chat_type: str  # "p2p" | "group"
    chat_name: str
    sender_id: str
    sender_type: str  # "user" | "app"
    sender_name: str
    tenant_key: str
    text: str
    created_at: float
    thread_id: str
    mentions_me: bool
    at_all: bool
    msg_type: str
    deleted: bool


def flatten(text: str, max_chars: int = 0) -> str:
    """One line of ``text``: whitespace runs collapsed, ``<``/``>`` defused so it cannot open or close
    a block the agent reads; cut to ``max_chars`` (0 = whole)."""
    flat = " ".join(str(text or "").split()).replace("<", "‹").replace(">", "›")
    return flat if not max_chars or len(flat) <= max_chars else flat[:max_chars] + "…"


def speaker_line(at: float, name: str, text: str, *, bot: bool = False) -> str:
    """``[MM-DD HH:MM] name: text``, the one shape every message takes on its way to the agent: a
    turn's own messages and the context shown with them. Only a message's first line starts at the
    margin (the rest are indented) and the name is one line, so no text can forge another speaker's line."""
    stamp = dt.datetime.fromtimestamp(at).strftime("%m-%d %H:%M") if at else "--"
    who = flatten(name, 64) or "unknown"
    body = "\n  ".join(str(text or "").strip().splitlines())
    return f"[{stamp}] {'[bot] ' if bot else ''}{who}: {body}"


def parse_create_time(value: Any) -> float:
    """``"2026-11-20 22:25"`` (local time) or epoch milliseconds -> epoch seconds; 0.0 if unknown."""
    text = str(value or "").strip()
    if text.isdigit():
        return int(text) / 1000.0
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return dt.datetime.strptime(text, fmt).timestamp()
        except ValueError:
            continue
    return 0.0


def to_inbound(item: dict[str, Any], *, my_open_id: str) -> Optional[Inbound]:
    """The text keeps the user's own ``@name``: the agent answers for the user, so which of several
    people a message addresses (``@Bob @user who takes this?``) is part of its meaning."""
    message_id = str(item.get("message_id") or "")
    chat_id = str(item.get("chat_id") or "")
    if not message_id or not chat_id:
        return None
    sender = item.get("sender") or {}
    mentions = item.get("mentions") or []
    content = str(item.get("content") or "")
    mentions_me = any(str(m.get("id") or "") == my_open_id for m in mentions if isinstance(m, dict))
    return Inbound(
        message_id=message_id,
        chat_id=chat_id,
        chat_type=str(item.get("chat_type") or ""),
        chat_name=str(item.get("chat_name") or ""),
        sender_id=str(sender.get("id") or ""),
        sender_type=str(sender.get("sender_type") or ""),
        sender_name=str(sender.get("name") or ""),
        tenant_key=str(sender.get("tenant_key") or ""),
        text=content.strip(),
        created_at=parse_create_time(item.get("create_time")),
        thread_id=str(item.get("thread_id") or ""),
        mentions_me=mentions_me,
        at_all=bool(_AT_ALL_RE.search(content)),
        msg_type=str(item.get("msg_type") or ""),
        deleted=bool(item.get("deleted")),
    )
