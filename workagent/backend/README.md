# WORKAGENT Backend (FastAPI)

## 1. 模块定位
WORKAGENT Backend 是 `hermes workagent` 的服务层。同一入口根据 `--module` 参数启动不同服务：
- `server`（默认）：Web Console 与 FastAPI REST API；带 `--tui` 时额外提供嵌入式 Chat 的 PTY/WebSocket 链路
- `a2a`：A2A (Agent-to-Agent) 协议服务，基于 a2a-sdk 1.x 的 JSON-RPC（见 3.6）
- `extcli`：本地增强交互命令行，直接在终端里与 `AIAgent` 对话

`server` 模块负责：
- 统一认证（Bearer Token）
- 会话、Cron、Skill、Memory、Logs、Overview、知识库（KB）、Ontology 的读取/写入
- 服务自重启（`POST /api/system/restart`）
- `--tui` 时的 Chat PTY/WebSocket 网关
- 托管前端静态资源（`web_dist`）

当前统一入口：`workagent/backend/main.py`
- `hermes workagent ...` 会复用这份入口逻辑
- 也可以直接运行 `python workagent/backend/main.py ...`
- 直接以 Python 启动时额外支持 `-p/--profile`，用于显式指定 Hermes profile；`hermes -p <profile> workagent ...` 仍保持原有逻辑不变

---

## 2. 开发与启动

### 2.1 推荐启动方式（集成前后端）
在仓库根目录执行：

```bash
hermes workagent --module server --port 9120 --tui
```

常用参数：
- `--module server|a2a|extcli`：选择启动模块，默认 `server`
- `--port`：服务端口（`server` 默认 9120，`a2a` 默认 9086）
- `--host 127.0.0.1`：监听地址（默认 loopback）
- `--no-open`：不自动打开浏览器，仅 `server` 模块使用
- `--insecure`：允许非 loopback 绑定（有安全风险）
- `--tui`：启用嵌入式 chat PTY/WS 能力，仅 `server` 模块使用
- `--skip-build`：跳过前端构建（需已有 `backend/web_dist`），仅 `server` 模块使用

A2A 模块启动形态：

```bash
hermes workagent --module a2a --host 127.0.0.1   # 默认端口 9086
```

A2A 模块默认允许直接连接；设置 `WORKAGENT_A2A_AUTH=true` 后，会在 HTTP 中间件层对 A2A RPC 请求启用 Bearer Token 认证。

A2A 审批/澄清交互扩展（`hermes.interaction.v1`）的服务端协议、任务元数据、响应 endpoint 和清理语义见 [`backend/docs/a2a-interaction-extension.md`](docs/a2a-interaction-extension.md)。该扩展使用同一 A2A Bearer 认证；未声明扩展的调用方保持原有行为。

#### A2A 模式的 Toolset 配置

A2A 服务端创建的 Hermes agent 使用固定的平台键 `workagent-a2a`。因此，A2A agent 的 toolset 必须写在当前 profile 的 `platform_toolsets.workagent-a2a` 下：

```yaml
# ~/.hermes/config.yaml（或当前 profile 的 config.yaml）
platform_toolsets:
  workagent-a2a:
    - hermes-cli
    - userenv
```

`userenv` 是独立的 opt-in toolset，不属于 `hermes-cli`。只在 `platform_toolsets.cli`、`slack`、`aegis` 或其他调用方平台下启用 `userenv`，不会自动传递给 WorkAgent A2A agent。这里的 `aegis_a2a` toolset 是调用方使用 `aegis_a2a_list` / `aegis_a2a_delegate` 的能力，不是 A2A 服务端的配置键。

如果当前 profile 已经存在 `platform_toolsets.workagent-a2a`，请在原有列表中追加 `userenv`，保留其他已启用的 toolset。修改配置后需要重启 A2A 服务；已存在 context 复用的 agent 不会动态刷新工具列表。

另外，toolset 出现在工具 schema 中不代表每次调用都能成功。`userenv` 还要求 A2A 请求携带已认证的运行时用户身份（`source` 中包含 `platform` 和 `uid`）；没有用户身份时，调用仍会被拒绝。

#### A2A Agent 缓存的生命周期

A2A 服务端按 `context_id` 缓存 agent 实例，让同一 context 的后续轮次复用已经预热的 prompt 前缀、session 审批与工具状态。每个缓存条目持有 LLM/httpx 连接池、tool schema、MCP client 以及完整的 `_session_messages` 会话记录（重工具会话可达数十 MB），因此缓存是有界的：

```yaml
# ~/.hermes/config.yaml（与 gateway 共用同一组键）
agent:
  agent_cache:
    max_size: 128          # LRU 条目上限
    idle_ttl_secs: 3600    # 空闲超过该秒数即驱逐
```

这两个键与 gateway 的 agent 缓存共用配置，不需要为 A2A 单独维护一份；`memory_high_mb` 等内存压力相关的键目前只对 gateway 生效。

驱逐是**软驱逐**：关闭连接池并释放会话记录，但保留按 task id 绑定的终端沙箱、浏览器守护进程和后台进程。下一轮请求会用同一个 session id 重建 agent，并由 `load_conversation_history()` 从 `SessionDB` 重新载入完整历史，因此驱逐不会丢失对话内容，只会损失一次 prompt 缓存命中。

正在执行中的 turn 永远不会被驱逐，即使因此临时超过 `max_size`。

同一组 `max_size` / `idle_ttl_secs` 也约束 A2A 的**任务存储**（`a2a_service/task_store.py` 的 `BoundedTaskStore`）。SDK 自带的 `InMemoryTaskStore` 只在服务端显式调用 `delete()` 时才删除记录（A2A 1.x 协议没有删除任务的 RPC），而 A2A 委派轮询到终态后就走开了，所以未加约束时每个请求都会留下一条永久记录。`BoundedTaskStore` 在每次 `save` 时按 owner 分区做 LRU + TTL 清理，但只清理**已结束**的任务：处于 `submitted` / `working` 的任务仍被请求驱动，删掉会让并发的 `GetTask`、`CancelTask` 中途报 not found；停在 `input_required` / `auth_required` 的任务则可以被 TTL 回收——客户端再也没回来正是 TTL 存在的意义。

注意：调用方若不显式传 `session_id`，`aegis_a2a_delegate` 会为每次调用生成一个新的 `context_id`（见 `plugins/aegis_a2a/delegate_tool.py` 的 `_default_session_id()`），即"一次委派一个 context"。需要跨轮次复用上下文时，请显式传入稳定的 `session_id`。

#### A2A 模式启用 YOLO

如果要使用当前 `aisoc` profile 启动 A2A service，并让 A2A agent 自动跳过危险命令的人工审批，使用：

```bash
hermes -p aisoc --yolo aisoc --module a2a --host 127.0.0.1 --port 9120
```

`--yolo` 是 Hermes 的全局参数，必须放在 `aisoc` 子命令之前。下面的写法不会生效：

```bash
hermes aisoc --module a2a --yolo  # 错误：aisoc 子解析器不认识 --yolo
```

原因是 `--yolo` 注册在顶层解析器（`hermes_cli/_parser.py`），而 `aisoc` 子命令只解析 `--module`、`--host`、`--port` 等 A2A 参数。Hermes 主入口会在插件和工具加载前设置 `HERMES_YOLO_MODE=1`；`tools/approval.py` 在导入时冻结该值，因此 A2A service 进程内的每个 agent turn 都能继承 YOLO 状态。A2A service 使用同进程启动 Uvicorn，不会重新执行或重新启动一个丢失该状态的子进程。

YOLO 的作用是旁路危险命令的人工 approval prompt，适用于没有交互式审批通道的 A2A 委派场景。例如，普通 approval 模式下，A2A 委派执行 `chmod 777` 可能进入 `pending_approval` 并无法继续；启用 YOLO 后会自动执行。

YOLO 仍受以下安全规则约束：

- hardline 灾难命令（例如 `rm -rf /`、`mkfs`、块设备覆写、关机）仍然硬阻断；
- `approvals.deny` 命中的命令优先于 YOLO，仍然无条件拦截；
- 建议为 A2A 配置 deny glob，例如 `chmod * 777*`、`*curl*|*sh*`、`git push --force*`。

也可以在启动前使用环境变量开启同样的进程级 YOLO：

```bash
HERMES_YOLO_MODE=1 hermes -p aisoc aisoc --module a2a --host 127.0.0.1 --port 9120
```

持久化配置 `approvals.mode: off` 也会跳过审批，但它会影响该 profile 下的 CLI、gateway 和 A2A 全部渠道，范围大于仅为 A2A 启用 YOLO，不建议作为首选方案。

安全提示：A2A service 是远程委派执行入口。启用 YOLO 后，能够访问该端点的调用方可以让宿主机自动执行大部分原本需要人工确认的危险命令。除非有明确需求，否则应保持 `--host 127.0.0.1`、不要使用 `--insecure`，并同时启用 A2A 认证及 `approvals.deny` 高危命令兜底。

`extcli` 模块启动形态：

```bash
hermes workagent --module extcli
```

也支持直接以 Python 启动同一入口：

```bash
python workagent/backend/main.py -p myprofile --module server --port 9120 --tui
python workagent/backend/main.py --profile myprofile --module a2a --host 127.0.0.1 --port 9086
python workagent/backend/main.py -p myprofile --module extcli
```

说明：
- `-p/--profile` 仅用于 `python workagent/backend/main.py ...` 这类 direct startup 场景
- `hermes -p <profile> workagent ...` 继续由 Hermes 主入口负责 profile 解析，不需要额外改写参数

`extcli` 特性：
- 直接复用 `AIAgent` 对话循环，并通过 SessionDB 恢复上下文，不再手动维护 history
- 输出默认写入 `/tmp/extcli_output`，输入继续通过当前终端读取，实现输入/输出通道分离 <!-- no-tmp: ok — the fixed path extcli writes for another terminal to tail -->
- 支持用户输入、AI 流式输出、tool call 展示、tool result 摘要展示
- tool result 最多显示前 50 个字符，超出部分以 `...` 省略
- `main` 会话忙碌时拒绝新的主会话输入，不缓存待回放消息
- 支持 `delegate_ext(is_loop=true)` 前台子会话；子会话激活时，终端输入会临时路由给子 agent
- 子会话内 `/main` 与 `/exit` 等价，都会结束子会话并返回主会话；只有主会话前台时 `/exit` 才会退出整个 `extcli`
- 支持 `/new` 重置当前主会话；当子会话前台时，`/new` 会作为普通输入传给子 agent
- `a2a` / `extcli` 模块启动的 agent 会按 Hermes 原生语义加载 `config.yaml` 中启用的 `mcp_servers`
- 可通过环境变量 `WORKAGENT_MCP_ACTIVE` 覆盖该行为：未设置时自动加载，`true/1/yes/on` 强制启用，`false/0/no/off` 禁用

### 2.2 直接以 Python 启动（调试后端）

```bash
python workagent/backend/main.py -p myprofile --module server --host 127.0.0.1 --port 9120 --no-open --tui
```

或只调后端 server 模块：

```bash
python -c "from workagent.backend.server import start_server; start_server(host='127.0.0.1', port=9120, open_browser=False, embedded_chat=True)"
```

### 2.3 Token 配置
- `WORKAGENT_SESSION_TOKEN`：若设置，则使用静态 token（`token_source=env`）
- 未设置时：进程启动自动生成随机 token（`token_source=generated`）
- `WORKAGENT_A2A_AUTH`：A2A 模块认证开关；`true/1/yes/on` 启用，未设置或 `false/0/no/off` 关闭
- `A2A_SESSION_TOKEN`：仅 `a2a` 模块使用；启用 A2A 认证时若设置，则使用静态 token（`a2a_token_source=env`）
- 启用 A2A 认证且未设置 `A2A_SESSION_TOKEN` 时：进程启动自动生成随机 A2A token（`a2a_token_source=generated`）
- `WORKAGENT_A2A_ADMIN_TOKEN`：仅用于启用 `/man` A2A 管理页面和换取短期管理凭证；这是独立的管理 secret，不得与负责 A2A 通信认证的 `A2A_SESSION_TOKEN` 复用相同值
- `WORKAGENT_MCP_ACTIVE`：仅影响 `a2a` / `extcli` 的 MCP 装载；默认跟随配置自动加载，设置为 `false/0/no/off` 可在启动时关闭 MCP

---

## 3. 架构与设计

### 3.1 分层架构
- `server.py`
  - FastAPI app 组装
  - CORS + 认证中间件
  - 路由注册 + Swagger Bearer 认证注入
  - SPA 静态文件与 fallback
- `routes/*.py`
  - API 路由层（参数校验、状态码转换）
- `services/*.py`
  - 业务编排层（调用 Hermes 现有能力）
- `models.py`
  - Pydantic 请求/响应模型
- `auth.py` + `config.py`
  - token 校验与配置装配

### 3.2 认证机制
- 所有 `/api/*` 默认受保护
- 白名单（无需认证）：
  - `/api/auth/login`
  - `/api/auth/session`
  - `/api/auth/logout`
  - `/api/system/bootstrap`
  - `/health`
- HTTP：`Authorization: Bearer <token>`
- WebSocket：`?token=<token>`（浏览器 WS 升级不便带自定义 Authorization）

### 3.3 A2A 认证机制
- 默认关闭；通过 `WORKAGENT_A2A_AUTH=true` 启用
- 启用后使用 `Authorization: Bearer <A2A_SESSION_TOKEN>` 保护 A2A HTTP 路由
- 公开白名单：
  - `/health`
  - `/.well-known/agent-card.json`
  - `/a2a/.well-known/agent-card.json`（或 `A2A_BASE_PATH` 对应前缀）
- 仅在 HTTP 中间件层认证，不改变 A2A executor、消息流或任务状态机
- CORS 中间件位于认证之外：浏览器预检（带 `Access-Control-Request-Method` 的 `OPTIONS`）无需 Bearer 即被应答；其余请求（包括不带该头的 `OPTIONS`）仍需 Bearer，401 响应也带 CORS 头，跨域调用方能读到拒绝原因
- `WORKAGENT_SESSION_TOKEN` 仍仅用于 `server` 模块；`A2A_SESSION_TOKEN` 仅用于 `a2a` 模块
- A2A 路由（`/a2a` JSON-RPC 及其 `/hermes/interaction/respond`、`/hermes/steer`）和 `/mcp`（streamable HTTP MCP）除 `A2A_SESSION_TOKEN` 外还接受**个人 key**（`wak_` 前缀，见 3.4.1）；个人 key 用在其它路由返回 401；已删除、已停用或已重新生成的 key 即使在 A2A 认证关闭时也返回 401
- 信任模型：`A2A_SESSION_TOKEN` 是对内的可信凭证，可在消息开头写入任意 `<source>` 身份；个人 key 是对外凭证，只能以管理员为其绑定的身份发言

### 3.4 A2A 管理与重启
- 设置非空 `WORKAGENT_A2A_ADMIN_TOKEN` 后启用 `GET /man`；未设置时页面会明确显示管理未启用，管理 API 返回 503，重启不可用
- 页面通过 `POST /man/api/auth` 提交 `{"token":"<WORKAGENT_A2A_ADMIN_TOKEN>"}`，成功后换取有效期 5 分钟的专用 Bearer；管理 secret 和短期 Bearer 都只保存在浏览器内存中，不写入 cookie、localStorage 或 sessionStorage
- `POST /man/api/restart` 只接受上述短期 Bearer，不接受原始管理 secret 或 `A2A_SESSION_TOKEN`；浏览器流程需要危险操作确认并准确输入 `RESTART A2A`
- 管理路由仅允许浏览器同源调用；无 `Origin` 的非浏览器客户端仍可使用相同的管理认证流程
- 重启成功返回 HTTP 202，统一字段为 `accepted`、`already_requested`、`service`、`pid`；重复请求不会启动第二个 watcher
- 重启会重放当前启动命令；若认证 token 原本由进程启动时随机生成，新进程可能生成不同值

### 3.4.1 个人 key
- 管理员在 `/man` 为每个人创建一个独立的 key（A2A 与 MCP 通用），并绑定一个身份对象（自由 JSON，如 `{"platform":"feishu","channel":"oc_…","uid":"…","uname":"…"}`；也可直接粘贴带 `<source>` 标签的原文）
- 用该 key 发起任务时（A2A `message/send`、`message/stream` 或 MCP `start_task`），executor 在拼接后的消息文本上先清除开头的所有 `<source>…</source>`，再加上 `<source>{身份 JSON}</source>` 和一个空行（`<source>…</source>\n\n<用户消息>`），据此解析来源平台和用户；调用方无法冒充他人（实现集中在 `a2a_service/key_scope.py`，两个入口共用）
- 隔离：每个 key 是独立的 A2A task owner，`tasks/get`、`tasks/cancel`、`tasks/list`、订阅及 MCP 工具只能看到自己的任务；`/hermes/interaction/respond` 与 `/hermes/steer` 只接受自己任务的请求（否则 404）；新会话 ID 形如 `mk-<key_id>-<hex>`，传入其它 `contextId` / `session_id` 会被拒绝（“session … not found”）。同一个 key 在 A2A 与 MCP 上看到的是同一批任务和会话
- 使用 `A2A_SESSION_TOKEN` 的调用不受上述限制，`<source>` 原样信任，也看不到个人 key 的任务
- 存储：`<HERMES_HOME>/workagent/mcp_keys.json`（0600），只保存 key 的 SHA-256 摘要；明文仅在创建/重新生成时返回一次
- 支持：创建、查看、修改名称/身份、启用/停用、重新生成（旧 key 立即失效，会话保留）、删除

### 3.5 Chat（`--tui`）链路设计
当 `embedded_chat=True`（CLI `--tui`）时启用：
- `/api/chat/pty`：浏览器 <-> PTY 双向字节流
- `/api/chat/ws`：JSON-RPC sidecar（tui_gateway）
- `/api/chat/pub`、`/api/chat/events`：事件分发通道

被拒绝的连接先完成 WebSocket 握手、再以 close frame 携带应用关闭码，前端可据此显示原因（握手前关闭会变成 HTTP 403 / 浏览器 1006，关闭码丢失）：
- `4401`：`?token=` 缺失或错误
- `4403`：未以 `--tui` 启动，或非 loopback 客户端（未使用 `--insecure`）
- `4400`：`/pub`、`/events` 缺少或带有非法 `channel`
- `1011`：`/pty` 已接受但无法启动（平台无 POSIX PTY、找不到 node/TUI 等），关闭前会先发送一行错误文本

### 3.6 A2A 协议（a2a-sdk 1.x）
- JSON-RPC 端点：`POST /a2a`（或 `A2A_BASE_PATH`）
- 方法名为 1.x 形式：`SendMessage`、`GetTask`、`CancelTask`；`SendStreamingMessage` 需要以 `--streaming` 启动（AgentCard 声明 streaming 能力）
- 每个请求必须带 `A2A-Version: 1.0` 头；缺少该头按 0.3 处理，返回 `-32009`（VERSION_NOT_SUPPORTED）
- 0.x 旧方法名（`message/send`、`tasks/get` 等）返回 `-32601 Method not found`
- Hermes 审批/澄清与中途引导走独立 HTTP 端点，见 [`docs/a2a-interaction-extension.md`](docs/a2a-interaction-extension.md)

---

## 4. API 模块清单

### 4.1 Auth
前缀：`/api/auth`
- `POST /login`
- `GET /session`
- `POST /logout`

### 4.2 System
- `GET /health`（返回 `status` 与当前进程 `pid`）
- `GET /api/system/bootstrap`
- `POST /api/system/restart`：重放当前启动命令重启 server，返回 HTTP 202 和 `accepted`、`already_requested`、`service`、`pid`；重复请求不会启动第二个 watcher

### 4.3 Chat
前缀：`/api/chat`
- `GET /status`
- `WS /pty`
- `WS /ws`
- `WS /pub`
- `WS /events`

### 4.4 Sessions
前缀：`/api/sessions`

列表、单会话和详情接口都不返回会话的 `system_prompt`。
- `GET /`
- `GET /search`
- `GET /{session_id}`
- `GET /{session_id}/detail`
- `GET /{session_id}/latest-descendant`
- `GET /{session_id}/messages`
- `DELETE /{session_id}`

### 4.5 Cron
前缀：`/api/cron`

非法输入（无法解析的 schedule、修改 job id、非法状态切换等）返回 400，`detail` 为具体原因。
- `GET /jobs`
- `GET /jobs/{job_id}`
- `GET /jobs/{job_id}/history`
- `POST /jobs`
- `PUT /jobs/{job_id}`
- `PUT /jobs/{job_id}/raw`
- `POST /jobs/{job_id}/pause`
- `POST /jobs/{job_id}/resume`
- `POST /jobs/{job_id}/trigger`
- `DELETE /jobs/{job_id}`

### 4.6 Skills
前缀：`/api/skills`
- `GET /` （skill item 含 `path` 字段）
- `GET /{skill_name}` （返回 `content` + `appendix[]`）
- `GET /{skill_name}/appendix?path={path}` （返回附件文本内容）
- `PUT /{skill_name}` （请求体 `{"content":"..."}`，写回 `SKILL.md`）
- `PUT /{skill_name}/appendix` （请求体 `{"path":"...","content":"..."}`，写回已存在的附件文件）
- `DELETE /{skill_name}` （删除当前 profile 本地 skills root 下的整个 skill 文件夹）
- `PUT /toggle` （请求体 `{"name":"...","enabled":true}`）
- `PUT /toggle-category` （请求体 `{"category":"...","enabled":true}`，切换整个分类）
- `POST /reload`

### 4.7 Memory
前缀：`/api/memory`
- `GET /`
- `GET/PUT /soul`
- `GET/PUT /user`
- `GET/PUT /files/{name}`

### 4.8 Logs
前缀：`/api/logs`
- `GET /`

### 4.9 Knowledge Base
前缀：`/api/kb`
- `GET /tree?cwd=` （列出指定目录下的文件和文件夹，`cwd` 为空时列出根目录；悬空符号链接和指向 root 外的符号链接不列出）
- `GET /documents?path=` （返回指定文件的文本内容）
- `PUT /documents` （写回已存在的文件，JSON 请求体为 `{"path":"relative/path.md","content":"..."}`）

`PUT /documents` 成功返回 `{"ok":true,"path":"...","size":123,"modified":1720000000}`。
写入仅允许知识库 root 下的现有普通文件，沿用 2 MB 限制；路径遍历、root 外路径、目录和外部符号链接会被拒绝。

环境变量：`WORKAGENT_WIKI_PATH` 指定知识库根目录，未设置或路径不存在时返回 503。

安全限制：
- 禁止路径遍历（`..`）和符号链接逃逸
- 文件大小上限 2 MB（超出返回 413）
- 非 UTF-8 文本文件返回 415

### 4.10 Overview
前缀：`/api/overview`
- `GET /status` （`uptime_seconds` 为当前 server 进程的运行时长；`model` / `provider` 取当前 profile 配置的 `model.default` / `model.provider`，未配置时回退到最近一次会话）
- `GET /stats`
- `GET /token-trend?days=7|30`
- `GET /security-events`
- `GET /keywords`
- `GET /keywords/{keyword}/sessions`
- `GET /cron-token-dist?period=today|7d|30d`
- `GET /cronjobs`
- `GET /model-usage?period=today|7d|30d` （按模型聚合会话数、token 与费用）

说明（2026-05 更新）：
- 原 `GET /api/overview/cronjobs/{job_id}/history` 已迁移到 `GET /api/cron/jobs/{job_id}/history`
- 原 `GET /api/overview/sessions/{session_id}/detail` 已迁移到 `GET /api/sessions/{session_id}/detail`
- Overview 仅保留总览/聚合接口；明细下钻接口归属到对应业务模块（Cron / Sessions）

### 4.11 Ontology
前缀：`/api/ontology`
- `POST /compile` （由权威 v3 标准图谱写出兼容别名文件）
- `POST /scan` （异步启动 AI 扫描，立即返回 job；已有扫描在跑时返回同一个 job）
- `GET /scan/active` （当前进行中的扫描 job，无则 404）
- `GET /scan/{job_id}` （轮询 job 进度）
- `GET /overview`
- `GET /artifacts/{name}` （`standard` / `mapped` / `scorecard` / `gap` / `observed`）
- `GET /roadmap`

默认数据目录都在当前 profile 的 Hermes home 下：`artifacts/ontology/{standard,scans,jobs}/`，扫描脚本取 `skills/ontology/scripts/`。可用 `WORKAGENT_ONTOLOGY_STANDARD_GRAPH_V3`、`WORKAGENT_ONTOLOGY_STANDARD_GRAPH`、`WORKAGENT_ONTOLOGY_SCANS_ROOT`、`WORKAGENT_ONTOLOGY_JOBS_ROOT`、`WORKAGENT_ONTOLOGY_SKILL_SCRIPTS` 覆盖。AI 判定子进程 `hermes -z` 继承当前 `HERMES_HOME`，始终以 server 所在 profile 运行（`WORKAGENT_ONTOLOGY_PROFILE` 是扫描脚本使用的 profile 目录路径，不是 profile 名）。只读接口不会创建任何目录。

### 4.12 A2A Management
- `GET /man`
- `POST /man/api/auth`：请求体 `{"token":"..."}`，返回 5 分钟、仅用于管理 API 的 Bearer 及到期信息
- `POST /man/api/restart`：需要管理 Bearer，成功返回 HTTP 202 和 `accepted`、`already_requested`、`service`、`pid`
- 个人 key（均需管理 Bearer）：
  - `GET /man/api/keys`：列表（不含摘要与明文）
  - `POST /man/api/keys`：`{"name","source"}`，返回 201 和 `key`、`secret`（明文仅此一次）
  - `GET /man/api/keys/{id}`
  - `PATCH /man/api/keys/{id}`：可改 `name`、`source`、`enabled`
  - `POST /man/api/keys/{id}/regenerate`：返回新的 `secret`
  - `DELETE /man/api/keys/{id}`：204

---

## 5. 关键实现与依赖

- FastAPI + Uvicorn：轻量、类型友好、便于 WS 与 docs 扩展
- Pydantic：请求模型和约束统一
- Hermes 内核复用：
  - `SessionDB`（会话）
  - `cron.jobs`（任务）
  - `skills_config` / `skills_tool`
  - `hermes_cli.logs`
- PTY/TUI 桥接：`services/tui_embed.py` + `tui_gateway`

---

## 6. 技术栈选择（为什么）

- **FastAPI**：
  - 同时处理 REST + WebSocket 方便
  - 自动 OpenAPI，便于前端/agent 调试
- **服务层拆分（routes + services）**：
  - 路由层保持薄，业务逻辑集中，便于 agent 定位改动点
- **Bearer Token 简模型**：
  - 局域网本地工具场景下实现成本低、调试效率高
- **复用 Hermes 核心数据源**：
  - 避免双写与数据漂移，确保 CLI 与 Dashboard 一致

---

## 7. 开发建议（给其他 Agent）

1. 新增接口优先放在 `routes/*.py + services/*.py`，避免在 `server.py` 堆逻辑。
2. 涉及安全策略改动时，先检查：
   - `PUBLIC_API_PATHS`
   - `auth_middleware`
   - WS token 校验逻辑
3. 如果改动 Overview/Chat 接口，务必联动前端 `src/lib/*.ts` 的调用契约。
4. 发布前至少做一次：

```bash
cd workagent/frontend && npm run build
```

确保 `backend/web_dist` 已更新可用。
