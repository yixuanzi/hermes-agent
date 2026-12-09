"""lark_user: an outage is noticed, told through the bot, and ends on its own.

Regression for the 2026-12-08 outage: lark-cli lost the user login, wrote its ``token_missing``
envelope to stderr (stdout empty, exit 3), the plugin read only stdout and retried an anonymous
"api" failure for 18 hours while ``/lark-user status`` said running. Same fake ``lark-cli`` as
``test_lark_user`` (errors go to stderr like the real one).
"""

from __future__ import annotations

import asyncio
import json
import sys

import pytest

from tests.gateway.test_lark_user import FakeLark, make_adapter, msg, opened
from tests.waiting import async_wait_until

TOKEN_MISSING = {"type": "authentication", "subtype": "token_missing", "message": "need_user_authorization"}
DM_ONLY = {"poll": {"sources": {"mention": {"enabled": False}}}}


@pytest.fixture
def lark(tmp_path, monkeypatch):
    return FakeLark(tmp_path, monkeypatch)


@pytest.fixture(autouse=True)
def _no_resume(monkeypatch):
    from plugins.platforms.lark_user import lark_user_control
    monkeypatch.setattr(lark_user_control, "_RESUME", {})


@pytest.fixture
def notices(monkeypatch):
    """Notice texts as the bot would send them (the real send is covered by the fake-CLI tests)."""
    from plugins.platforms.lark_user import lark_user_alert
    sent: list[str] = []

    async def record(target, text, **kwargs):
        sent.append(text)
        return True

    monkeypatch.setattr(lark_user_alert, "deliver", record)
    return sent


@pytest.fixture
def fast_polls(monkeypatch):
    from plugins.platforms.lark_user.lark_user_poll import PollSchedule
    monkeypatch.setattr(PollSchedule, "next_delay", lambda self: 0.05)


async def _settle():
    """Wait for the notices still being sent in the background."""
    from plugins.platforms.lark_user import lark_user_alert
    await asyncio.gather(*list(lark_user_alert._SENDING))


async def _started(lark, **extra):
    adapter, events = make_adapter(lark, **DM_ONLY, **extra)
    assert await adapter.connect()
    await adapter.start_auto_reply()
    await async_wait_until(lambda: not adapter._reprime, what="first poll takes history in")
    return adapter, events


# ── the CLI's error envelope ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_an_error_printed_on_stderr_keeps_its_kind():
    from plugins.platforms.lark_user.lark_user_cli import LarkCli, LarkCliError
    envelope = json.dumps({"ok": False, "identity": "user", "error": TOKEN_MISSING}, indent=2)

    async def runner(argv, stdin, timeout, env, cwd):
        return 3, b"", f"lark-cli: refreshing token\n{envelope}\n".encode()

    with pytest.raises(LarkCliError) as caught:
        await LarkCli(sys.executable, runner=runner).search(chat_type="p2p", start="2026-12-08T22:00:00+08:00")
    assert caught.value.kind == "auth" and "token_missing" in str(caught.value)

    async def crashed(argv, stdin, timeout, env, cwd):
        return 1, b"", b"panic: keychain unavailable\n"

    with pytest.raises(LarkCliError) as caught:
        await LarkCli(sys.executable, runner=crashed).user_info()
    assert caught.value.kind == "api" and "keychain unavailable" in str(caught.value)


@pytest.mark.asyncio
async def test_a_lost_login_parks_the_adapter_and_the_bot_tells_the_user(lark):
    adapter, _ = await opened(lark)
    adapter._running = True
    lark.write(fail={"search": TOKEN_MISSING})
    await adapter._source_loop("dm")  # returns instead of retrying forever
    await _settle()
    assert adapter.fatal_error_code == "auth_required" and adapter.fatal_error_retryable  # a login heals it
    assert lark.sends() == []  # nothing under the user's name
    (alert,) = lark.alerts()
    assert alert["args"][alert["args"].index("--user-id") + 1] == "ou_me"  # the bot's chat with the user
    assert "auth_required" in alert["stdin"] and "lark-cli auth login" in alert["stdin"]


@pytest.mark.asyncio
async def test_a_failure_at_connect_reaches_alert_chat_id_or_the_logged_in_user(lark):
    broken, _ = make_adapter(lark, reply={"prefix": " "}, alert_chat_id="oc_alerts")
    assert not await broken.connect()
    await _settle()
    (alert,) = lark.alerts()
    assert alert["args"][alert["args"].index("--chat-id") + 1] == "oc_alerts"
    assert "config_invalid" in alert["stdin"] and "hermes gateway restart" in alert["stdin"]

    lark.write(calls=[], fail={"user_info": TOKEN_MISSING})
    logged_out, _ = make_adapter(lark)
    assert not await logged_out.connect()
    await _settle()
    (alert,) = lark.alerts()  # who the user is comes from lark-cli's own auth status
    assert alert["args"][alert["args"].index("--user-id") + 1] == "ou_me" and "auth_required" in alert["stdin"]


# ── the outage record ───────────────────────────────────────────────────────

def test_an_outage_is_told_once_reminded_and_closed_with_what_it_missed(tmp_path):
    from plugins.platforms.lark_user.lark_user_alert import REMIND_EVERY, Missed, Outage
    outage, t0 = Outage(tmp_path / "alert.json"), 1_800_000_000.0
    first = outage.report("auth_required", "token gone", retryable=True, now=t0)
    assert "已停止工作（auth_required）" in first and "token gone" in first and "无需重启" in first
    assert outage.report("auth_required", "token gone", retryable=True, now=t0 + 3600) is None
    assert "仍未恢复" in outage.report("auth_required", "token gone", retryable=True, now=t0 + REMIND_EVERY + 1)

    done = outage.resolve(missed=[Missed(t0 + 120, "Larson", "私聊"), Missed(t0 + 60, "Yulsa", "群「core」")],
                          now=t0 + 18 * 3600 + 9 * 60)
    assert "已恢复（auth_required，停摆 18 小时 09 分）" in done
    assert done.index("Yulsa · 群「core」") < done.index("Larson · 私聊")  # oldest first
    assert outage.resolve(now=t0 + 20 * 3600) is None  # closed


def test_a_fault_the_gateway_retries_is_told_only_once_it_lasts(tmp_path):
    from plugins.platforms.lark_user.lark_user_alert import ESCALATE_AFTER, Outage
    outage, t0 = Outage(tmp_path / "alert.json"), 1_800_000_000.0
    assert outage.report("cli_error", "network down", retryable=True, now=t0) is None
    assert outage.resolve(now=t0 + 300) is None  # a blip nobody heard of ends silently
    assert outage.report("cli_error", "network down", retryable=True, now=t0 + 600) is None
    assert "cli_error" in outage.report("cli_error", "still down", retryable=True, now=t0 + 600 + ESCALATE_AFTER)


# ── the gateway reconnects; nothing needs a restart ─────────────────────────

@pytest.mark.asyncio
async def test_logging_in_again_is_all_it_takes(lark, notices, fast_polls):
    first, _ = await _started(lark)
    lark.write(fail={"search": TOKEN_MISSING})
    await async_wait_until(lambda: first.fatal_error_code == "auth_required", what="the lost login parks it")
    await async_wait_until(lambda: len(notices) == 1, what="the bot tells the user")
    await first.disconnect()  # what the gateway does before it queues the reconnect

    lark.write(fail={"user_info": TOKEN_MISSING})
    retry, _ = make_adapter(lark, **DM_ONLY)
    assert not await retry.connect() and retry.fatal_error_retryable  # the gateway keeps retrying
    await retry.disconnect()
    assert len(notices) == 1  # the same outage is not told twice

    late = msg("om_late", age=3600, sender_name="Alice")
    lark.write(fail={}, search_p2p=[late, msg("om_stranger", sender="ou_x", sender_name="Stranger", age=3600),
                                    msg("om_fresh", sender="ou_bob", sender_name="Bob")])
    back, events = make_adapter(lark, **DM_ONLY)
    assert await back.connect()
    try:
        assert back._active  # resumed: no /lark-user start, no gateway restart
        await async_wait_until(lambda: len(notices) == 2, what="the recovery notice")
        assert [e.message_id for e in events] == ["om_fresh"]  # still fresh: answered
        recovered = notices[1]
        assert "已恢复（auth_required" in recovered and "Alice · 私聊" in recovered
        assert "Stranger" not in recovered  # never answerable, so never missed
    finally:
        await back.disconnect()


@pytest.mark.asyncio
async def test_the_gateway_queues_a_lost_login_and_its_reconnect_resumes(lark, monkeypatch):
    """Through the runner's own adapter factory, fatal handler and reconnect pass."""
    import importlib
    import time
    from unittest.mock import AsyncMock, MagicMock, patch

    from gateway.config import Platform, PlatformConfig
    from gateway.platform_registry import platform_registry
    from hermes_cli.plugins import discover_plugins
    from tests.gateway.test_platform_reconnect import _make_runner

    discover_plugins()
    monkeypatch.setattr(platform_registry.get("lark_user"), "check_fn", lambda: True)
    platform = Platform("lark_user")
    runner = _make_runner()
    runner.stop = AsyncMock()
    runner._sync_voice_mode_state_to_adapter = MagicMock()
    runner.config.platforms[platform] = PlatformConfig.from_dict({
        "enabled": True, "cli_bin": str(lark.bin), "text_batch_delay_seconds": 0, **DM_ONLY})
    first = runner._create_adapter(platform, runner.config.platforms[platform])
    # The gateway loads the plugin under its own package name: patch that copy's module state.
    package = type(first).__module__.rpartition(".")[0]
    monkeypatch.setattr(importlib.import_module(f"{package}.lark_user_control"), "_RESUME", {})
    monkeypatch.setattr(importlib.import_module(f"{package}.lark_user_poll").PollSchedule, "next_delay",
                        lambda self: 0.05)
    notices: list[str] = []

    async def record(target, text, **kwargs):
        notices.append(text)
        return True

    monkeypatch.setattr(importlib.import_module(f"{package}.lark_user_alert"), "deliver", record)
    assert await first.connect()
    await first.start_auto_reply()
    await async_wait_until(lambda: not first._reprime, what="first poll takes history in")
    runner.adapters[platform] = first
    first.set_fatal_error_handler(runner._handle_adapter_fatal_error)

    with patch.object(runner, "_ensure_reconnect_watcher_running"):  # this test is the watcher
        lark.write(fail={"search": TOKEN_MISSING})
        await async_wait_until(lambda: platform in runner._failed_platforms and platform not in runner.adapters,
                               what="the lost login is queued for reconnect, not parked for a restart")
        runner.stop.assert_not_called()
        assert notices and "auth_required" in notices[0]

        lark.write(fail={})
        runner._failed_platforms[platform]["next_retry"] = 0.0
        with patch("gateway.run.build_channel_directory", create=True):
            await runner._reconnect_failed_platform(platform, time.monotonic())
    back = runner.adapters[platform]
    try:
        assert back is not first and back._active  # carried on: no restart, no /lark-user start
        await async_wait_until(lambda: len(notices) == 2, what="the recovery notice")
        assert "已恢复（auth_required" in notices[1]
    finally:
        await back.disconnect()


@pytest.mark.asyncio
async def test_a_gateway_start_after_an_outage_stays_off_and_says_so(lark, notices):
    from plugins.platforms.lark_user.lark_user_alert import Outage
    Outage.for_profile().report("auth_required", "token gone", retryable=True)  # left by the last process

    fresh, _ = make_adapter(lark)
    assert await fresh.connect()
    try:
        assert not fresh._active
        await async_wait_until(lambda: len(notices) == 1, what="the recovery notice")
        assert "已恢复（auth_required" in notices[0] and "/lark-user start" in notices[0]
        assert not Outage.for_profile().current()
    finally:
        await fresh.disconnect()


def test_a_fault_resumes_auto_reply_only_for_the_account_that_had_it_on():
    from plugins.platforms.lark_user.lark_user_control import remember_resume, take_resume
    remember_resume("work", "ou_a")
    assert not take_resume("work", "ou_b")  # someone else logged in: OFF, like a gateway start
    remember_resume("work", "ou_a")
    assert not take_resume("home", "ou_a")
    assert take_resume("work", "ou_a") and not take_resume("work", "ou_a")


# ── a source that keeps failing ─────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_source_failing_for_an_hour_turns_red_and_is_told_once(lark, notices, fast_polls, monkeypatch):
    from plugins.platforms.lark_user import lark_user_health
    monkeypatch.setattr(lark_user_health, "FAILING_AFTER", 0.0)
    adapter, _ = await _started(lark)
    try:
        assert "🟢 运行中" in adapter.auto_reply_status()
        lark.write(fail={"search": {"type": "api", "message": "server busy"}})
        await async_wait_until(lambda: adapter._health["dm"].failures >= 1, what="a failed poll")
        await async_wait_until(lambda: len(notices) == 1, what="the failing-source alarm")
        assert "poll_failing" in notices[0] and "server busy" in notices[0]
        await async_wait_until(lambda: adapter._health["dm"].failures >= 6, what="more failures")
        status = adapter.auto_reply_status()
        assert "🔴" in status and "连续失败" in status and "server busy" in status and "未恢复的故障：poll_failing" in status
        assert len(notices) == 1

        lark.write(fail={})
        await async_wait_until(lambda: len(notices) == 2, what="the recovery notice")
        assert "已恢复（poll_failing" in notices[1]
        assert "🟢 运行中" in adapter.auto_reply_status() and "未恢复的故障" not in adapter.auto_reply_status()
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_status_shows_a_failing_poll_before_it_turns_into_an_outage(lark, notices, fast_polls):
    adapter, _ = await _started(lark)
    try:
        lark.write(fail={"search": {"type": "api", "message": "server busy"}})
        await async_wait_until(lambda: adapter._health["dm"].failures >= 1, what="a failed poll")
        status = adapter.auto_reply_status()
        assert "🟡 运行中，但轮询有异常" in status and "• dm：🟡" in status and "server busy" in status
        assert notices == []  # an hour short of an outage
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_the_two_sources_never_search_at_the_same_time(lark):
    adapter, _ = await opened(lark)
    inflight = peak = 0

    async def runner(argv, stdin, timeout, env, cwd):
        nonlocal inflight, peak
        inflight += 1
        peak = max(peak, inflight)
        for _ in range(3):
            await asyncio.sleep(0)  # let the other source's poll run
        inflight -= 1
        return 0, b'{"ok": true, "data": {"messages": []}}', b""

    adapter._cli._runner = runner
    await asyncio.gather(adapter.poll_once("dm"), adapter.poll_once("mention"))
    assert peak == 1


# ── hermes lark_user check (cron, no gateway) ───────────────────────────────

@pytest.mark.asyncio
async def test_the_cron_check_tells_a_lost_login_once_and_its_return(lark):
    from plugins.platforms.lark_user.lark_user_check import check
    extra = {"cli_bin": str(lark.bin), "alert_chat_id": "oc_alerts"}
    assert await check(extra) == 0 and lark.alerts() == []

    lark.write(user_status="missing")
    assert await check(extra) == 1
    assert await check(extra) == 1  # told already
    lark.write(user_status="ready")
    assert await check(extra) == 0
    texts = [a["stdin"] for a in lark.alerts()]
    assert len(texts) == 2 and "auth_required" in texts[0] and "已恢复" in texts[1]


@pytest.mark.asyncio
async def test_the_cron_check_and_the_gateway_share_one_outage(lark):
    from plugins.platforms.lark_user.lark_user_check import check
    adapter, _ = await opened(lark)
    adapter._running = True
    lark.write(fail={"search": TOKEN_MISSING}, user_status="missing")
    await adapter._source_loop("dm")
    await _settle()
    assert len(lark.alerts()) == 1
    assert await check({"cli_bin": str(lark.bin)}) == 1
    assert len(lark.alerts()) == 1  # the gateway already told this outage
