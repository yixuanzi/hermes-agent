"""``hermes lark_user check``: is lark-cli's user login still there? Runs outside the gateway, for cron.

The adapter notices a lost login only while the gateway runs and polls. This check reads lark-cli's
local auth state (no network) for the profile's ``platforms.lark_user`` and, when the user identity
is not ``ready``, has the bot tell the user as the adapter would: same outage record
(``lark_user_alert``), so the two never tell one outage twice. When the login is back, it closes an
``auth_required`` outage nothing else has closed yet. Exit status: 0 ready, 1 not ready, 2 lark-cli
could not be asked.

    */30 * * * *  HERMES_HOME=/home/<user>/.hermes  hermes lark_user check
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from typing import Any, Mapping

from hermes_constants import display_hermes_home, get_hermes_home

from . import lark_user_alert as alerts
from .lark_user_cli import LarkCli, LarkCliError


def register_cli(parser: argparse.ArgumentParser) -> None:
    subs = parser.add_subparsers(dest="lark_user_command", required=False)
    subs.add_parser("check", help="Check lark-cli's user login; when it is gone, tell the user through the bot "
                                  "(meant for cron: */30 * * * * hermes lark_user check)")
    parser.set_defaults(func=dispatch)


def dispatch(args: argparse.Namespace) -> int:
    if getattr(args, "lark_user_command", None) != "check":
        print("usage: hermes lark_user check", file=sys.stderr)
        return 2
    from gateway.config import PlatformConfig
    from hermes_cli.config import load_config_readonly
    raw = (load_config_readonly().get("platforms") or {}).get("lark_user") or {}
    return asyncio.run(check(PlatformConfig.from_dict(raw).extra))


async def check(extra: Mapping[str, Any]) -> int:
    target = alerts.Target.from_extra(extra)
    # lark-cli uses its "hermes" workspace only when it sees HERMES_HOME (the gateway always has it);
    # a cron line without it would read the terminal's login instead.
    env = {**os.environ, "HERMES_HOME": str(get_hermes_home())}
    try:
        status = await LarkCli(target.cli_bin, profile=target.cli_profile).auth_status(env=env)
    except LarkCliError as exc:
        print(f"lark-cli auth status failed ({exc.kind}: {exc})", file=sys.stderr)
        return 2
    user = (status.get("identities") or {}).get("user") or {}
    outage = alerts.Outage.for_profile()
    if user.get("status") == "ready":
        print("lark-cli user identity: ready")
        notice = outage.resolve(active=None) if outage.current().get("code") == "auth_required" else None
        if notice:
            await alerts.deliver(target, notice, user_open_id=str(user.get("openId") or ""), env=env)
        return 0
    message = (f"{user.get('message') or 'lark-cli has no user login'}; "
               f"run `HERMES_HOME={display_hermes_home()} lark-cli auth login`")
    print(message, file=sys.stderr)
    notice = outage.report("auth_required", message, retryable=True)
    if notice:
        await alerts.deliver(target, notice, user_open_id=str(user.get("openId") or ""), env=env)
    return 1
