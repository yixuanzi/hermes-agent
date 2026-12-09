"""How each poll source is doing: ``/lark-user status`` lines and the failing-source alarm.

A poll that fails is retried forever with backoff (``lark_user_poll``). Once a source has gone
``FAILING_AFTER`` without a single success (and failed at least ``_FAILING_MIN`` times) it is
*failing*: the adapter tells the user through the bot (``lark_user_alert``) and status shows it red
until a poll succeeds again. A login the CLI rejects never gets here: it parks the adapter at once.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

FAILING_AFTER = 3600.0
_FAILING_MIN = 3


def _clock(epoch: float, now: float) -> str:
    same_day = time.localtime(epoch)[:3] == time.localtime(now)[:3]
    return time.strftime("%H:%M:%S" if same_day else "%m-%d %H:%M", time.localtime(epoch))


@dataclass
class SourceHealth:
    last_ok: float = 0.0
    failures: int = 0           # since the last success
    failing_since: float = 0.0  # first failure since the last success
    last_error: str = ""
    next_poll: float = 0.0
    paused: bool = False        # outside poll.active_hours
    failing: bool = False

    def succeeded(self, now: float) -> bool:
        """Record a successful poll; True when it ends a failing spell."""
        was = self.failing
        self.last_ok, self.failures, self.failing_since, self.last_error, self.failing = now, 0, 0.0, "", False
        return was

    def failed(self, error: str, now: float) -> bool:
        """Record a failed poll; True when this failure makes the source failing."""
        if not self.failures:
            self.failing_since = now
        self.failures += 1
        self.last_error = error
        if not self.failing and self.failures >= _FAILING_MIN and now - self.failing_since >= FAILING_AFTER:
            self.failing = True
            return True
        return False

    def level(self, now: float, stale_after: float) -> str:
        """``red`` failing, ``yellow`` failed lately or quiet for too long, ``paused``, ``waiting``
        (no poll yet), else ``green``."""
        if self.failing:
            return "red"
        if self.paused:
            return "paused"
        if self.failures or (self.last_ok and now - self.last_ok > stale_after):
            return "yellow"
        return "green" if self.last_ok else "waiting"

    def describe(self, source: str, now: float, stale_after: float) -> str:
        level = self.level(now, stale_after)
        icon = {"red": "🔴", "yellow": "🟡", "green": "🟢", "paused": "⏸", "waiting": "⏳"}[level]
        parts = [f"最近成功 {_clock(self.last_ok, now)}" if self.last_ok else "还没有成功过"]
        if self.failures:
            parts.append(f"自 {_clock(self.failing_since, now)} 起连续失败 {self.failures} 次（{self.last_error}）")
        if self.paused:
            parts.append(f"不在 poll.active_hours 内，{_clock(self.next_poll, now)} 再查")
        elif self.next_poll > now:
            parts.append(f"下次{'重试' if self.failures else '轮询'} {_clock(self.next_poll, now)}")
        return f"  • {source}：{icon} " + "，".join(parts)


def overall(healths: dict[str, SourceHealth], now: float, stale_after: float) -> Optional[str]:
    """The worst level among the sources, or None when there are none."""
    levels = {h.level(now, stale_after) for h in healths.values()}
    for level in ("red", "yellow", "waiting", "paused", "green"):
        if level in levels:
            return level
    return None
