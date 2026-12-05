"""The standing prompt every lark_user turn carries, and the ``<silent>`` answer it allows.

Not every message that reaches the user needs an answer from their assistant (two colleagues
deciding something between themselves, a decision only the user can take). The prompt lets the
agent say so instead of replying::

    <silent>{"reason": "...", "action": "no_reply"}</silent>

``no_reply_reason`` reads that answer back: auto delivery sends nothing, review mode shows the
reason on a draft that can only be revised.
"""

from __future__ import annotations

import json
import re
from typing import Optional

DEFAULT_INSTRUCTIONS = (
    "代表主人自动处理回复消息。如果是无需回复的消息，仅返回如下结构：\n"
    '<silent>{"reason": "[一句话说明不回复原因]", "action": "no_reply"}</silent>'
)

_BLOCK_RE = re.compile(r"<silent>(.*?)</silent>", re.DOTALL | re.IGNORECASE)
_FIELD_RE = r'"{}"\s*:\s*"((?:[^"\\]|\\.)*)"'


# Who the user is in a turn's "[MM-DD HH:MM] name: text" lines: their own hand-typed messages ride along.
_OWNER_NOTE = "消息逐条写成“[月-日 时:分] 发送者: 内容”；发送者是 {owner} 的，是主人本人已经发出的消息。"


def turn_instructions(instructions: str, owner: str = "") -> str:
    """The system-prompt text of a chat's turns: the standing prompt (naming the user ``owner``), then
    the chat's own ``instructions``. Fixed per chat, so a conversation's cached prefix holds."""
    standing = DEFAULT_INSTRUCTIONS + (f"\n{_OWNER_NOTE.format(owner=owner)}" if owner else "")
    return "\n\n".join(part for part in (standing, instructions) if part)


def no_reply_reason(text: str) -> Optional[str]:
    """The reason of a ``<silent>`` answer whose action is ``no_reply`` ("" when it gives none);
    None for anything else, which is a reply."""
    match = _BLOCK_RE.search(text or "")
    if not match:
        return None
    body = match.group(1).strip()
    try:
        fields = json.loads(body)
    except ValueError:
        fields = None
    if not isinstance(fields, dict):  # model-written JSON is not always valid: read the two fields directly
        fields = {key: found.group(1) for key in ("action", "reason")
                  if (found := re.search(_FIELD_RE.format(key), body))}
    if str(fields.get("action") or "").strip().lower() != "no_reply":
        return None
    return str(fields.get("reason") or "").strip()
