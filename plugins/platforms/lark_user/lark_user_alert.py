"""Bot notices when lark_user stops working, and when it works again.

What breaks is the user identity (a lost or expired lark-cli login, a revoked scope), so a notice
never goes out under it: it is sent as lark-cli's BOT (same app, app credentials only, no user
token) to ``alert_chat_id``, or else to the bot's direct chat with the user. An outage is told
once, again every ``REMIND_EVERY`` while it lasts, and its end is told together with the messages
it left unanswered. A fault the gateway merely retries (a network blip at connect) is told only
once it has lasted ``ESCALATE_AFTER``.

The outage record is a file in the profile's plugin data, so the adapter the gateway rebuilds on
every reconnect and ``hermes lark_user check`` (a cron job that needs no gateway) share one record
and one dedupe. Sending is detached and bounded by lark-cli's own timeout: a notice that fails is
logged, never in the way of the adapter going down or of the gateway's reconnect.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from plugins.plugin_storage import plugin_data_dir
from utils import atomic_json_write, read_json_or_empty

from .lark_user_cli import LarkCli, LarkCliError

logger = logging.getLogger(__name__)

REMIND_EVERY = 6 * 3600.0
ESCALATE_AFTER = 3600.0
# Faults retrying alone never heals: told at once even when the gateway keeps retrying them.
_URGENT = frozenset({"auth_required", "config_invalid", "cli_missing", "poll_failing"})
_SEND_TIMEOUT = 30.0
_MISSED_SHOWN = 20
_ACTIONS = {
    "auth_required": "完成登录即可，无需重启 gateway：几分钟内自动恢复，恢复时会再通知。",
    "poll_failing": "插件仍在按退避重试，恢复时会通知；具体错误见 gateway 日志（搜索 lark_user）。",
}
_SENDING: set[asyncio.Task] = set()  # strong refs: a notice outlives the adapter that raised it


@dataclass(frozen=True)
class Missed:
    """A message the outage left unanswered, as the recovery notice lists it (never its text)."""
    created_at: float
    sender: str
    where: str  # 私聊 | 群「name」


@dataclass(frozen=True)
class Target:
    """Where notices go. Read from ``platforms.lark_user`` without validating anything else: a
    configuration the adapter refuses is itself something to tell."""
    cli_bin: str = "lark-cli"
    cli_profile: str = ""
    chat_id: str = ""

    @classmethod
    def from_extra(cls, extra: Mapping[str, Any]) -> Target:
        return cls(str(extra.get("cli_bin") or "lark-cli"), str(extra.get("lark_cli_profile") or ""),
                   str(extra.get("alert_chat_id") or "").strip())


def _clock(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).strftime("%m-%d %H:%M")


def _span(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    days, rest = divmod(minutes, 1440)
    hours, minutes = divmod(rest, 60)
    parts = [f"{days} 天" if days else "", f"{hours} 小时" if hours else "", f"{minutes:02d} 分" if days or hours else f"{minutes} 分"]
    return " ".join(p for p in parts if p)


class Outage:
    """The open outage of one profile (``alert.json`` in its plugin data), if any."""

    def __init__(self, path: Path):
        self.path = path

    @classmethod
    def for_profile(cls) -> Outage:
        """Resolve the file in the calling profile's scope (connect, the CLI) and keep the instance:
        a poll task or a deferred callback may run without that scope bound."""
        return cls(plugin_data_dir("lark_user") / "alert.json")

    def current(self) -> dict[str, Any]:
        return read_json_or_empty(self.path)

    def report(self, code: str, message: str, *, retryable: bool, now: Optional[float] = None) -> Optional[str]:
        """Record that ``code`` is happening; the notice to send now, or None (told already, or a
        retryable fault too young to tell)."""
        now = time.time() if now is None else now
        record = self.current() or {"since": now, "told_code": "", "told_at": 0.0}
        record.update(code=code, message=message, retryable=retryable)
        if record["told_code"] == code:
            due = now - float(record["told_at"]) >= REMIND_EVERY
            title = f"🔴 lark_user 仍未恢复（{code}，已持续 {_span(now - float(record['since']))}）"
        else:
            due = code in _URGENT or not retryable or now - float(record["since"]) >= ESCALATE_AFTER
            title = f"🔴 lark_user 已停止工作（{code}）"
        if due:
            record.update(told_code=code, told_at=now)
        atomic_json_write(self.path, record)
        return _fault_notice(title, record) if due else None

    def resolve(self, *, missed: Sequence[Missed] = (), active: Optional[bool] = True,
                now: Optional[float] = None) -> Optional[str]:
        """Close the outage; the notice to send, or None when nobody was told and nothing was
        missed. ``active``: auto-reply runs again; False: it is off, so nothing polls and nothing is
        known missed; None: unknown here (``hermes lark_user check`` only sees the login)."""
        now = time.time() if now is None else now
        record = self.current()
        if record:
            self.path.unlink(missing_ok=True)
        if not record.get("told_at") and not missed:
            return None
        if record.get("told_at"):
            title = f"🟢 lark_user 已恢复（{record.get('code')}，停摆 {_span(now - float(record['since']))}）"
        else:
            title = "🟢 lark_user 恢复轮询后，发现停摆期间漏处理的消息"
        return _recovery_notice(title, missed, active=active)


def _fault_notice(title: str, record: Mapping[str, Any]) -> str:
    code = str(record["code"])
    action = _ACTIONS.get(code) or ("gateway 会自动重试，恢复时会通知。" if record.get("retryable")
                                    else "修正后执行 `hermes gateway restart`。")
    return "\n".join([
        title,
        f"原因：{record['message']}",
        f"开始：{_clock(float(record['since']))}",
        "影响：私聊新消息和群内 @你 的消息不会被处理；恢复时已超过 max_message_age（默认 10 分钟）的消息不会补答，"
        "会列在恢复通知里。",
        f"处理：{action}",
    ])


def _recovery_notice(title: str, missed: Sequence[Missed], *, active: Optional[bool]) -> str:
    lines = [title]
    if active is None:
        lines.append("定时检查发现 lark-cli 的用户登录已恢复。运行中的 gateway 会自动重连；之后若发现漏处理的消息，会另行通知。")
    elif not active:
        lines.append("自动回复当前是关闭的，发送 /lark-user start 开启。")
    elif missed:
        lines.append(f"停摆期间未处理的消息 {len(missed)} 条，没有自动回复，请自行判断是否跟进：")
        ordered = sorted(missed, key=lambda m: m.created_at)
        lines += [f"• {_clock(m.created_at)} {m.sender} · {m.where}" for m in ordered[:_MISSED_SHOWN]]
        if len(ordered) > _MISSED_SHOWN:
            lines.append(f"另有 {len(ordered) - _MISSED_SHOWN} 条未列出。")
    else:
        lines.append("停摆期间没有漏处理的消息。")
    return "\n".join(lines)


async def _logged_in_user(cli: LarkCli, env: Optional[dict[str, str]]) -> str:
    status = await cli.auth_status(env=env)
    return str(((status.get("identities") or {}).get("user") or {}).get("openId") or "")


async def deliver(target: Target, text: str, *, user_open_id: str = "",
                  env: Optional[dict[str, str]] = None) -> bool:
    """Send ``text`` as the bot now; False (logged) when it could not be sent."""
    cli = LarkCli(target.cli_bin, profile=target.cli_profile, timeout=_SEND_TIMEOUT)
    # The first line is the fault code and how long it lasted; the body can name senders.
    headline = text.split("\n", 1)[0]
    try:
        user = "" if target.chat_id else (user_open_id or await _logged_in_user(cli, env))
        if not (target.chat_id or user):
            logger.warning("lark_user: no alert_chat_id and no known user to notify; alert not sent: %s", headline)
            logger.debug("lark_user: unsent alert:\n%s", text)
            return False
        where = ["--chat-id", target.chat_id] if target.chat_id else ["--user-id", user]
        await cli.call(["im", "+messages-send", "--as", "bot", *where, "--text", "-"], stdin=text, env=env)
    except LarkCliError as exc:
        logger.warning("lark_user: alert could not be sent as the bot (%s: %s): %s", exc.kind, exc, headline)
        logger.debug("lark_user: unsent alert:\n%s", text)
        return False
    logger.info("lark_user: alert sent as the bot: %s", headline)
    return True


def post(target: Target, text: Optional[str], *, user_open_id: str = "") -> None:
    """Send ``text`` (None: nothing) in the background, detached from the caller's task."""
    if not text:
        return
    task = asyncio.get_running_loop().create_task(deliver(target, text, user_open_id=user_open_id))
    _SENDING.add(task)
    task.add_done_callback(_SENDING.discard)
