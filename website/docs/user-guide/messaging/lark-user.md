# Lark (personal auto-reply)

The `lark_user` platform answers **your own** Lark/Feishu messages for you: direct messages sent to
you and group messages that @mention you. It does not use a bot. It polls through the local
[`lark-cli`](https://github.com/larksuite/cli) with your **user** identity, starts a Hermes session per
conversation, and replies from your own account with a fixed AI-disclosure prefix.

Only a turn's **final answer** is ever sent: tool progress, interim commentary and error notices
never reach the other person. By default every reply is held for your review: a review card with
**Approve**, **Revise** (with a notes box; the agent rewrites and the new draft comes back for
review) and **Reject** (no reply). Nothing goes to the other person until you approve it.

> Use the [Feishu / Lark](./feishu.md) platform when you want a bot that people talk to. Use
> `lark_user` when people message *you* and you want an assistant to draft or send your replies.

## Prerequisites

- `lark-cli` on `PATH`, logged in as you **for Hermes**: `HERMES_HOME=~/.hermes lark-cli auth login`,
  then check `HERMES_HOME=~/.hermes lark-cli whoami --as user` shows you. lark-cli keeps a separate
  `hermes` workspace (`~/.lark-cli/hermes/`) that it uses whenever a Hermes variable
  (`HERMES_HOME`, `HERMES_QUIET`, `HERMES_SESSION_KEY`, `HERMES_EXEC_ASK`) is in the environment,
  as `HERMES_HOME` always is inside the gateway; a plain `lark-cli auth login` from a terminal
  lands in the default `local` workspace, which the plugin never reads. The two workspaces can hold
  different apps, so the same person shows a different appId and open_id in each: look up open_ids
  for `allow_from` with `HERMES_HOME` set too. The gateway log records the workspace and app the
  plugin uses (`lark_user: lark-cli workspace=… app=…`).
- The user token needs these scopes: `search:message`, `im:message.p2p_msg:get_as_user`,
  `im:message.group_msg:get_as_user`, `im:message.send_as_user`, `im:message`.

- For review cards, a **review app**: a Lark app used for nothing else (not the Feishu platform's
  app, not lark-cli's). Card clicks only reach an app's event connection, and an app with several
  connections hands each click to just one of them. In the developer console: enable the bot,
  grant `im:message:send_as_bot` and `im:message`, under *Events & Callbacks → Callback
  configuration* choose the long connection and add `card.action.trigger`, include yourself in
  the availability scope, publish. Put the credentials in `~/.hermes/.env`:
  `LARK_USER_INTERACTION_APP_ID=…` and `LARK_USER_INTERACTION_APP_SECRET=…`. Without a review
  app, review falls back to text commands.

The user token expires if it is not refreshed (about a week), and a failed refresh can lose it.
When `lark-cli` rejects it, the platform stops polling, reports `auth_required` in
`hermes gateway status` and tells you through the bot ([When something breaks](#when-something-breaks));
run `HERMES_HOME=~/.hermes lark-cli auth login` and the gateway reconnects on its own, no restart.

## Minimal setup

```yaml
platforms:
  lark_user:
    enabled: true
    allow_from: [ou_xxx, ou_yyy]      # who may get a reply in DMs (open_ids)
    group_allow_from: [oc_zzz]         # groups where an @mention gets a reply (chat_ids)
```

Restart the gateway, then turn auto-reply on with `/lark-user start` (below). Until then the
platform is connected but idle.

## Turning auto-reply on and off

| Command | Effect |
|---|---|
| `/lark-user start` | Starts polling. Whatever is already there, including messages that came in while it was off, is history: only messages that arrive afterwards are answered |
| `/lark-user stop` | Stops polling, interrupts every turn in flight and drops queued input. While off nothing runs and nothing is produced: no reply, no review draft |
| `/lark-user status` | Shows on/off, since when, the reply mode, pending drafts, how many reply settings were changed in memory, and per polled source its health: last successful poll, failures in a row with the latest error, when it polls or retries next ([When something breaks](#when-something-breaks)) |
| `/lark-user reset` | Lists the DMs and groups with live conversations: name, chat id (`oc_…`), how many, last activity |
| `/lark-user reset <chat_id>` | Ends every live conversation of that DM or group, whatever scope cut it (per user, per topic, shared, or left over from an earlier scope). A turn still running in one is interrupted, and its stop notice is not sent to Lark. The chat's next message starts a fresh session, exactly as after an idle reset. Chat ids are case-sensitive |

The switch lives in memory: every gateway start begins **off**. A fault that takes `lark_user`
down while it is on (an expired `lark-cli` login) does not turn it off: when the gateway reconnects
it in the same process, for the same Lark account, it carries on. Only the user the plugin speaks
for may flip it: a local session (CLI / TUI / desktop) or a Feishu/Lark sender with that user's
union_id or open_id; anyone else is refused. Run it in a session served by the gateway that runs
`lark_user` (a standalone `hermes` CLI process does not host it); it acts on the caller's profile.
When that profile's `lark_user` could not connect (a config value it refuses, an expired `lark-cli`
login), every `/lark-user` command answers with that error instead, and says whether the gateway
retries on its own or needs the fix and a `hermes gateway restart`.
Pending review drafts survive a stop and can still be approved or rejected; revising needs the
agent, so it waits until auto-reply is on again.
A reset leaves pending drafts alone; revising one afterwards runs in the new session, with the
previous draft and your notes but not the conversation before the reset.

### When something breaks

When `lark_user` stops working it tells you through the **bot** of `lark-cli`'s app: what usually
breaks is the user identity itself (a lost or expired login), so the notice never goes out under
your account. It goes to `alert_chat_id` (a group the bot is in) or, without one, to the bot's
direct chat with you.

- **Told at once:** a rejected login (`auth_required`), a source whose polls have failed for an
  hour without one success (`poll_failing`), and any error the gateway does not retry
  (`config_invalid`, `cli_missing`, ...). An error the gateway retries on its own (a network blip at
  connect) is told once it has lasted an hour.
- **Once per outage,** with a reminder every 6 hours while it lasts. When it ends you get a
  recovery notice with how long it lasted and the messages it left unanswered: sender, time and
  chat (never the text) of every message that would have been answered but was older than
  `max_message_age` by the time polling came back. Messages still fresh then are answered as usual.
- **A login needs no restart.** Log in again with `HERMES_HOME=<home> lark-cli auth login`; the
  gateway's reconnect picks it up within about 5 minutes, and auto-reply carries on if it was on.
- **`/lark-user status`** marks each source 🟢 healthy, 🟡 failing lately or quiet for longer than
  two of its slowest poll periods, 🔴 failing for an hour, ⏸ outside `poll.active_hours`, and lists
  an outage that has not ended yet.
- **A check that needs no gateway.** The plugin cannot notice a lost login while the gateway is down
  or auto-reply is off. `hermes lark_user check` reads `lark-cli`'s local login state (no network)
  and, when the user identity is not `ready`, sends the same bot notice; it shares the outage
  record with the gateway, so one outage is told once. Run it from cron on the gateway's host:

  ```cron
  */30 * * * * HERMES_HOME=/home/<user>/.hermes hermes lark_user check
  ```

  Exit status: `0` login ready, `1` not ready (told), `2` `lark-cli` itself failed.

### Changing reply settings without a restart

`/lark-user reply.<key> <value>` changes one of the [`reply.*` settings](#configuration-reference)
for this gateway process only: nothing is written to `config.yaml`, and the next gateway start
uses the file again. The next reply (or a review draft approved from now on) uses the new value.

| Command | Effect |
|---|---|
| `/lark-user reply` | Lists the effective reply settings, marking the ones changed in memory and their config value |
| `/lark-user reply.<key>` | Shows one setting |
| `/lark-user reply.<key> <value>` | Sets it. Keys: `delivery`, `format`, `target`, `at_sender`, `prefix`, `suffix`, `card.title` |
| `/lark-user chats.<chat_id>.reply.<key> <value>` | Sets it for one chat only |
| `/lark-user reply.<key> --reset` | Restores that setting from `config.yaml`; `/lark-user reply --reset` restores all of them |

A value is checked exactly as `config.yaml` would be: an empty `prefix` or an unknown `format` is
refused and nothing changes. Quote a value to keep its edge spaces or write escapes: `"…"` is read
like a JSON string (`"\n—— 转人工"`), `'…'` literally. A chat that sets its own `reply.<key>` under
`chats.<chat_id>` keeps it when the global value changes; the answer names such chats. Turning
`delivery` to `review` where nothing was reviewed before brings up the review cards (when the
review app is configured) or the dm poll that carries text review commands. The changes survive
a platform reconnect but not a gateway restart; the same owner check and profile rule apply.

## How replies are released (review mode)

With `reply.delivery: review` (the default) every reply waits for you. `review.interactive`
picks how; unset, it is `card` when the review app is configured and `text` otherwise.

**Cards.** The review bot sends you, in its chat with you, a card per draft: the sender, every
message the draft answers (the whole batch of its turn, oldest first, as the agent read it), the
draft, a notes box and three buttons. A text-mode draft lists the same messages.

| Button | Effect |
|---|---|
| ✅ Approve | Sends the reply under your name (prefix and suffix added); the card turns green |
| ✏️ Revise | Sends your notes and the draft back into the conversation's own session; the agent's rewrite arrives as a new card marked with its revision number. Notes are required |
| 🚫 Reject | No reply; the card turns grey |

Only a click on that draft's own card, in the review bot's chat with you, counts; a decided card
has no buttons, and a failed send keeps them so you can retry.

**Text commands** (no review app). The draft is posted to your chat with yourself; answer there:

| Command | Effect |
|---|---|
| `/send [n]` | Approve draft *n* (default: the newest) |
| `/drop [n]` | Reject draft *n* |
| `/revise n <notes>` | Have the agent rewrite draft *n* |
| `/edit n <text>` | Send `<text>` instead of draft *n* |
| `/list` | List pending drafts |

Drafts older than `review.ttl` expire. Set `reply.delivery: auto` (globally or per chat) to send
replies directly.

### When the agent chooses not to reply

Every turn's system prompt tells the agent that a message which needs no answer (two colleagues
deciding something between themselves, a decision only you can take) gets only
`<silent>{"reason": "...", "action": "no_reply"}</silent>` back. When the answer carries that block
with `"action": "no_reply"`:

- **auto**: nothing is sent to the other person.
- **review**: you still get a draft, titled 🤫 *建议不回复* with the agent's reason, and the only choice is
  ✏️ **Revise**: there is no text to approve, and leaving it alone already means no reply. Your notes
  and the reason go back into the conversation; a rewritten reply comes back as an ordinary draft,
  another `no_reply` as another such draft. In text mode only `/revise n <notes>` acts on it, and
  `/send`, `/drop` or `/edit` without a number pick the newest draft they can act on.

Only `"action": "no_reply"` counts; the two fields are still read when the model's JSON is not
strictly valid.

## Configuration reference

All keys live under `platforms.lark_user` in `config.yaml`.

```yaml
platforms:
  lark_user:
    enabled: true
    cli_bin: lark-cli            # name on PATH or an absolute path
    lark_cli_profile: ""         # lark-cli --profile within its "hermes" workspace (one Lark account per Hermes profile)
    alert_chat_id: ""            # group (oc_…, the lark-cli app's bot is in it) for outage notices; empty = the bot's DM with you

    # Who may trigger a reply
    dm_policy: allowlist         # allowlist | open | disabled
    allow_from: []               # DM senders (open_id) for allowlist
    group_policy: allowlist      # allowlist | open | disabled
    group_allow_from: []         # group chat_ids for allowlist
    allow_bots: false            # answer messages sent by bots
    allow_external: false        # answer senders from other tenants

    poll:
      interval: 15s              # minimum 5s; each poll is several API calls
      idle_interval: 60s         # used after idle_after empty polls in a row
      idle_after: 10
      jitter: 0.2
      active_hours: ""           # e.g. "19:00-09:00"; empty = always (wraps midnight)
      max_backoff: 10m
      sources:
        dm: { enabled: true }
        mention: { enabled: true, include_at_all: false }

    max_message_age: 10m         # older messages are never answered
    text_batch_delay_seconds: 2  # a sender's burst of messages becomes one turn (all of one poll's always do)
    rate_limit: { per_chat: 5 }  # replies per chat per minute (0 = unlimited)
    instructions: ""             # your standing guidance for the agent, added to every turn's system prompt

    session:
      dm_scope: per_chat         # per_chat | per_message
      group_scope: per_chat_user # per_chat | per_chat_user | per_thread | per_message
      idle_reset: 4h             # quiet this long -> the next message starts a new session; 0 = never
      daily_reset_at: ""         # e.g. "04:00": the first message after it starts a new session

    reply:
      delivery: review           # review | auto
      format: post               # text | post (Markdown) | card
      target: reply              # reply (quote the message) | thread | send (new message)
      at_sender: false           # @mention the sender in group replies
      prefix: "[🤖 AI 代答] "     # required, cannot be empty
      suffix: ""
      card: { title: "🤖 {user_name} 的助理" }

    review:
      interactive: ""            # card | text; empty = card when the review app is configured
      chat: ""                   # text mode: empty = your chat with yourself
      ttl: 24h

    context:                     # recent group messages given to the agent with an @mention
      enabled: false
      scope: thread              # recent | thread (adds the mention's topic)
      limit: 20                  # 1-50 chat messages
      hours: 24                  # a number of hours, or a duration such as 4h / 90m / 1d
      thread_limit: 20           # 0-50 topic messages
      msg_max_chars: 1000
      when: new_session          # new_session | always

    chats:                       # per-chat overrides (enabled, session.*, instructions, reply.*, context.*), keyed by chat_id
      oc_team: { group_scope: per_thread, reply: { delivery: auto }, context: { enabled: true } }
      oc_noisy: { enabled: false }
```

`prefix`, `suffix` and the card title accept `{user_name}`, `{sender_name}`, `{time}` and `{date}`.

### Session isolation

| Scope | One session per |
|---|---|
| DM `per_chat` | conversation with each person |
| DM `per_message` | message (no memory between messages) |
| group `per_chat` | group, shared by everyone who mentions you |
| group `per_chat_user` | person in each group (follows the gateway's `group_sessions_per_user`, on by default) |
| group `per_thread` | root message and the topic under it: a mention in the main chat, and later mentions in the topic that grows under that message, share one session (the topic's root is looked up once per topic). Quote replies outside a topic count as new roots |
| group `per_message` | mention |

Gateway sessions end only on `/new` or `/reset`, and the people writing to you cannot send
gateway commands (a `/new` from them is plain text). Without an end, a DM or a `per_chat_user` /
`per_chat` group session would grow forever, with every reply paying for the whole history. So a
session that has been quiet for `session.idle_reset` (default `4h`), or was last active before
`session.daily_reset_at`, ends when the next message arrives. The gateway then opens a fresh session for that message
through the same path as `/new` (hooks and memory included; the old transcript stays searchable),
and its "session reset" notice is not sent to Lark. A session with a turn in flight never ends this
way. With `context.when: new_session`, each new session starts with the group's recent messages
again. Set `idle_reset: 0` under `chats.<chat_id>.session` to keep one conversation going.

### What a turn reads

A turn's messages reach the agent one line each, oldest first, in the same shape as the group
context lines:

```text
[12-04 13:28] Alice: Can we ship on Friday?
[12-04 13:28] Guisheng: Let me check the schedule
[12-04 13:29] Alice: OK, waiting for you
```

- The time is local `MM-DD HH:MM`. A message's second and later lines are indented, so no message
  can forge another speaker's line. Messages sent within one minute keep the order they were sent in
  (Lark reports minute-precision times; the order comes from the search).
- **Your own words in a DM**: messages you typed yourself in that direct chat, found by the same
  poll and sent after a message that starts a turn, join that turn in order under your Lark name;
  the standing prompt tells the agent that name is yours. Messages starting with the reply prefix
  were sent by the plugin and are left out. Your own messages never start a turn, and ones sent
  before the turn's first message or found by a later poll are not added. Images and files in them
  are attached like the turn's own.
- A batched turn's reply quotes the batch's first message.

### Group context

With `context.enabled`, an @mention reaches the agent with the group's recent messages (and, for
`scope: thread`, the topic's) in `<group_messages>` / `<thread_messages>` blocks before the
message, one `[MM-DD HH:MM] name: text` line each. They are read as you, so any group you are in
works. Each line is flattened and stripped of `<`/`>`, so a message cannot close or forge a block.

Images and files the mention's sender posted among the shown messages are attached to the turn like
the mention's own (see below), so "here is the report" followed by "@you take a look" works. Other
people's attachments stay as markers in the context text.

### Images and files

Images (`[Image: img_…]`, `![Image](img_…)` in rich text) and files (`<file key="file_…" name="…"/>`)
in a message that starts a turn are downloaded through `lark-cli` into the gateway's media cache:
images to `cache/images/`, files to `cache/documents/`, each named `lark_<key>.…`. They are attached
to the turn the way other platforms attach theirs: images go to the model or to vision analysis,
files get a note with their path telling the agent to read them. The message text is left as it is,
so each path appears once, in the gateway's note. A key already in the cache is reused without a
download. Audio, video and stickers are not downloaded; a failed download leaves that resource
without an attachment and the turn runs anyway.

### Instructions

`instructions` is your standing guidance for the agent (who you are, tone, what it must not promise,
how to handle certain requests). It is added to the system prompt of every turn, revisions
included, and never written to the transcript; it stays the same for the whole conversation, so
prompt caching is unaffected. `chats.<chat_id>.instructions` replaces the global text for that chat
(`""` turns it off there). Changes apply after a gateway restart.

A fixed standing prompt always comes first, before your `instructions` (or alone when they are
empty); it is not configurable:

```text
代表主人自动处理回复消息。如果是无需回复的消息，仅返回如下结构：
<silent>{"reason": "消息是 Alex Zhang @Leo Que 商量要不要语音，不是问 Guisheng；语音/拉会话这类决定留给本人，不代回。", "action": "no_reply"}</silent>
消息逐条写成“[月-日 时:分] 发送者: 内容”；发送者是 Guisheng 的，是主人本人已经发出的消息。
```

The name in the last line is your own Lark name (the lark-cli login): it tells the agent which lines
of a turn are yours ([What a turn reads](#what-a-turn-reads)).

What happens when the agent answers that way is described under
[When the agent chooses not to reply](#when-the-agent-chooses-not-to-reply).

```yaml
platforms:
  lark_user:
    instructions: |
      You answer for me while I am away. Acknowledge and explain; never commit me to a date or approval.
    chats:
      oc_boss_dm: { instructions: "This is my manager: formal tone, say I will reply in person soon." }
```

### Open access

`dm_policy: open` or `group_policy: open` lets anyone who can message you get a reply under your
name. The gateway refuses to start with either unless `LARK_USER_ALLOW_ALL_USERS=true` (or
`GATEWAY_ALLOW_ALL_USERS=true`) is set in `.env`.

## Safety

- **Your own messages never start a turn**, including the replies sent for you, so the platform
  cannot answer itself. Messages starting with your prefix are ignored too.
- **@all is ignored** unless `include_at_all: true`.
- **Senders cannot run gateway commands**: `/new`, `/model` and the like arrive as plain text.
- **No live mentions from the agent**: `<at …>` tags in the agent's reply are defused, so a
  prompt-injected `@all` cannot page a group under your name.
- **No terminal by default**: the platform's default toolset (`hermes-lark_user`) drops `terminal`
  and process tools, because anyone who can DM you reaches this agent. Opt back in with
  `platform_toolsets.lark_user`.

## Limits

- Messages are found through Lark's search index, which lags about 15 seconds; with the default
  interval a reply starts 15–30 seconds after a message arrives.
- Replies are sent once the turn finishes; there is no streamed or in-progress output. Do not
  enable `display.platforms.lark_user.streaming`: streamed text is not the final answer and is dropped.
- Audio, video and stickers in incoming messages are not downloaded, nor are attachments other
  people posted in the messages shown as group context.

The plugin's own README (`plugins/platforms/lark_user/README.md`) explains every option in detail.
