# y-agent

Personal AI agent platform: React web UI + FastAPI backend + async worker, deployed as
AWS Lambda (SAM). Runs Claude Code or Codex on EC2 or registered SSH jump nodes, with
a Telegram bot surface and cross-skill orchestration via trace context.

## Architecture

```
Web (React)  ─┐                                ┌─→ Claude Code or Codex (EC2 or SSH jump node)
Telegram Bot ─┼─→ API (FastAPI/Lambda) → SQS → Worker (Lambda) ─┤
CLI (y)      ─┘                                                 └─→ Post-hooks (trace, telegram, todo)

Storage (SQLAlchemy / PostgreSQL) is shared by API / Worker / CLI / admin.
```

## Packages

UV workspace with Python members + one React frontend:

| Package | Purpose | Entry |
|---------|---------|-------|
| **storage** | ORM models, repos, services, DTOs, celery config, global config loader | `src/storage/` |
| **agent** | Claude Code runner, SSH/EC2 pool, tool shims, skills discovery | `src/agent/claude_code.py`, `src/agent/detach.py` |
| **api** | FastAPI REST + SSE, JWT auth, controllers for each feature | `src/api/app.py` (port 8001) |
| **worker** | Celery/SQS task consumer, runs agent subprocesses, post-hooks, RSS pipeline | `src/worker/runner.py` |
| **cli** | Click CLI (`y` command), all feature subcommands | `src/yagent/command_option.py` |
| **admin** | Lambda handler for DB init + scheduled jobs (reminders, RSS) | `handler.py` |
| **web** | React 19 + Vite + TailwindCSS SPA | `src/main.tsx` (port 5174) |

Other top-level dirs: `scripts/` (deploy, DNS, IAM), `template.yaml` / `samconfig.toml`
(SAM), `worktree/post-create.sh` (symlink shared files into new dev worktrees).

## Tech Stack

- **Python 3.11+**, UV workspace, Hatchling build
- **FastAPI** + Uvicorn + SSE (sse-starlette) + Lambda Web Adapter (response streaming)
- **SQLAlchemy 2.0** + PostgreSQL (psycopg v3), DynamoDB (per-process lease cache)
- **Celery 5.3** (filesystem broker local, SQS in prod)
- **React 19** + React Router 7 + Vite 7 + TailwindCSS 4 + SWR
- **AWS SAM**: Lambda (API / Worker / Admin), SQS, S3 + CloudFront (web + link/RSS content),
  EventBridge schedules (reminders, RSS), DynamoDB
- **Integrations**: Telegram Bot API, Google OAuth, SSH/Paramiko, EC2 lifecycle (boto3),
  oxylabs (WeChat / generic pages), xAI search (`grok-x`, Twitter/X)

## Notable Subsystems

- **Homepage admission (todo 4396)**: the configured maintainer and explicitly approved
  verified emails can sign in. Protected API requests and bound Telegram actions
  re-check admission; an existing user row is not an approval. Only an explicit
  access request creates a waitlist entry, deduplicated by normalized email.
  The first application queues one private maintainer notice through the
  gateway; the admin retry job retries failed sends for pending applicants. See
  `docs/prd/public-homepage-admission.md`.

- **Execution nodes (todo 4204)**: owner-scoped `vm_config` rows are the node
  registry. `y node list|add|show|enable|disable` manages non-default nodes;
  `y chat --on <name>` selects one for a new chat. `chat.execution_target`
  snapshots that immutable name (`NULL` / `ec2` mean `default`), not mutable
  connection settings. The default row is the EC2 orchestrator and SSH jump
  anchor. Other rows run Claude Code through Paramiko `direct-tcpip`, with tmux,
  stdin, stdout and the exit file on the node, through the same chat interface.
  `vm_name` stores `[ssh:]user@host:port`; an empty node `api_token` inherits the
  anchor key. `platform` derives binaries/PATH, `enabled` gates admission/launch,
  and `namespace` is a retired legacy display label kept nullable for existing
  rows and old clients; it no longer selects published files or isolates a node.
  Stop/monitor can resolve disabled rows. Unknown or unusable nodes fail closed, with no default or Mac
  environment fallback. Generic file/git/terminal commands remain default-only;
  non-default rows are chat-only and excluded from their picker. Jump nodes have
  no image attachments or transcript ingest; Darwin nodes also have no heartbeat
  or orphan reaper. The MacBook is the first jump node. The Mac Mini / US
  work-only node remains excluded pending todo 4214. Subscription nodes select
  bots using independent `subscription_tiers` membership and per-tier weights;
  explicit pins without a valid subscription map fail closed and sticky
  ineligible bots re-pool (contract v32).
  See
  `docs/prd/multi-machine-execution.md`.

- **Agents kernel and dual-zone view (todos 4836 / 4858)**: the maintainer publishes one
  versioned kernel tree (`global-instructions.md`, `references/`, `skills/`,
  `bin/`, date `VERSION`, English `CHANGELOG.md`, `KERNEL.sha256`) to
  `/Users/roy/luohy15/.agents/`; each node keeps its own
  `/Users/roy/luohy15/.agents-user/` user zone, and `compose-zones` builds the
  combined `/Users/roy/luohy15/.agents-view/` entrypoint and skills. These
  paths are fixed on every node, including tenant runtimes; install and
  compose create missing base, user, view, and metadata directories
  automatically, while backend-native `~/.claude` and `~/.codex` keep their
  home locations and only link into the view. Namespace selection and the
  `namespace` module are retired. See `docs/prd/module-system.md`.

- **Idle-stop (todo 4407)**: the scheduled worker groups SSH endpoints across
  owners. `vm_config.last_active_at` is runtime activity, not the `last_up`
  readiness cache; a scheduled `vm_command` routine never renews it, so a
  monitor cannot keep a node awake (todo 4754). A routine's `wake_vm` decides
  whether a stopped node is started or skipped, and `vm_config.idle_guard` is an
  argv guard the sweep runs over SSH before hibernating (exit 0 = no own work).
  Apply `migration/4407_vm_idle_stop.sql` and `migration/4754_routine_wake_vm.sql`
  before deployment; see `docs/prd/vm-wake-lifecycle.md` for hibernation
  prerequisites and rollout.

- **Bounded-job retirement (todo 4204)**: the former Codex browser-job API, CLI,
  runner and storage code are removed, and the UI-only Machine module's authoring
  source is removed. Deleting the deployed module is the final step of that
  retirement; after it runs, no Machines panel is live. Legacy
  `task_type=remote_job` deliveries are logged and dropped for one release. The
  physical `retired_remote_job` and `retired_execution_target` tables and data
  are retained, not used as the node registry; no table or data cleanup is part
  of this retirement.

These are the cross-cutting features to be aware of before touching the code. Each has
entity + controller + service + CLI slices, and most have a web panel.

- **Trace** — every notify / chat / worker step carries a `trace_id` and optional
  `from_chat` / `from_topic`. Participants are registered in `run_chat`; TraceView renders
  the waterfall. A public `todo_share` row (`recipient_user_id IS NULL`) makes a
  trace publicly viewable (optionally with a password).
- **Notify (cross-skill)** — `y chat -m "..."` (fire-and-forget, default top-level
  mode) dispatches a message by role, skill or chat ID via the single union route
  `POST /api/chat/message`. A request is dispatch-shaped when it carries any of
  `trace_id` / `from_role` / `from_chat_id` / `role` / `skill` / `force_new`
  (or the deprecated `topic` / `from_topic` aliases);
  only dispatch-shaped requests get the `[trace:… to_chat:…]` prefix, root-role
  rejection, and may create a chat without `chat_id`. A role-free dispatch with
  a trace, exact work_dir and a `<phase> phase` token reuses that same-phase
  worker unless `force_new` is set (`fresh` is only a deprecated alias of it).
  Default target is the DM
  (manager). Trace/from meta is attached on send; short-circuited callbacks back
  to root topics never invoke the LLM. `POST /api/chat/notify` was removed
  outright (todo 3167): every CLI install upgrades in lockstep with the API, so
  no compatibility alias was kept.
- **Todo completion SLA (todo 4279)**: `todo.sla_due_at` is a nullable ISO date
  interpreted in the deployment timezone. Non-pinned creation defaults to high 3d,
  medium/none 7d, low 14d, capped at 14 days. Pin means long-term and clears the
  promise; pending preserves the pin, closed statuses clear it. Unpin and
  `y todo renew` assign a fresh promise; priority edits do not. The authenticated
  list supports `open`, `overdue`, and `sort=sla_due_at`; payloads derive `overdue`.
  `y todo audit` and the admin `todo_sla_digest` daily schedule share read-only
  audit data. Backfill is separate, approval-gated SQL, never automatic. See
  `docs/prd/todo-admission-sla.md`.
- **Private todo sharing (todo 4422)**: an owner grants one todo to one admitted
  user, read-only, with an explicit selection of related notes, chats, and links
  (default empty). Note bodies are sealed snapshots; chats are read live with
  tool results removed; links use the existing content helper. A private grant
  is a `todo_share` row with `recipient_user_id` set; a public
  `/t/:share_id` link is a `todo_share` row with it NULL. `y todo share|unshare|shares|public`,
  `y todo shared` and `y todo shared open <share_id> [--summary|--full]` over
  `/api/todo/share|shares|shared|shared/detail|share/summary|visit|public`. A recipient
  reads one selected note or chat through `y note get <note_id>` / `y chat get
  <chat_id>`: their own route wins and, on 404, `GET /api/todo/shared/item`
  resolves `kind` + `ref_id` (no `share_id`) over their live incoming grants.
  The `share_id` form stays for the Web UI; `y todo get <todo_id>` stays
  owner-scoped and a shared todo opens by `share_id`.
  A todo also carries a globally unique opaque `todo.global_id` (6 lowercase
  hex). Owner routes and `--todo` references accept either the per-user numeric
  `todo_id` or the `global_id` (exact `todo_id` wins), while stored references
  (note/link relations, reminder, calendar, dev worktree/delivery/release, share
  grants) stay numeric. Shared reads resolve a live `share_id` first, then the
  granted todo's `global_id`; the shared payload and `y todo get` expose it.
  Apply `migration/4467_todo_global_id.sql` (additive, guarded unique
  constraint) before deploy; the separate backfill needs user approval.
  A logged-in load of a public todo share records a visit (newest 200). Apply
  `migration/4422_todo_share.sql` before deploy. Todo 4478 merges the former
  public `trace_share` table into `todo_share`: public `/t/:share_id` rows are
  `recipient_user_id IS NULL`. Both audiences select through `todo_share_item`
  under `todo_share.selection_mode` (`all` = every related item, no rows;
  `items` = closed allowlist, 0 rows = none; NULL reads as `all` on public and
  `items` on private rows). Note bodies are sealed per-share snapshots built by
  `share_note_object_key`; public `GET /api/trace/share/note` serves one note
  with the payload's password gate, falling back to a legacy `note_share`
  snapshot. Apply `migration/4478_todo_share_merge.sql` and
  `migration/4478_followup_share_selection.sql` before deploy, then
  `migration/4478_drop_trace_share.sql` and
  `migration/4478_followup_drop_selection.sql` after the deployed public read is
  smoke-verified. The owner share popover manages both audiences;
  missing public selection lists include all related items, empty lists include none.
- **Declared machine wait (todo 4100)**: `y todo hold <id> --on <dependency> --chat <id> [--until +6h]` (with `wait` retained as a hidden alias) stores bounded `todo.machine_wait` on active work and suppresses automatic awaiting claims until lapse, except when the shared idle recheck proves no live work and finds an idle same-trace `chat.needs_attention` checkpoint (todo 4278). That checkpoint enters awaiting with the chat pointer and a reply notice; running work, unknown runtime, release waiters and wakeups still suppress. The declaration clears on a real status change, a new accepted message into the declaring chat, or `--clear`.
- **Role**: every chat has an optional closed `role` (`manager` or `leader`).
  Manager is the singleton root conversation; leader identifies coordinators.
  Skill-only sessions are role-free and resume by chat ID. Legacy topic inputs
  map manager to manager, leader/dev to leader, and other names to skills.
  Historical non-role topics remain unchanged. Transition writes mirror roles;
  runtime manager replacement retains the manager-archived rename.
- **Scheduled chat wakeup (todo 3655)** — `chat_wakeup` kernel table: a durable,
  owner-scoped alternative to a tmux sleep timer for a pure time wait. `y chat
  --chat-id <id> -m "..." --at <+Ns/m/h/d | ISO8601>` registers a wakeup (rejects
  the manager root topic, an untraced target chat, a trace_id mismatch, a past
  due_at, and a due_at beyond the 7-day max horizon); `y chat wakeup list|cancel`
  read/cancel it (cancel only from `pending`). `POST/GET /api/chat/wakeup`,
  `POST /api/chat/wakeup/cancel`. A per-minute worker schedule
  (`deliver_chat_wakeups`) delivers a due wakeup as an ordinary dispatch, reusing
  the todo 3493 outbox pattern (`accept_dispatch` deduped by `event_id=wakeup_id`,
  `pending` → `accepted` → `delivered`); it is a machine event and never
  auto-resumes an awaiting todo. While a wakeup is `pending`/`accepted` and
  `now < due_at + grace`, `check_trace_liveness` treats it as liveness evidence on
  that trace (batched `pending_wakeup_traces` plus the under-lock
  `has_pending_wakeup` recheck), the same way a pending `dev_release_waiter`
  already does; delivery leaves the chat SQL-running, which is itself
  evidence, and once the run finishes a delivered wakeup no longer suppresses.
  A wakeup stuck undelivered past the grace stops suppressing. Live
  `<purpose>-<todo_id>` tmux jobs on the owner's default VM also count (todos
  4063 / 4070): exclude `cc-` sessions and dead panes; a non-shell/non-sleep
  current command or a non-sleep descendant of the pane process counts,
  including shell scripts. Idle prompts and bare sleep timers do not count (a
  timer wrapped in a child shell does). The scheduled refresher probes each
  owner once per pass without waking the VM or changing directory and stores
  the result in `trace_runtime_snapshot`; the watchdog decision path never
  probes, and only a snapshot from the same pass can prove the trace ended.
  A normal Claude Code turn closeout also reconciles its own trace
  immediately (todo 4077): it probes its owner once, upserts the snapshot,
  and runs the same under-lock idle claim as the watchdog (shared builder);
  the five-minute pass stays the abnormal-recovery fallback. Probe errors or
  missing process output are unknown (`runtime_unknown`) and suppress claims;
  valid process output with no tmux panes is empty. The todo list derives the
  same `session | child | tmux | unknown | ended` evidence for its runtime
  line.
- **Note** — `note`, `note_todo_relation`, and `note_share` are host-kernel
  tables. A note has a `content_key` file pointer (relative to Y_AGENT_HOME) plus
  JSON `front_matter`; it is used for plan / requirement / decision / journal
  context tied to todos. The host retains all five share routes, the public
  trace-note renderer, `y assoc note`, and the todo 3041 content-path authority.
  Authenticated note browsing/CRUD is the `note` module; see
  `code/y-module/note/README.md`. File rename refuses a path while any live
  note's `content_key` still points at it (via the backend contract's
  `note_list_at_path`); `content_key` is never auto-fixed.
- **Entity (knowledge graph)** — host owns `entity`, `entity_note_relation`,
  `entity_rss_relation`, API routes and `y entity`; the UI-only `entity` module
  supplies the Entities panel and detail (`code/y-module/entity/README.md`).
- **English correction** — retired by todo 4839 and merged into the English
  module's polish history: non-dismissed `english_correction` rows were copied
  into `english_polish` with `entry_point='chat'` by
  `english/migration/004`, and the host correction routes, CLI subcommands,
  scan service/watermark, storage entity/DTO/repository/service and the
  `english.open` web command are removed. The physical `english_correction`
  table and its migration stay in place; the `english` module owns the
  Translate / Polish / Vocabulary detail.
- **English vocabulary** — host-owned `english_word` inventory of a frequency-ranked
  top-10k list plus captured translate/lookup words and short phrases (1-4 English
  tokens, normalized key, nullable rank, original-casing `display_word`).
  `y english vocab seed` inserts per-user rows from the packaged
  `storage/data/english_words_10k.txt`; scan-and-mark (`unseen` / `known` / `unknown`)
  lives in the English module Vocabulary sub-tab and `y english vocab`
  (`seed` / `list` / `mark` / `ignore` / `import` / `stats`). Captures go to
  `english_word_capture` (unique `(user_id, source, source_ref)`), keep source,
  original selection, result and time, and re-queue the word as `unknown` unless it is
  soft-ignored (`ignored_at` blocks recapture and hides it from list/stats). `/api/inline`
  takes an optional yovy action manifest id, stores it in nullable `chat.inline_action`,
  and captures translate/lookup by that action (legacy clients with no action fall back to
  the preset instruction text); the module translate path uses the owner-bound
  `english_vocab_capture` capability; `y english vocab import --dry-run|--apply`
  previews/applies inline history (module translate history has its own route).
  Tiers 3k/5k/10k are derived from rank.
- **RSS** — two-stage pipeline: admin schedules feed jobs → worker scrapes feed XML →
  downloader prefers the feed-embedded body, page fetch fallback (todo 3900) → storage on S3 (per-activity key). YouTube entry URLs are
  canonicalized to `https://youtu.be/<id>` at ingest and never take the feed-body shortcut, so each video is its own link. A YouTube
  fetch writes title/channel plus Oxylabs `youtube_subtitles` caption cues (`## Subtitles`), at most one discovery POST, no yt-dlp and
  no cookies; a caption error or empty discovery is recorded in content and still finishes `done`. The batch default disables captions
  unless `RSS_YOUTUBE_CAPTIONS` is truthy (the batch grant); interactive `y link fetch` tasks default `captions: true`. `y rss` CLI
  for feeds + items. X feeds (`feed_type='x'`) carry `conversation_id` through stage 1's
  `<y:threadId>`/`<y:postId>` into `link.thread_id`/`link.post_order`, and the feed
  listing keeps one thread contiguous (root first, replies by post id; threads by
  their earliest post). `y rss update <id> --reset-x-since` backfills thread metadata
  onto existing rows. The feed panel and feed-filtered list are the UI-only `rss`
  module (todo 3708, `code/y-module/rss/README.md`); the host keeps the APIs,
  CLI, data, pipelines and the `rss.open` command.
- **Link archive** — S3 is the authority for keys under `lifelog/link/`: `content_key`/`summary_content_key` are the object keys, the API reads them with boto3 (`GET /api/link/content`, `/api/link/tldr`), and API and Worker write through one shared storage service (`storage.service.link_content`) that computes the key, seals tenant objects, enforces the 5 MB cap and applies the overwrite guard. `POST /api/link/content-meta`, `/api/link/from-page`, `/api/link/tldr` and the worker link downloader all use it; `y link fetch` submits an async task and polls, and writes no local content file. A missing object returns `content:null` with `content_status:"missing"`; an S3 failure returns 503, with no VM fallback. Keys outside that prefix (`pages/*.md`, one absolute key) still read from the VM. Payloads over 5 MB are rejected. Local files stay frozen as a rollback copy until the post-deploy deletion; the weekly home bisync must exclude these objects. The Links panel and link
  detail are the UI-only `link` module (todo 3708, `code/y-module/link/README.md`),
  opened through the host `link.open` command; the logged-out public trace keeps
  the host `PublicLinkList`.
- **Link download (todo 4830)** — all link source fetching runs in Worker Lambda
  via `worker/downloaders/sources/` (generic page, WeChat, YouTube, Bilibili; X
  uses the owner's `grok-x` bot through `agent.xai_search.search_xai`, with no
  Jina or cross-owner fallback). The dedicated Zhihu branch is removed and Zhihu
  URLs take the generic page path. `y link fetch` posts `/api/link/fetch`,
  polls `GET /api/link/download/tasks/{task_id}`, and keeps its `--json`/human
  output; `--markdown-stdin` still posts directly to `/api/link/content-meta`.
  Interactive `page`/`lang`/`captions`/`refresh` ride the nullable
  `link_download_task.options` column (`migration/4830_link_download_options.sql`).
  The batch worker keeps `CRAWLER_RATE_LIMIT` concurrency and two attempts per
  item, adds a ~700-second wall-clock budget with self-invoke continuation, and
  keeps 120-second per-item timeouts (270s minimum for Bilibili). Bilibili
  cookies live in owner-shared `link_cookie_state` / `link_cookie_request` tables
  (`migration/4830_link_cookie_store.sql`); the Mac LaunchAgent polls
  `GET /api/link/cookies/pending` and posts
  `POST /api/link/cookies/requests/{request_id}/result` instead of `ssh mac`,
  and the worker resolves the owner cache or requests fresh cookies itself.
- **Reminder** — `reminder` table, `/api/reminder`, `y reminder` CLI. Admin Lambda runs
  `check_reminders` on a schedule and pushes matches through the gateway.
- **Telegram** — private-chat-only webhook (secret verified, non-private chat
  types ignored before any command/chat write; the former forum group and its
  `retired_tg_topic` binding table are retired). Inbound reply /
  selected-quote context is prepended as a `> ` blockquote. `/<chat_id>` and
  `/<todo_id>` prefixes are the shared inbound route
  (`storage.service.reply_route` plus `storage.service.inbound_route`), the
  same as WeChat; a todo prefix resolves to the todo's existing trace chat and
  never creates one. Automatic DM delivery is manager-only.
  Image attachments require a binding on Telegram; WeChat inbound images and
  files ride the shared gateway path instead (`docs/prd/wechat-channel.md`
  "Inbound media"). A private-chat voice note is decoded and transcribed
  through `api.util.gateway_voice` (the same service WeChat uses) and delivered
  as text; a rejection or a music/audio upload gets one explicit reply and opens
  no turn. Non-manager sessions have no Telegram reply path. Their
  detail surface is web. Markdown → HTML
  conversion, root-role callbacks short-circuited at the API layer. Fenced
  blocks tagged `mermaid` / `vega-lite` / `artifact-svg` are stripped to
  `[chart]` / `[diagram]` / `[svg]` placeholders before Telegram delivery. Proactive notices are not this path;
  they use the gateway. See
  [`docs/prd/telegram-delivery.md`](docs/prd/telegram-delivery.md).
- **Gateway** — proactive text (routine alerts, todo awaiting and SLA
  digests, reminders, routine failures, death notices, access notices) goes
  through `storage.service.gateway`. The worker also uses the gateway for
  manager text: it mirrors inputs not from Telegram or WeChat before the run
  and sends final replies for all turns except those from WeChat.
  Preference key `notify_channel` is `wechat`
  or `telegram` (unset means `telegram`). The gateway tries the preferred
  channel, then the other; WeChat counts as available only for the owner's
  active account and peer with a heartbeat younger than 300 seconds.
  `POST /api/gateway/send`, `GET /api/gateway/status`, `PUT /api/gateway/config`,
  and `y gateway send|config|status`. `send` takes optional `reply_chat`: the
  delivered text starts with `/<chat_id> `, and a later `/<chat_id> ` reply on
  either channel returns to that owner chat. An inbound voice note on either
  channel uses one shared service (`api.util.gateway_voice`): fetch, decode to
  16 kHz mono PCM16 (`api.util.voice_transcode`), then transcribe through the
  published `voice` module as the sending peer's own user, so its take lands in
  that user's archive. No `y notify` alias. No schema change. See
  [`docs/prd/notify-gateway.md`](docs/prd/notify-gateway.md).
- **Channel gateway** — the authenticated `gateway` module supplies the panel
  and its API. The built-in `y gateway channels status|bind|unbind` inspects
  Telegram and WeChat bindings, guides binding, and confirms unbinding.
  The host keeps credentials. WeChat unbind and revoke affect only the caller's
  own peer and account; there is no cross-user revoke.
  See [`docs/prd/channel-gateway.md`](docs/prd/channel-gateway.md).
- **WeChat** — one iLink bot account per admitted user. Each user binds their
  own bot from their own `y login` (every QR scan mints a new bot); DMs run in
  that user's manager chat on that user's node. One relay bridge on
  `claude-relay` (`y-agent-wechat-bridge.service`) polls every active account in
  one process, with one thread and cursor per account. Bridge routes
  authenticate with the deployment key `Y_AGENT_WECHAT_BRIDGE_KEY` (empty fails
  closed) and carry an `account`; `POST /api/wechat/bridge/accounts` returns the
  active inventory with per-owner decrypted tokens. Per-account `bridge_hash`
  tokens are retired. Inbound resolves the sender's peer. A `/<chat_id> `
  prefix, after any leading `> ` quote lines, routes to that owner's chat and
  resumes its role, skill, trace and work dir; a miss notices
  `chat /<id> not found`.
  A reply or selected quote is composed by the shared
  `storage.service.inbound_quote` formatter (`[Quoted assistant]` /
  `[Quoted you]`, 500-char truncation, media and unavailable placeholders) and
  reaches `Message.content` the same way as Telegram. An ID-only `svr_id`
  resolves through `wechat_outbox.provider_message_id` (the bridge acks the
  provider message id) or `wechat_inbound.message_id`, filtered strictly by
  `(account, peer, user_id)`; nothing crosses peers or users.
  An image, file or voice item follows the message's route after the target
  resolves: images and files ride the shared inbound media path, and a voice
  note is decoded and transcribed through `api.util.gateway_voice` (as the peer
  owner, so the take is theirs) with one outbox notice per rejection.
  Other text reserves that owner's manager turn. WeChat-triggered manager
  turns reply only through `enqueue_reply` in that peer's outbox, regardless of
  channel preference. Gateway sends that select WeChat enqueue text through
  `notify_user` for the peer owner, with no maintainer gate. A user never
  receives their bot token; only the API and the bridge-key holder do.
  Apply `migration/4400_wechat_channel.sql`, `migration/4404_wechat_multipeer.sql`,
  `migration/4477_wechat_quote_index.sql` and
  `migration/4496_wechat_per_user_account.sql` before enabling the multi-account
  routes and quote resolution.
  See `docs/prd/wechat-channel.md`.
- **Chat markdown** — assistant and user messages render as markdown; no fence
  type renders as a chart. Inline `mermaid`, `vega-lite`, and `artifact-svg`
  rendering was removed in todo 4772 (browser contract v42 → v43), so those
  fences and plain `svg` display as ordinary code blocks with Copy. Visualizations
  are HTML. The channel placeholder rewrite above stays: it protects
  Telegram/WeChat readability, not a renderer.
- **Hot-loadable modules** — a user-owned, versioned domain with optional API/UI/
  CLI/data parts. Canonical source is only at fixed `code/y-module/<slug>/`
  (`/Users/roy/luohy15/code/y-module`, standalone, independent of `Y_AGENT_HOME`):
  `module.json`, import-free `__init__.py`, optional `api.py`/`cli.py`,
  `ui/index.tsx`, optional `entities/`/`repository/`/`migration/`/`tests/`.
  `y <slug>` loads only the same-named local source lazily. HTTP dispatch resolves only the requested slug without resource-path or JSON rewrites. Family Finance replaces Household without aliases (todo 4143); a retained disabled module returns 403, an absent module 404. Published import names replace slug hyphens. `y module publish [<slug>]` builds API+UI
  together only when the canonical checkout HEAD equals that live origin/main tip, verifies hashes and schema preflight, creates one immutable
  `module_version`, and moves the active pointer. API dispatches
  `/api/module/<slug>/*` via a lazy hash-verified per-version sub-app. Web loader
  keeps the `@y/host` browser contract (**v37**, adds the language-aware
  `formatDate` / `formatTime` / `formatDateTime` formatters; v36 added the host-owned
  `useI18n` / `LanguageProvider` i18n runtime; v32 added `Message.files` chips), integrity
  check, and error
  boundary, and mounts required `panel`, optional `detail`, and optional `shell`
  (centre column; one claimant, lowest slug wins). `module_version.ui_surfaces`
  records claims; only `shell` is enforced from the column. Publish is gated on
  `Y_AGENT_MODULE_MAINTAINER_USER_ID` (fail-closed when unset). Per-version
  `dispatch_scope` defaults to `maintainer`; `authenticated` serves any logged-in
  user. `ui_public` is retired and inert (no longer written; no anonymous delivery or dispatch). Module
  owns entities/repos/SQL/hand-applied migrations; host owns auth, sessions,
  dependencies, VM execution. `y module schema-sql` prints DDL only; migrations
  stay expand-only while older versions are rollback-reachable. Kernel tables may
  be referenced; another module's tables may not. Shared tables live in
  conventional `common` (vendored at publish). Rollback/activate change code only;
  delete removes deployed metadata/bytes, not source/tables. No worker half:
  deterministic work is `routine` `vm_command`; judgment stays chat dispatch.
  Backend host contract (`agent.module_host`) is **v50** (v50 adds owner-bound
  `voice_put_speech` / `voice_get_speech` for single speech objects, todo 4857;
  v49 adds owner-bound
  `english_vocab_capture`, todo 4833; v48 adds redundant note-todo relation handling,
  todo 4792; v47 returns the assembled WAV `data` from a fresh
  `voice_finalize_parts`, todo 4700; v46 makes `chat_list`
  `tag` mean the same exact tag on the todo of the chat's trace as the v45
  `trace_tag` alias, one storage predicate, todo 4651; v45 adds the optional
  `trace_tag` filter to `chat_list`, an exact tag on the todo of the chat's
  trace, todo 4651; v44 adds the optional
  `image_input` launch parameter to the dsh patch renderer, todo 4590; v43 adds
  the pure `dsh_patch_render` / `dsh_patch_validate` launch-override capabilities
  of todo 4598; v42 adds owner-bound
  `chat_voice_take_links`; v41 adds owner-bound
  `chat_message_bounds`; v40 adds owner-bound
  `channel_list` / `channel_unbind`; v39 added `user_is_admin`; todo 3627's v18 adds
  owner-bound no-wake VM execution; v19 / v20 are todos 3777 / 3781; v21 adds the
  maintainer-bound `mcp_*` connector capabilities of todo 3796; v22 is its round 2
  loopback OAuth start/complete; v23 adds the private photo object primitives,
  `published_module_json`, and module tag-carrier helpers of todo 3838; v24 adds
  Pillow / pillow-heif to the API runtime for the Photo module, todo 3879; v25 adds
  optional `filenames` to `photo_authorize_get_batch` for attachment downloads, todo 3879; v26 adds owner-bound `dev_worktree_*` and pure `normalize_project_key` / `ProjectKeyError` exports, todo 3941; v27 adds request-owner-bound `bot_config_set_effort_capability`, todo 4067; v29 adds pure `bot_tier_pools(configs)` and nonempty bot tier sets with independent per-tier weights, todo 4103; v33 adds owner-bound `bot_config_set_sub_ref`, todo 4224; v34 adds `execution_target` to `chat_list` rows, todo 4246; v35 adds chunked voice upload, todo 4275; v36 adds explicit unusual-tag acknowledgement and atomic existing-vocabulary-only membership writes, todo 4277; v37 adds `BotConfig.backends`, an ordered list of per-backend connection entries whose first entry is preferred, todo 4349; v38 adds the `pi` backend and up to three connection entries, todo 4357). The tag module owns
  `/api/module/tag/*`, the lazy `y tag` CLI, and the `artifact:tag` panel; the
  host retains the `entity_tag` projection, normalization, carrier sync and
  cleanup, resolver hydration (todo rows carry `updated_at_unix` for client
  sorting), exact-tag filters, coordinated `tag_rename_plan` /
  `tag_rename_apply` (todo 3219), the durable owner-scoped `tag_vocabulary`
  table and `tag_create_vocabulary` (todo 3290), empty-only exact-spelling
  `tag_delete_vocabulary` and vocabulary-aware rename (todo 3397), and the
  `tag.open` navigation adapter. Vocabulary retirement and membership writers
  share a transaction-scoped PostgreSQL owner advisory lock (namespace 3397).
  Per-module ownership, routes, CLI, and rollback hazards:
  `code/y-module/<slug>/README.md`. Contract: `docs/prd/module-system.md`.
  The UI-less `agent` module is the one exception to "domain data only": it
  ships the dsh launch-override bundle (`overrides/launch.yml` + `plugins/*.mjs`),
  owns no table and has no panel, and the host keeps every safety rule around
  it (`agent/src/agent/dsh_overrides.py`; its host-owned plugins are the
  OpenRouter normalization fallback and the cross-model replay repair). Publish
  it after the v44 host (its v43 floor covers the renderer); a prose or plugin
  edit is `y module publish agent` and
  applies at the next dsh launch.
  See `docs/prd/dsh-agent-patch.md`.
- **API latency monitoring** — an outer pure-ASGI middleware records one bounded,
  privacy-safe event per eligible API attempt, including final streaming duration and
  resolved module child-route identity. Host-owned raw/hourly/daily telemetry is
  rolled up and retained by the worker schedule. The `monitor` module reads it only
  through four configured-maintainer-only `api_latency_*` backend contract v10 queries.
- **Voice objects (todos 4165 / 4275 / 4484)**: backend contract v35 replaces
  single-shot upload with request-owner bound `voice_put_part`,
  `voice_finalize_parts`, and `voice_delete_parts`; `voice_get_object` and
  `voice_delete_objects` remain. `storage/service/voice_store.py` stores ordered,
  idempotent parts (up to 300, each 1 MB) in the existing private `Y_AGENT_S3_BUCKET`
  under `voice-parts/<public_user_id>/<take_id>/<index:06d>`. Finalize validates
  the exact part set, offsets, format header, 4,000,000-byte stored total and declared
  duration up to 120s, then pins `voice/<public_user_id>/<take_id>/original`.
  Intake accepts `pcm` (headerless PCM16 mono 16 kHz, even-length parts) or `wav`.
  PCM assembly is capped at 3,999,956 bytes and gains a canonical 44-byte WAV
  header; stored bytes and returned metadata are always WAV. No schema change
  or audio-format column is needed.
  Todo 4484 opens storage to every admitted owner: `voice_store._require_owner`
  re-checks admission live and still derives the key from the request user's own
  public id, so one peer can never resolve another's prefix. `voice` is part of
  the admitted-user base module set (`dispatch_scope: authenticated`).
  Gateway voice input (`api.util.gateway_voice`) feeds it: WeChat and Telegram
  download the channel audio, `api.util.voice_transcode` decodes SILK or
  OGG/Opus to 16 kHz mono PCM16 (4 MB / 120 s caps), and the take is uploaded as
  the sending peer's user. `voice_take` is a module entity, so the host tenant
  field-encryption hooks (`storage/crypto/fields.py`) do not cover its
  `raw_text` / `polished_text` / `label`; audio bytes still seal in
  `voice_store` when the owner is encryption-active.
  Finalize replay returns the same version; reads require that version. Cancel
  deletes all part versions and markers; take deletion also removes the original.
  Bucket privacy/versioning/encryption audits cache successful results for 60s.
  No presigned URLs are issued. Apply a one-day parts lifecycle out of band,
  deploy v35, then publish Voice and Chat together. Old Voice uploads no longer
  work; roll back or disable these modules before rolling the host below v35.
  The module owns take rows, concurrent-operation serialization and transcription.
  Backend contract v47 (todo 4700) returns the assembled WAV `data` from a fresh
  `voice_finalize_parts`, so the module transcribes without re-reading the object
  it just wrote; a replay or lost race omits `data` and the module falls back to
  `voice_get_object`. Part HEAD/GET/decrypt/SHA now run with bounded concurrency
  (results still validated in index order) and the part cleanup runs beside the
  response instead of inside it.
- **Image transport** — API image ingestion stores bytes only under
  `/Users/roy/luohy15/assets/images/`: local writes when available, otherwise SSH-push
  to EC2. Workers SSH-fetch local EC2 paths before Telegram delivery. `Message.images`
  may contain EC2 asset paths or deliberate `http(s)://` pass-through URLs, never new
  `s3://` / CDN refs; legacy `s3://` entries from before 2026-05-17 are warning-skipped.
  Telegram documents use the same local-then-SSH pattern under
  `/Users/roy/luohy15/assets/attachments/` (`Y_AGENT_ATTACHMENTS_DIR`) and reach the
  agent as `Message.files` text, not image blocks.
- **Dev worktrees** — `dev_worktree` tracks active coding sessions. `y dev wt add/rm` +
  `y dev commit` are local-source Dev module commands, as is `y dev release`.
  Dev owns `/api/module/dev/worktree{,/list,/detail,/by-name,/update,/remove}`
  and its UI. The host retains the table/service and resume-advice lookup, six
  owner-bound v26 `dev_worktree_*` capabilities, and `/api/dev-worktree/*`
  compatibility adapters for in-flight old CLI/UI clients. Active lists without
  a limit are unbounded; removed/all default to 50; positive limits are honored
  and nonpositive limits return 422. Deploy the v26 host, land canonical module
  source, publish the API-bearing Dev version and verify parity before retiring
  the built-in CLI. Do not disable Dev or roll back to UI-only Dev or a pre-v26
  host while new clients depend on it; recovery needs an authorized coordinated
  source/CLI restoration or an API-bearing version. PID and session state live under
  `/tmp/dev-sessions/<name>/` so multiple worktrees coexist. For a root uv project
  (root `pyproject.toml` + committed `uv.lock`), `y dev wt add` provisions a
  worktree-local `.venv` via `uv sync --locked` after the repository hook and
  refuses to keep a legacy shared `.venv` symlink. Repository hooks must share only
  non-environment assets (credentials, `node_modules`, `migration`, datasets); they
  must not link `.venv`. Existing worktrees created before this behavior need a
  one-time local repair (`rm .venv && uv sync --locked` in the worktree) or
  recreation. The `dev` module reads worktree history through its own API in its detail
  view (`code/y-module/dev/README.md`). Release APIs, state, worker recovery and
  outbox remain host-owned; only the release CLI moves.
- **Publication ownership** — `dev_release` holds one persistent publication slot per
  canonical project (`host/owner/repository`, normalized from the checkout's GitHub
  `origin` by `storage/project_key.py`; never per worktree, branch, environment or
  module slug). `/api/dev-release/*` + `y dev release` claim / check / hand off /
  delegate / take over it. Each transition runs in one locked transaction (`INSERT ...
  ON CONFLICT DO NOTHING` then `SELECT ... FOR UPDATE`) and must carry the expected
  generation, the current claim id and a caller-generated `request_id`; the slot row
  is never deleted, so a stale request can never resurrect old ownership. Enforced:
  competing *claim acquisition* is impossible, transitions are serialized, one account
  owns a claim, one publisher may be delegated, and release / publisher replacement /
  takeover require recorded evidence. Not enforced: git, `y dev commit`,
  `y module publish`, deploy scripts, CI and already-running jobs are unchanged and
  cooperative, and `check` is a point-in-time observation, not a lease. There is no
  expiry, no heuristic release and no local fallback -- an unreachable API is an error,
  never a successful claim. An already-authorized coordinator does not retry a claim in a
  loop: `y dev release enqueue` is one atomic acquire-or-enqueue that either grants the
  slot or registers a durable waiter receipt (`dev_release_waiter`) in a bounded FIFO on
  the slot. Queue edits are ownership-neutral (they never move `generation`, so they
  cannot invalidate a publisher's in-flight release); a release grants the queue head in
  the *same* transition, so no free window exists for a direct claim to cut in, and a
  direct `claim` is refused outright while waiters are pending. The grant writes a wakeup
  event on the receipt in that same transaction; delivery goes through the
  `chat_service.accept_dispatch` primitive after commit, is deduplicated by event id, and
  is retried by the `recover_release_grants` worker action on an enabled two-minute schedule.
  Delivery is at-least-once, a stale grant is suppressed rather than reported as live, and
  a failed wakeup never expires or reassigns the claim.
- **MCP connectors (todo 3796)**: owner-scoped remote HTTPS (Streamable HTTP) MCP
  servers for Claude Code-backed sessions, Alpha Vantage as the first preset. Host
  owns connector state, central write-only credentials stored as plaintext (static
  headers, OAuth client, OAuth tokens with single-winner refresh; no encryption at
  rest), standards-based OAuth whose RFC 8252 loopback redirect
  (`http://127.0.0.1:<port>/callback`) is caught by `y mcp connect` and completed
  through the authenticated module (no anonymous callback route), public-only
  egress, and the runtime: the worker (`agent/mcp/launch.py`) mints a per-launch grant plus snapshot of
  enabled, validated, explicitly approved tools, stages a stdlib stdio adapter and
  `--strict-mcp-config` into protected per-launch files, and the adapter talks only to
  the launch-scoped tools-only gateway `POST /api/mcp/runtime/<launch_id>`. Policy
  edits apply at the next process launch (fresh or resume), never to a running
  process; stop / end revokes the grant. Management and every launch are gated on
  the configured maintainer (`Y_AGENT_MODULE_MAINTAINER_USER_ID`, needed on API
  and worker); connectors of any other owner are skipped as `maintainer_required`.
  Connector failures are isolated and surface as sanitized closed codes
  (`last_test_error_code`, launch status). The maintainer-only `mcp` module is the
  web/CLI management surface over v22 `mcp_*` host capabilities
  (`code/y-module/mcp/README.md`). Requirements: `docs/prd/mcp-connectors.md`;
  deployment order (manual DDL before host) and env: `docs/mcp-connectors.md`.
- **Email / Calendar** — multi-account Gmail sync: per-account IMAP app passwords live
  in the `email_account` table (`y email account add/list/rm`), `y email sync-gmail`
  fans out over all registered accounts, and `y email send` sends via Gmail SMTP
  (preview + fingerprint `--confirm`, no retry, local duplicate ledger). The email
  module owns the local-source `y email` CLI; the host keeps tables, HTTP routes,
  credentials custody, the per-account sync route, and the tag carrier.
  `email.account` tags each row with its source address (filterable via `?account=` /
  `--account` / the EmailList dropdown).
  Full-stack calendar events with timezone-aware filtering. Finance domain views and
  CLI live in the finance module (`code/y-module/finance/README.md`); legacy physical
  column `vm_config.finance_config` remains intentionally for a later contract.
- **Bot usage (todo 4570)** — the relay is decommissioned; every bot talks to its
  provider directly and the host measures usage itself. `model_request_usage` is
  the append-only request ledger (public `user_id`/`chat_id`, text
  `source`/`basis`/`backend`/`model`, nullable counters, `duration_ms` (locally
  derived for transcript rows, todo 4577), `cost_usd`, `cost_basis`
  `real|estimated|unknown`, unique `(source, request_id)`, `ON CONFLICT DO
  NOTHING`), written write-through by Claude Code transcript uploads
  (`transcript_request`), Codex/agy/dsh result turns
  (`result_turn`), and inline HTTP backends (`local_http`, from the worker's
  `_run_inline` usage dict). `model_usage_window` is the merged
  `hour|day` rollup the Bot Usage views read (unique `(user_id, grain,
  window_start, source, model)`; `window_start` is the local bucket in UTC;
  `all_tokens` computed in the payload; replaces `retired_model_usage_daily` /
  `retired_model_usage_hourly`). One adapter writes each source: OpenRouter
  Analytics (`OPENROUTER_MANAGEMENT_KEY`, hour grain re-bucketed locally,
  `basis=provider_aggregate`, `cost_basis=real`) owns `openrouter`; the ledger
  rollup (`storage.service.model_usage_backend.sync_backend`,
  `basis=ledger_rollup`) owns `deepseek`, `agy`, `inline` and a transitional
  legacy `relay` pipe. Cost estimates come from the public OpenRouter catalog
  (`storage.service.model_pricing`, 10-minute cache); an unresolved model or
  agy stores NULL cost with `unknown`. One canonicalizer
  (`canonical_usage_model`) turns every recorded id into the bare catalog id,
  including a static provider-native alias (todo 4727: Baseten's
  `deepseek-ai/DeepSeek-V4.1-Flash-1017-Fast`, with or without the vendor
  segment, and Fireworks'
  `accounts/fireworks/{routers,models}/deepseek-v4p1-flash-1017[-ultrafast]`
  path ids, matched by full id or trailing slug, merge into
  `deepseek/deepseek-v4.1-flash-1017`), so one model is
  one row; stored
  historical rows are never rewritten. Owner overrides live in the
  `model_pricing` preference (todo 4785: `aliases` and `provider_prices`,
  managed by `y usage pricing show|set|clear`): a configured alias is matched
  case-insensitively on the full id, vendor-less id, or Fireworks slug and
  wins over the built-in `PROVIDER_MODEL_ALIASES` table, and a configured
  price overrides the built-in `PROVIDER_PRICES` entry for the same `(source,
  canonical model)` before the OpenRouter catalog. Malformed config is ignored
  with a warning on read and rejected on write. The five-minute worker sync, `y usage
  sync`, and the authenticated background API sync share one service; `y usage
  backfill [--days]` pulls OpenRouter history. Live's run rate is window-derived
  in the host: `GET /api/usage/rate` / `y usage rate [--json]` sum the current
  local hour's `model_usage_window` hour rows into `{rpm, tpm, requests,
  tokens, window_minutes, observed_at, last_synced_at}`, dividing by elapsed
  minutes floored at 1, with no relay, credentials, or external call on the
  read path. Subscription limits stay on
  `subscription_limit_attempt` / `subscription_limit_observation` with the
  latest successful attempt derived at read time (`usage_limits_latest` is
  gone). `GET /api/trace/usage` and `y todo usage` overlay a read-time
  OpenRouter session aggregate (real cost plus request coverage per chat) on
  the transcript counters; a missing key, provider error, zero rows or a
  window over the 31-day session limit falls back to transcript-only, and
  nothing is stored. Deployment passes `OPENROUTER_API_KEY` (inference, voice
  transcription and balances) plus `OPENROUTER_MANAGEMENT_KEY` (Analytics) to
  API and worker. See `docs/prd/bot-usage.md`.
- **Bot resolution (todos 4578 / 4588 / 4643 / 4727; advisory only)**: a new chat's bot
  is never chosen implicitly, and no creation path calls resolution code. Without
  `--bot` it keeps the worker default, which is the tier2 `deepseek` bot (dsh
  preferred, `claude_code` second; the old `deepseek-dsh` row is deleted). A
  dispatcher that wants the policy route runs `y bot resolve` (new chat metadata
  `--role` / `--skill` / `--trace-id` / `--on`) and passes the printed name as
  `--bot` while omitting `--tier`. The policy row is three bots,
  `{"default": "deepseek", "fast": "deepseek-fast", "slow": "deepseek-slow"}`,
  and the chat's trace alone picks one: an open todo tagged `urgent` resolves
  every new chat on that trace, including an unclassifiable traced skill worker,
  to `fast`; `not-urgent` resolves to `slow`; and no tag, no trace, a closed todo
  or an unreadable todo resolves to `default`. `urgent` wins when a todo carries
  both tags, and the tags are the only urgency/slowness signal: only the user's
  explicit request puts one on a todo, never an agent's guess. The chat class
  (`manager` / `leader` / `dev` / `interactive`) no longer selects a bot:
  `manager` tagless gets `default`, and `class` survives only as diagnostics in
  `y bot resolve --json` and the preview. Existing chats keep their stored bot,
  so a tag affects new chats only.
  `storage/src/storage/service/bot_resolution.py` holds the validator,
  classifier and `resolve_new_chat`; the API preview is
  `GET /api/chat/bot-resolution` and carries `bot` / `source` / `class` / `tag` /
  `policy`. Advisory guards: a stored bot/backend,
  explicit tier/effort/backend, a subscription node or an explicit bot differing
  from the recommendation yields no recommendation. **The worker keeps no
  selection or routing logic**; it runs the stored bot or the default pool.
  Image input is not a routing or creation input: the dsh default reads an
  attached image through its own `read_image` tool (todo 4590), with no
  capability-aware selection, manager special case or image-specific creation
  fallback. An absent, legacy (`speed`/`nitro`/`speed_when`/`nitro_for`, or the
  superseded two-bot row) or malformed (not exactly `default` + `fast` + `slow`)
  policy disables resolution, and a missing or disabled route bot fails open to
  `deepseek`. `y bot policy show|set|clear` manages the row, and deleting it is
  the kill switch. `model_pricing.strip_routing_suffix` drops an `@preset/<slug>`
  so route-2 usage keeps the real model id.

## Agent Runtime

The repo no longer contains an in-process agent loop — the worker shells out.

- **Backends** — agentic CLIs are `claude_code`, `codex`, `pi`, `agy`, and `dsh`. Claude Code
  lives in `agent/src/agent/claude_code.py`; Codex lives in `agent/src/agent/codex.py`
  (restored in todo 4304 on Codex CLI `exec --json`).
  A codex bot must set `base_url` and `api_key`; the key is `OPENAI_API_KEY`, not an argv
  flag. The thread id is `chat.external_id` and later turns resume it. The worker
  deployment sets `Y_CODEX_HARNESS=app-server`, which runs one `codex app-server
  --listen stdio://` per turn behind the stdin pipe, where a steer is a `turn/steer`
  request and the turn keeps running (todo 4476). On the fallback `exec` harness
  (`Y_CODEX_HARNESS=exec`, or unset) there is no live input channel: a message sent
  while the turn runs ends it, and the continuation resumes the thread with that
  message. The app-server launch
  writes `initialize` + `thread/start|resume` and appends `turn/start` once the thread
  id is observed; its staged private `CODEX_HOME` reproduces `exec --ignore-user-config`,
  stages only that thread's rollout so a cold launch never backfills the node's whole
  session history, and copies the rollout back to `$HOME/.codex/sessions` at teardown. `pi`
  (`agent/src/agent/pi_cli.py`, pi.dev 1.5.2) uses
  `anthropic-messages`, a per-launch merged `y-<bot>` models.json provider, and
  `Y_PI_API_KEY` in the environment. It runs `pi --mode rpc` behind a
  `tail -f` stdin pipe: setup writes `get_state`, `set_steering_mode all` and the
  launch `prompt` as JSONL commands, and a steer appends one `steer` command
  instead of ending the turn. Its session id is `chat.external_id`, read from the
  `get_state` response (RPC mode has no session header); only matching work dirs
  resume. `agent_settled` means no retry, compaction or queued message remains:
  the tail retires the run's inputs and tears the long-lived session down.
  `agent_end` is accepted only at clean exit without a retry. Pi usage and effort
  mapping are not implemented. `agy` (`agent/src/agent/agy.py`, Antigravity CLI
  1.5.17) runs `agy -p --output-format stream-json` on the node's own Google
  login: no relay, no API key. Its model id is the plain slug (`gemini-4-neon`)
  and reasoning effort is a separate `--effort` flag (low through xhigh, no
  max); a suffixed model id such as `gemini-4-neon-low` conflicts with it.
  `chat.external_id` is the
  `init` conversation id and later turns resume `--conversation` only when the
  work dir matches; a steer ends the running turn and closeout relaunches the
  conversation. Teardown reaps the pane's process group (see "Detached execution
  on EC2"), because `agy` ignores SIGHUP, and its SIGTERM flush of
  `status: ERROR, finished_reason: interrupted` after an accepted steer is the
  expected end, not a turn failure. `result.usage` totals the whole
  conversation, so per-turn rows
  store the reduced delta. agy is row-only: it is not in `AGENTIC_BACKENDS`
  connection entries (which require `base_url`), the resume gate, or the
  context-window badge, and it refuses image input. `dsh` (`agent/src/agent/dsh.py`,
  DeepSeek Harness 0.2.2-rc.5, todo 4579) runs
  `dsh --profile headless --patch <file> --json -` with the prompt on stdin.
  The launch patch (launcher flag, before `--json`) selects provider
  `deepseek-official`, the model, and reasoning effort. The dsh bots accept
  `y chat --effort low|medium|high|xhigh|max`; no explicit effort means `high`
  (todo 4616). An OpenRouter-routed launch patches the `llm-deepseek` route row
  with `thinking: disabled` and `reasoningEffort: off`, because dsh's own
  schema accepts only `off|low|high|max` and OpenRouter rejects an enabled
  thinking block without `budget_tokens`; the exact level instead rides the
  `dsh-openrouter-usage` plugin config as host-rendered
  `thinking: "adaptive"` + `effort`, and the plugin rewrites each outbound
  Messages body to `thinking: {type: adaptive}` with `output_config.effort`
  (no-op when that config is absent or the level invalid, so either
  host/plugin deployment order degrades to no thinking, never a 400). The
  official DeepSeek route keeps dsh's native shape and maps `medium` to `high`
  and `xhigh` to `max`. On the stream side a `thinking` event is buffered onto
  the next committed message instead of becoming an empty assistant bubble.
  The launch patch text and the four module-owned Cordis plugins it inserts
  are **not** host-owned source since todo 4598: they come from the `agent`
  module's
  `overrides/` bundle, loaded at each launch and cached per owner for 60s, so
  a prose or plugin change is `y module publish agent` and applies at the
  **next launch** (closeout relaunch, steer-fallback relaunch, or a new chat)
  with no worker redeploy; a turn in flight is never re-patched.
  `agent/src/agent/dsh_overrides.py` still renders every route row itself —
  provider, model, `reasoningEffort` and the `llm-deepseek` /
  `agent-default-model` blocks are host-authoritative and a template naming
  one is rejected — and validates each plugin (closed capability set; no bare
  npm import, dynamic import, `require` or process spawn) before staging it.
  The same renderer enforces the tool scope on **every** launch, module bundle
  or not (todo 4600). dsh has no config-level allow/deny contract, so 16 whole
  base-profile plugin rows are disabled (`TOOL_SCOPE_DISABLED_ROWS`:
  `agent-team`, `subagent`, both in-process spawn providers, `tool-agent-team`,
  `tool-subagent`, `tool-subagent-fork`, `tool-subagent-control`,
  `workflow-ptc`, `tool-workflow`, `tool-jobs`, `jobs`,
  `tool-working-directory`, `tool-goal`, `tool-todo`, `tool-web`). Two rows
  stay mounted because they also register kept tools and are narrowed instead
  (`TOOL_SCOPE_NARROWED_ROWS`): `tool-bash` gains
  `enableRunInBackground: false`, and `tool-fs` keeps `applyPatch: false`
  without touching its `readImage` default, so `read_image` stays; disabling
  `tool-fs` would take `read` / `write` / `edit` / `read_image` at once. Each
  row restates its `name` because the loader warns and skips a non-insert patch
  whose id is unknown or whose `name` does not match the target plugin, and
  because `config` is replaced wholesale while `disabled` merges key-by-key
  (so the bash Windows guard survives, and any base config key must be
  restated). The model surface drops from 24 to 8 tools: `bash`, `edit`,
  `glob`, `grep`, `read`, `read_image`, `skill` and `write` stay; `job_*`,
  `subagent*`, `workflow`, `working_directory`, `create_goal` / `get_goal` /
  `update_goal`, `todo_write`, `web_fetch` / `web_search` go. `bash` no longer
  advertises `run_in_background` and never promotes a timeout to an
  uncollectable job. `LAUNCH_DISABLED_ROWS` also disables `session-title-llm`
  on every launch (todo 4618): dsh would otherwise spend an extra first-prompt
  LLM call (~55 KB body) on a session title y-agent never reads. The NDJSON
  event stream and the steer / usage paths are
  unchanged.
  A missing, disabled or scope-restricted read renders the host-generated base
  patch (route and tool-scope rows only: no banner, no prompt section, no
  prompt, steer or bearer plugin), logged as `dsh_overrides_unavailable`
  rather than failing the launch. The OpenRouter normalization plugin is the
  only *conditional* host-owned fallback: when the module bundle is
  unavailable, or its `dsh-openrouter-usage` plugin is missing or invalid, the
  host substitutes its own copy of those bytes (staged as
  `cc-<chat_id>-openrouter.mjs`) so an OpenRouter-routed turn does not fail on
  null cache counters. The cross-model replay repair (`dsh-replay-repair`,
  staged as `cc-<chat_id>-replay.mjs`) is
  host-owned *unconditionally* (todo 4599): every launch, on both routes and
  the base patch, carries the host bytes, replacing a bundle-declared copy, and
  drops assistant thinking blocks whose `signature` the replay cannot provide,
  so a session resumed after a bot model change no longer fails with
  `Invalid Anthropic Messages API request`. An invalid
  bundle keeps the renderer's long-standing behavior: invalid prose skipped,
  each valid plugin kept, logged as `dsh_overrides_invalid`. The worker reads
  the active version's `api.zip` from the shared bucket honoring that version's
  `dispatch_scope` (the maintainer's row for an admitted non-maintainer;
  sha-verified, `overrides/*` only, module code not executed), so a version
  published to `authenticated` reaches another owner's launches while the
  `maintainer` default stays private.
  One plugin, the bundle's `dsh-openrouter-usage` (staged as
  `cc-<chat_id>-openrouter.mjs`), wraps the turn's fetch and rewrites
  OpenRouter's null `cache_read_input_tokens` /
  `cache_creation_input_tokens` to 0 on that route's Messages event stream
  (dsh still rejects null through 0.2.3-alpha.3). The same plugin also supplies
  what the dsh adapter drops on that route (todo 4597): it adds
  `x-session-id: <chat_id>` to every Messages request (the same key todo 4585
  sets for claude_code, so `y todo usage` can group the chat's provider cost)
  and appends each billed request's reported `cost` to a per-chat spool
  `/tmp/cc-<chat_id>-openrouter-cost.jsonl`. `session_id` / `cost_file` are
  host-rendered plugin config; `dsh_openrouter.install` truncates the spool at
  every launch, and closeout reads it so the turn's step rows carry the real
  total (`cost_basis='real'`, apportioned by billable tokens) instead of a
  catalog estimate. The provider route, request shape and cache accounting are
  otherwise unchanged.
  Another bundle plugin, `dsh-bearer-auth` (staged as
  `cc-<chat_id>-bearer.mjs`, todo 4727), covers what dsh's
  `deepseek-official` route lacks on Baseten: dsh's api-key resolver sends only
  `x-api-key`, and `https://inference.baseten.co` reads only
  `Authorization: Bearer` (measured 2026-12-11: `x-api-key` alone 401, a Bearer
  header alone or the two together 200). The plugin wraps the turn's fetch and,
  for a request that already carries `x-api-key` and no `authorization`, adds
  the Bearer token derived from the launch's own `DEEPSEEK_API_KEY`; every other
  request passes through untouched, so the OpenRouter Messages mount and the CC
  relay keep their behavior. It is inserted on both routes, changes no route
  row, base URL or existing header, and has no host fallback copy: without the
  module bundle a Baseten launch still fails with 401.
  The env carries
  `DEEPSEEK_BASE_URL` (Anthropic Messages root),
  `DEEPSEEK_API_KEY`, `DSH_HOME` (absolute default `/Users/roy/luohy15/agent/dsh`,
  overridable through `chat.launch_env`) and `DSH_PERMISSION_MODE=danger-full-access`.
  Its NDJSON
  events are `session` / `status` (turn/step, usage on `step_end`) /
  `thinking` / `text` / `tool_call` / `tool_result` / `final` / `error`;
  `chat.external_id` is the session id and resume requires the same work dir.
  Every event but `final` is bounded to 8 KiB per string and flagged
  `truncated` when cut, so assistant text is held and replaced by the lossless
  `final.text`, and a cut tool payload carries a
  `[dsh output truncated: 8 KiB json cap]` marker (todo 4618).
  Step usages are summed into the turn delta in `chat_request_usage`, and each
  step is one `model_request_usage` row (the turn-level ledger row is
  suppressed to avoid double counting). dsh reports per-step counters only
  (`inputTokens` / `outputTokens` / `cacheReadTokens` / `cacheWriteTokens`)
  and no context window, so since todo 4601 closeout sets `chat.context_window`
  from the `model_context_window` row of the model the turn resolved (the
  Codex fallback), independent of whether step usage survived or the turn
  errored: a model with no row leaves the window unset rather than guessing,
  and a query error is logged and leaves it alone. The badge numerator is the
  final step's prompt-side counters (input + cache read + cache creation,
  never output), an **approximation**: headless dsh sums a step's committed
  message with any retried attempts, so a retried step reads high. dsh does
  have an exact prompt meter (`dsh-token-meter`, what its ACP `usage_update`
  uses) that the headless JSON does not emit yet; when it does, that numerator
  should be replaced by it. A mid-turn message is delivered live
  through a `--patch`-inserted `y-agent-steer` Cordis plugin staged beside the
  launch patch: it captures the live Agent and calls `agent.steer()` for frames
  y-agent writes into a per-chat `/tmp` spool, so dsh consumes the message at
  its next step boundary and in-flight tool calls finish (todo 4584). Without
  the plugin's `ready` marker (pre-plugin dsh, plugin not booted, or image
  input) a steer ends the turn and closeout relaunches with `--session-id`.
  dsh has no MCP connector support. An attached image is not a native content
  block: y-agent stages it on the node, names the paths in the prompt, and the
  model reads them through dsh's own `read_image` tool (todo 4590). Headless dsh
  builds one text-only user message and the adapter refuses an uncatalogued
  model, so the host emits `llm-deepseek.models` with
  `[{id: <exact request model>, inputModalities: [text(, image)]}]` on every
  OpenRouter launch; the official route keeps dsh's built-in catalog. The
  modality comes from `model_context_window.input_modalities` (NULL reads
  text-only). A turn with images whose model does not declare image fails the
  OpenRouter launch with one error naming the model. Since todo 4618 it
  writes `dsh_request` provenance from the final observed step counters, with
  `observed_at` taken at that `step_end` rather than the turn start, so
  `prompt_tokens()` feeds the resume gate and the handoff reminder. Those
  counters are an approximation (a retried step reads high), and an unobserved
  closeout leaves the previous provenance in place instead of inventing a
  measurement. The badge number itself stays
  `used_tokens() / context_window`, an approximation. dsh participates in the
  three-entry connection cap.
  Both DeepSeek bots (`deepseek`, `deepseek-fast`) carry dsh as their
  preferred connection and `claude_code` as the second, on the same model, base
  and key, so a new chat with no explicit backend pin runs `dsh`; an explicit
  `y chat --backend claude_code` still selects the second entry. Existing chats
  keep their persisted backend, so a dual-entry bot resumes on the entry it
  already ran. The session
  tree lives under `DSH_HOME` and is archived hourly to
  `/Users/roy/luohy15/lifelog/sessions/dsh/sessions`.
  `gemini_cli`, `grok_build`, and the old `pi_cli`
  backend name stay removed (todo 2930). Anything else is rejected instead of falling through
  to `claude_code`. The non-agentic inline backends stay:
  `perplexity` (`agent/src/agent/perplexity.py`, the `px` web fact-check), `openai`
  (`agent/src/agent/openai_chat.py`, `POST /api/inline` and `POST /api/link/tldr`, both using the `inline` bot), and
  the xAI search pair `xai_web` / `xai_x` (`agent/src/agent/xai_search.py`, the
  `grok-web` / `grok-x` bots) which call xAI's native Responses API with the server-side
  `web_search` / `x_search` tool and return `url_citation` sources as `Message.links`.
  All of them run through one shared `_run_inline` in `worker/runner.py`; the search
  mode is encoded in the backend value, not in a bot_config column. The chat's
  `backend` field is persisted and displayed.
- **OpenRouter prefix cache (todo 4585)** — a `claude_code` launch whose resolved
  base URL is the OpenRouter pipe also sets `CLAUDE_CODE_ATTRIBUTION_HEADER=0`
  and merges `x-session-id: <chat_id>` into `ANTHROPIC_CUSTOM_HEADERS`
  (newline-joined, never overwritten). The attribution block carries a per-turn
  nonce in `system[0]`, which breaks OpenRouter's prefix match and its default
  conversation hash; `chat_id` is the per-chat sticky key the removed relay used
  to inject. Official DeepSeek and Anthropic launches stay byte-identical, and no
  explicit `cache_control` is added: provider-side caching is automatic on the
  passed prefix.
- **Detached execution on EC2** — subprocesses run inside `tmux` on the VM. The worker
  SSHes in, tails stdout, and streams JSON events back. `agent/ssh_pool.py` reuses SSH
  connections across monitor passes; `agent/ec2_wake.py` auto-wakes the instance.
  New `cc-*` sessions use `tmux -L y-agent` with `TMUX` unset inside the wrapper;
  liveness, teardown and orphan enumeration also cover the legacy default socket
  during transition. A vanished session without exit status ends as an execution error.
  Teardown captures each pane's PID (its session and process-group leader on
  both sockets) before `tmux kill-session`, then TERMs the groups, escalates to
  KILL, and reports `gone` only when none survives, so a SIGHUP-ignoring backend
  (`agy`) cannot outlive its turn while the next turn starts beside it (todo 4472).
  The orphan reaper matches the stdin-pipe wrappers of `claude_code`, `pi` and the
  Codex `app-server` harness and the direct `stdout`/`stderr` redirect wrappers used by
  `codex exec`, `agy`, and the `dsh` prompt pipe.
- **Lambda hand-off** — since Lambda caps at ~15 min, the worker releases its lease
  before the deadline and re-enqueues itself via SQS; the next invocation picks up the
  existing tail offset. `poll_loop.py` unifies the steer / interrupt polling cadence.
- **Steer** — mid-conversation user messages are delivered to a running Claude Code
  or pi session through a `tail -f` stdin pipe, to a Codex `app-server` turn as a
  `turn/steer` request on the same pipe, and to a dsh turn through its staged
  `y-agent-steer` plugin, which consumes the message at the turn's next step
  boundary. A dsh turn without that plugin (no `ready` marker), and the
  `codex exec` / `agy -p` harnesses, have no live input channel: a steer ends
  the running turn and the closeout continuation resumes the same thread /
  `--conversation` / `--session-id` with the message as the next prompt.
  `y chat stop` is the explicit interrupt path; an interrupt watchdog thread
  also fires during LLM waits. Switching a running chat's bot is stop then
  resend: `y chat stop <id>`, wait for the run to close out (up to ~10s), then
  `y chat --chat-id <id> --bot <name> -m "..."`. A `--bot` carried into a turn
  that is still running does not move that turn.
- **Context monitor** — per-chat prompt occupancy is tracked from the final
  request. An accepted incoming message gets a `[context-handoff-reminder]`
  block once usage crosses `min(50% of the context window, 200k tokens)`,
  clamped below the chat's resume gate by `min(20k, 20% of the limit)` so the
  reminder can arrive before the gate refuses. A settled agentic chat at or above
  `bot_config.resume_context_limit` (else `Y_AGENT_RESUME_CONTEXT_LIMIT`,
  default 100000) turns read-only: there is no automatic restart or summary
  rollover, the session or its manager hands off to a new chat from durable
  state. The user also gets one gateway notice per user-facing chat on the
  first accepted message at 85% of the gate, naming the handoff command.
  A normally completed turn that settles at or above
  `gate - min(20k, 20% of the gate)` also gets exactly one machine
  `[context-handoff-turn]` dispatch back into its chat, instructing it to
  record durable state and hand off (a leader that holds the claim releases it
  and spawns one successor; any other chat ends with its terminal callback). It
  never fires while another chat on the same trace is running, and
  `chat.handoff_dispatch_at` keeps it to one per chat.
- **Tools** — `agent/tools/` holds shims for `bash`, `file_read/write/edit`, `local_exec`,
  `ssh_exec`. These are surfaced to Claude Code as JSON tool descriptors.
- **Skills** — the agent configuration has two zones under the fixed
  `/Users/roy/luohy15` base: the kernel at `Y_AGENTS_ROOT` (default
  `/Users/roy/luohy15/.agents`) and the user zone at
  `/Users/roy/luohy15/.agents-user`. Each skill
  is a directory with `SKILL.md`; the kernel also carries `global-instructions.md`,
  `references/`, `bin/`, a date `VERSION` (`YYYY.MM.DD`, same-day reissue
  `YYYY.MM.DD.N`), an English `CHANGELOG.md` whose latest heading matches
  `VERSION`, and a `KERNEL.sha256` manifest. The worker resolves `Y_AGENTS_ROOT`
  once per launch as the kernel reference root and a separate combined view root
  `_agents_view_root()` (default `/Users/roy/luohy15/.agents-view`, overridable with
  `Y_AGENTS_VIEW` or `AGENTS_VIEW`). `compose-zones` builds that view: `AGENTS.md`
  is the user-zone `global-instructions.md` first, then the overlay marker, then
  the kernel entrypoint verbatim (user rules take precedence; with no user file
  it is the kernel entrypoint), and `skills/` links both zones' skills with
  kernel names reserved. It creates missing base, user, and view directories,
  skips dot-prefixed view skill cache entries, and points `~/.claude/CLAUDE.md`
  and `~/.claude/skills` at the view; when `~/.codex` exists it also points
  `~/.codex/skills` at the view. A fresh skill preamble names the absolute
  `<view>/skills/<name>/SKILL.md` (never `~`) for Codex/pi/agy, and dsh sets
  `DSH_AGENTS_HOME` to that same view root so Linux host and Mac nodes load the
  same path; Claude Code reads the `~/.claude` links. The CLI `--skill` preflight
  accepts the union of the view, kernel, and user-zone skill directories.
  `check-zones` verifies the installed kernel against `KERNEL.sha256`, the
  composed entry, view ownership/mode, and both zones' skill links, printing
  `version=`, `source_digest=`, and `changelog=`. At a git-tracked maintainer
  source tree with no `KERNEL.sha256`, `COMPOSITION.sha256`, or sibling
  `.agents-sync/KERNEL.sha256`, it validates the source-tree rules and digest
  like `y skills check` and prints `mode=source`; an installed kernel missing
  its manifest still fails. Host `agent/agents_publish.py`
  and built-in `y skills check|export|publish` validate that kernel tree
  (entrypoint, version/changelog match, leak scan from `--denylist` defaulting to
  `/Users/roy/luohy15/.agents-user/private-denylist.txt`, reference closure, no
  symlinks/caches, skipping dot-prefixed cache entries) and publish it as one
  archive under `s3:luohy15/.agents-archive/kernel/` to
  every selected target (`--node`, `--host`, or `--local-target`; default
  dry-run and node `mac`). `--namespace` and `--full-tree` are retired and fail
  with a migration error. Install swaps only `/Users/roy/luohy15/.agents`,
  creates missing base, kernel, metadata, user, and view directories, preserves
  `/Users/roy/luohy15/.agents-user`, refuses a same-version different-digest
  tree, and prints `old_version -> new_version` with changed files. The former
  namespace selection rules, `/api/module/namespace/rules`, and the namespace
  module are retired; see `docs/prd/module-system.md`.

## Key Files

### Data Models (`storage/src/storage/entity/`)

By category (all entities get a Repository in `repository/` and a Service in `service/`;
exceptions noted):

- **Identity / chat**: `user`, `user_access` (admission decision and notice state), `chat`,
  `chat_voice_message` (derived take -> inbound message index, todo 4489)
- **Tasks / time**: `todo` (per-user numeric `todo_id` plus globally unique opaque
  `global_id`, coordinator claim columns `leader_chat` / `leader_claimed_at` / `leader_state`, todo 4080), `calendar_event`, `reminder`, `chat_wakeup` (todo 3655),
  `trace_runtime_snapshot` (worker-written per-owner runtime evidence, todo 4070)
- **Notes / knowledge graph**: `note`, `note_todo_relation`, `entity`,
  `entity_note_relation`, `entity_rss_relation`
- **Link / RSS**: `link`, `link_todo_relation`, `rss_feed`, `pipeline_lock` (RSS scrape
  coordination, no service)
- **English learning**: `english_word` (the legacy `english_correction` table stays in place without a host ORM entity)
- **Per-request transcript usage** (todo 3729): `chat_request_usage`. One row
  per attributed Claude Code request, uploaded from the VM transcript and keyed
  by `(user_id, request_id)`. Read per trace; the latest scan record stays in
  `user_preference` and is not one of these tables. `applied_effort` is filled
  from the transcript's top-level `assistant.effort` when the column is still
  null, and is never overwritten. A Codex row stores the turn delta in the
  counters and the thread total in nullable `cumulative_*` columns, which the
  next turn uses as its delta anchor.
- **Session context analysis** (todo 3844): `chat_context_session`,
  `chat_context_request`, `chat_context_contributor` (one entity file
  `chat_context.py`). One unit per (chat, transcript session), replaced as a
  whole on re-analysis; request / contributor detail kept 30 days, session
  totals longer. Bounded derived metadata only, never bodies.
- **Bot usage** (todo 4570): `model_request_usage` (append-only per-request
  ledger; unique `(source, request_id)`; nullable counters; locally derived
  `duration_ms`; `cost_basis` `real|estimated|unknown`) and
  `model_usage_window` (merged `hour|day` rollup; unique `(user_id, grain,
  window_start, source, model)`; replaces `retired_model_usage_daily` /
  `retired_model_usage_hourly`). Writers are the
  three ledger write-through hooks plus the OpenRouter Analytics adapter and
  the ledger rollup. `model_pricing` estimates cost from the public OpenRouter
  catalog.
- **Subscription limit history** (todos 3717 / 4570):
  `subscription_limit_attempt`, `subscription_limit_observation`. One attempt
  per refresh that actually ran, one account-level observation plus one per
  `window_kind`. The Live snapshot is derived from the newest successful
  attempt; no `user_preference` row is written.
- **Model context window** (todo 4318): `model_context_window`. One global row
  per exact API model id, with a nullable `input_modalities` list (`text,image`,
  NULL reads text-only) that gates the dsh `read_image` catalog row (todo 4590,
  `migration/4590_model_input_modalities.sql`). Codex closeout prefers the window and final-request
  occupancy from that thread's rollout; this table is the badge-denominator
  fallback when the rollout read misses. The badge numerator is that
  final-request occupancy, otherwise the turn delta. dsh closeout also takes
  its badge denominator from this row for the model the turn resolved (todo
  4601), with its final step's prompt-side counters as an approximate
  display-only numerator; a missing row leaves `chat.context_window` unset, as
  it does for Codex. A Codex launch also feeds
  the CLI a per-launch `model_catalog_json` built from the node's bundled
  catalog plus this row: the resolved bundled entry (or, for a CLI-unknown
  slug, the first of `gpt-5.2`, `gpt-5.5`, then any entry except
  `codex-auto-review`, with the first-line identity replaced by the neutral
  Codex CLI sentence — including a `You are Codex, ... based on GPT-N.`
  sentence, remainder kept — and `comp_hash` cleared)
  reports `context_window` = `max_context_window` = the row at 100% effective,
  so the reported window is the real one and auto-compaction starts at 90%. A
  missing row, an exam run, or a dump/staging failure launches unchanged.
  `init_db` creates the table and does not seed it. The daily admin action `sync_model_context_window` adds missing enabled-backend models from OpenRouter, fills a NULL `input_modalities` from the catalog (never rewriting a known value), and reports unresolved IDs. The fifteen initial rows are
  OpenRouter `context_length` values for bot-list models, including
  `gpt-6.1-sol` = 1050000, plus alias rows `opus[1m]`, `sonnet[1m]`, `fable`,
  and `deepseek-flash`. `grok-4-1-fast` has no row. No row leaves
  `chat.context_window` unset.
- **Dev / trace**: `dev_worktree`, `dev_release`, `dev_release_waiter`
- **Todo sharing** (todo 4422): `todo_share`, `todo_share_item` (`entity/todo_share.py`),
  `todo_visit` (`entity/todo_visit.py`)
- **API telemetry**: `api_latency_event`, `api_latency_rollup`
- **MCP connectors** (todo 3796): `mcp_connector`, `mcp_credential`,
  `mcp_oauth_transaction`, `mcp_launch`, `mcp_launch_connector` (all in
  `entity/mcp.py`; one service `service/mcp.py`)
- **Modules**: `module`, `module_version` (identity + immutable API/UI version rows;
  a version also carries its own `dispatch_scope` and `ui_surfaces` (legacy inert `ui_public` column retained), so
  exposure and claimed host slots roll back with the code)
- **Configuration**: `bot_config`, `bot_route_state`, `vm_config` (execution-node
  registry with `platform`, `enabled`, and the retired legacy display column
  `namespace`; legacy physical column `vm_config.finance_config` is intentionally
  retained for a later contract).
  `bot_config` and `bot_route_state` are runtime kernel tables on the worker
  dispatch path; bot *management* is module-owned (see `code/y-module/bot/README.md`).
- **Email**: `email`, `email_account`
- **Base / DTO**: `base.py`, `dto.py` (Message, BotConfig, VmConfig structures)

### API Routes (`api/src/api/controller/`)

Grouped by feature area:

- **Auth / core**: `auth.py` (Google OAuth → JWT), `access.py` (verified-email
  application; maintainer-only list, approval and inventory), `chat.py` (create + SSE streaming +
  stop + steer + trace read-state + public share read + the union send/dispatch
  route `POST /api/chat/message` + host `GET /api/chat/bot-options` + the
  registered-wakeup routes `POST/GET /api/chat/wakeup` + `POST
  /api/chat/wakeup/cancel` (todo 3655); browse
  `list` / `content` and share *creation* are module-owned), `trace.py`
  (listing, share, lookup by chat_id, and `GET /api/trace/usage`, the per-trace
  token/request aggregate, todo 3729), `git.py` (status/diff/discard, VM
  execution via `agent.vm_command`), `terminal.py` (shell exec)
- **Tasks / notes**: `todo.py`, `todo_share.py` (private grant, incoming/outgoing
  lists, shared detail, visit, public history), `reminder.py`, `calendar_event.py`, `note.py`
  (five host share routes and sharing helpers only), `entity.py`,
  `entity_note_relation.py`, `entity_rss_relation.py`
- **Chat resume gate** (todo 4092, todo 4447): admission and worker block a resumed over-limit agentic chat (`claude_code`, `codex`, `pi`, `dsh` with a persisted session handle) only when its trusted final-request measurement is strictly older than `Y_AGENT_RESUME_WARM_WINDOW_SECONDS` (default 300; `0` disables the grace period; invalid values use 300). Unknown or future timestamps do not refuse. The measurement is each backend's own final request: Claude `main_request`, the Codex rollout's `last_token_usage` with that line's `timestamp`, Pi's assistant `usage` with `timestamp + durationMs`, and dsh's final observed `step_end` counters (`dsh_request`, approximated: a retried step reads high). The limit applies to every agentic model: `bot_config.resume_context_limit` overrides `Y_AGENT_RESUME_CONTEXT_LIMIT` (100000, 0 disables the token gate). The generic handoff reminder fires at `min(50% of the context window, 200k tokens)`, clamped below the gate by `min(20k, 20% of the limit)` so it can arrive before a refusal; the gate's own refusal threshold is independent of that reminder. On an existing-chat dispatch the advisory `handoff_warning` also covers a `leader`/`manager` target when the sender is a human or manager dispatch, never a worker callback, and the user gets one gateway notice per user-facing chat on the first accepted message at 85% of the gate. Pi persists no context window, so it has neither reminder nor badge.
- **Content pipelines**: `link.py`, `link_todo_relation.py`, `rss_feed.py`, `email.py`,
  `english_word.py` (`/english/vocab`),
  `model_usage.py` (window reads `model-daily` / `model-hourly` /
  `daily-totals`, the window-derived `rate`, the bounded `limit-history`,
  `model-activity`, the sync
  endpoint, and the transcript ingest routes
  `POST /api/usage/requests/resolve`, `POST /api/usage/requests`,
  `POST /api/usage/requests/ingest-run`, todo 3729;
  context analysis upload / owner-scoped read `POST/GET /api/usage/context`,
  todo 3844).
- **Modules**: `module.py` (list / versions / publish / activate / rollback / enable /
  disable / delete / bundle); module-owned domain routes are dispatched under
  `/api/module/<slug>/*` by `api/module_runtime/` (not a built-in controller per
  domain). Per-module route inventories live in `code/y-module/<slug>/README.md`.
- **Infrastructure**: `gateway.py` (`POST /api/gateway/send`, `GET /api/gateway/status`,
  `PUT /api/gateway/config`), `telegram.py` (private-only webhook, bind/unbind, routing),
  `mcp.py` (the
  launch-grant-authenticated runtime gateway only; management and OAuth completion
  are the `mcp` module over `mcp_*` host capabilities), `vm_config.py` (owner-scoped
  node list/upsert, enable/disable, guarded delete; responses omit SSH keys),
  `dev_worktree.py` (supported compatibility worktree routes),
  `dev_release.py` (publication slot: detail / list / claim /
  check / release / handoff / publisher / takeover, plus the waiter queue:
  enqueue / cancel-waiter / waiters)

### Agent (`agent/src/agent/`)
- `claude_code.py` — spawn `claude -p`, stream-json parser
- `detach.py` — shared detached-tmux launch skeleton (`DetachBackendSpec`)
- `chat_target.py`: strict node resolution, cached `NodeTarget` layouts, SSH jump
  transport and target-aware stop teardown
- `perplexity.py`, `openai_chat.py`, `xai_search.py` — inline single-shot (non-agentic)
  backends; `xai_search.py` serves both `xai_web` and `xai_x`
- `config.py` — provider factory, bot/vm config resolution
- `module_host.py` — backend host contract for modules (`BACKEND_CONTRACT_VERSION = 49`:
  `session`, `run_vm_command` with work_dir/stdin, `cli_user_id`, external-table
  protocol, plus request-scoped `bot_config_*`, `chat_*` with optional
  `sort_by`/`sort_order`, `note_list_at_path`, owner-bound `note_*`, `tag_*`
  (including `tag_create_vocabulary`, `tag_delete_vocabulary`,
  `tag_rename_plan` / `tag_rename_apply`), `english_vocab_capture`,
  `dev_worktree_*`, pure `normalize_project_key` / `ProjectKeyError`,
  fixed `api_latency_*`, and configured-maintainer-only `mcp_*` capabilities; `tag_get` todo rows include `updated_at_unix`; time-range
  allowlist includes `describe_time_range`)
- `mcp/`: host MCP connector runtime (todo 3796): `egress.py` (public-only HTTPS),
  `oauth.py`, `client.py` (tools-only Streamable HTTP client), `manager.py`
  (connect / loopback complete / refresh / discovery), `gateway.py` (launch-scoped runtime
  boundary), `launch.py` + `staging.py` (per-launch grant and protected staging),
  `adapter.py` (stdlib stdio adapter staged with each launch). Modules never import it.
- `vm_command.py` — the local/SSH VM execution primitive; `module_host.run_vm_command`
  delegates to it after owner validation, and host `note.py` / `git.py` / `link.py`
  import it directly
- `ssh_pool.py`, `ec2_wake.py` — SSH connection reuse, EC2 wake-on-demand
- `poll_loop.py` — steer / interrupt polling
- `tool_base.py`, `tools/` — tool descriptors (bash, file_{read,write,edit}, local_exec,
  ssh_exec)
- `skills.py` (if present under agent root) — discover local skills

### Worker (`worker/src/worker/`)
- `runner.py` — `run_chat()` is the main entry: loads chat, resolves config, starts
  detached subprocess, runs post-hooks (telegram reply, plan → todo note, trace
  registration). `_start_detached` handles Lambda lease + handoff. Every Claude Code
  launch runs `agent.mcp.launch.prepare` (MCP launch grant + staged strict config).
- `tasks.py` — Celery task `process_chat()`
- `monitor.py` — tails detached process stdout, flushes to DB; on a normal
  closeout it calls the session-end reconcile (todo 4077)
- `session_end.py` — `reconcile_session_end`: one owner probe, shared idle claim
- `steps/`: RSS feed fetch, link batch download,
  publication-grant wakeup recovery (`recover_release_grants`), registered
  scheduled chat wakeup delivery (`deliver_chat_wakeups`, todo 3655)
- `downloaders/` — in-process source fetchers (`sources/`: page, WeChat, YouTube,
  Bilibili, X via `grok-x`); `steps/batch_download_links.py` runs them inside
  Worker Lambda with no SSH/EC2 path
- `link_downloader.py`, `process_manager.py`
- `handler.py` — Lambda SQS event handler (in worker root)

### Web Frontend (`web/src/`)
- `App.tsx` — multi-panel layout; `host/artifacts.ts` resolves the shell slot
  (logged-out → host; loading → wait; `shell` claimant → module; else
  `ChatFallbackView`)
- Host chat leaves: `HostMessageView.tsx` (≤300 lines), `ChatFallbackView.tsx`,
  `ChatSnapshotView.tsx`, `ShareView.tsx`, right-drawer `ChatList.tsx`. Live
  conversation / Files / Notes panels are module surfaces
  (`code/y-module/{chat,file,note}/README.md`).
- `FileViewer.tsx` — special/public tab shell + module `detail` mount; file
  selection via `file.open` / `file.close` / `file.search` (`utils/fileHost.ts`)
- `TraceView.tsx`, `PublicTraceApp.tsx` (`/t/:shareId`); host `PublicNoteList` for
  logged-out shares
- `host/commands.ts`, runtime-loaded `todo` artifact; `TraceView` stays bundled for
  unauthenticated shares
- `PublicLinkList.tsx` (public trace only), `DiffViewer.tsx`,
  `GitPanel.tsx`, `CommandPalette.tsx`,
  `api.ts`, `hooks/useAuth.ts`. English translate, polish, and vocabulary
  are the UI-only `english` module (`code/y-module/english/README.md`);
  Links and RSS are the UI-only `link` / `rss` modules.

### CLI (`cli/src/yagent/`)
- `command_option.py` — root `y` group
- Built-in `commands/`: hybrid `chat` (dispatch/stop/attach/wakeup stay built-in; browse
  falls through), `node` (execution-node registry), `todo` (`share`, `unshare`,
  `shares`, `shared`, `public`), `calendar`, `entity`,
  `reminder`, `rss`, `link`, `access` (`y access list|approve|inventory`),
  `image`, `trace`, `english`, `gateway` (`y gateway send|config|status`), `module`, `assoc`/`unassoc`, `init`/`login`/
  `logout`. Domain groups (`y dev`, `y email`, `y finance`, `y bot`, `y file`, `y note`, …) resolve
  lazily from `code/y-module/<slug>/cli.py`. `y assoc note` stays built-in (3041
  content-path authority). `LazyModuleProxy` uses `module.json` `label` for help.
- `sdk/` — build-time UI SDK (`contract.json`, shims, `build.mjs`, templates);
  `contract.json` is the `@y/host` version source of truth

### Infrastructure
- `template.yaml` — SAM template (SQS, Lambda × 3, S3 + CloudFront, DynamoDB,
  EventBridge schedules for reminders + RSS)
- `samconfig.toml` — deploy config (stack `y-agent`, region `us-east-1`)
- `scripts/deploy.sh`, `deploy-web.sh`

## Auth Flow

Google OAuth → `POST /api/auth/google` (verified identity + admission check) → JWT (HS256) stored in localStorage.
`POST /api/access/request` verifies the Google ID token directly and does not issue a JWT.
Middleware checks the bearer token and admission on protected routes. Exceptions include `/api/auth/*`, `/api/telegram/*`,
public share routes (`/api/chat/share/*`, `/api/trace/share/*`) and
`/api/mcp/runtime/<launch_id>` (authenticated by the per-launch grant instead of a JWT).

## Message Flow

1. User enters prompt via web, CLI, or Telegram → `POST /api/chat` (or a variant).
2. API persists the user message, marks `chat.running=True`, and enqueues to SQS
   (Celery filesystem broker in dev).
3. Worker `process_chat` → `run_chat` resolves the target backend
   (`claude_code`, or an inline backend: `perplexity` / `openai` / `xai_web` / `xai_x`),
   sets up trace participants,
   and either:
   - starts a detached subprocess on EC2 (long tasks), or
   - runs the subprocess inline with streaming output.
4. Subprocess stdout is streamed JSON; monitor writes each chunk as a `Message` to DB.
5. Steer messages (mid-conversation) and interrupts are polled from the chat row.
6. On completion, worker runs post-hooks: Telegram reply, plan-to-note hook, trace
   registration. If a Lambda deadline is near, the worker hands off via SQS to continue.
7. Frontend loads the initial snapshot via REST and then subscribes to SSE
   (`GET /api/chat/messages?chat_id=&last_index=`).

## Commands

```bash
# Install CLI (links the workspace into a tool venv)
uv tool install --force -e ./cli

# Lint the six Python members (root ruff.toml; no per-file ignores)
uvx ruff@0.17.3 check

# Dev API server
cd api && uv run uvicorn api.app:app --reload --port 8001

# Dev web
cd web && npm install && npm run dev   # port 5174+, picks the next free port per worktree

# Dev worker (Celery filesystem broker)
cd worker && uv run celery -A worker.celery_app worker --loglevel=info

# Deploy backend
./scripts/deploy.sh

# Deploy web
./scripts/deploy-web.sh

# Build web
cd web && npm run build

# Cross-skill notify (--topic / --skill / --chat-id are all independently optional)
y chat -m "..." [--role <manager|leader>] [--skill <name>] [--chat-id <id>] [--bot <name>] [--trace-id ...] [--from-role ...]
# Interactive REPL — same `y chat` command with -i
y chat -i [-c <id>] [-l] [-b <bot>] [-p "one-off prompt"]

# Dev worktree lifecycle
# Root uv projects (pyproject.toml + uv.lock) get an isolated locked .venv;
# repository post-create hooks must not symlink .venv across checkouts.
y dev wt add <project_path> <name>
y dev wt rm <name>
y dev commit <name> [-m "msg"]

# Publication ownership (one slot per repository; see the subsystem note).
# Every write carries the expected generation, the current claim id and a
# caller-generated --request-id that must be reused verbatim on retry.
y dev release status [--project <host/owner/repo> | --project-path <checkout>]
y dev release list
y dev release claim --trace-id <t> --chat-id <c> --generation <n> --request-id <uuid> [--target <ref>]
y dev release check --trace-id <t> --chat-id <c> --claim-id <id> --generation <n> --role owner|publisher
y dev release handoff --new-owner-chat-id <c> ...
y dev release publisher [--publisher-chat-id <c>] [--quiescence-evidence <text>] ...
y dev release release --outcome-reference <text> --quiescence-evidence <text> ...
y dev release takeover --new-owner-trace-id <t> --new-owner-chat-id <c> \
  --authorization-reference <text> --quiescence-evidence <text> ...

# Authorized waiters: take the slot now, or take a place in line and be woken
# with ownership already held when the predecessor releases. Queued is a
# success -- end the turn, do not poll and do not ask the user.
y dev release enqueue --trace-id <t> --chat-id <c> --waiter-id <uuid> --request-id <uuid> \
  --authorization-reference <text> --baseline-sha <sha> --candidate-sha <sha> \
  --todo <id> [--todo <id> ...] [--target <ref>]
y dev release cancel-waiter --trace-id <t> --chat-id <c> --waiter-id <uuid> --request-id <uuid>
y dev release waiters [--all-projects] [--limit <n>]

# Modules. Canonical source is code/y-module/<slug>/ (module.json + ui/index.tsx;
# API/CLI/data optional). Domain CLI groups resolve lazily from that source —
# use `y <slug> --help` for the authoritative command list.
y module create <slug> --icon <key|file.svg> [--label <text>] [--force] [--no-register]
y module list
y module versions <slug>
y module schema-sql <slug>  # print DDL only; migrations are maintainer-applied SQL
# slug defaults to cwd under code/y-module/<slug>; --source-sha defaults to that
# repo's HEAD; -d defaults to the HEAD commit subject. Live tip still must match.
y module publish [<slug>] [--source-sha <sha>] [--no-activate] [--label <text>] [--icon <key>] [-d|--desc <text>]
y module rollback <slug>
y module activate <slug> <version_no>
y module enable <slug> | y module disable <slug>
y module delete <slug> [-y|--yes]

# Markdown -> PDF export, reusing the file module's react-markdown + WeasyPrint
# pipeline (todo 3371). `y pdf export` is a host alias that lazily resolves
# the same module command; both names run identical code.
y pdf export <md> [-o <pdf>]
y file export-pdf <md> [-o <pdf>]
```

## Conventions

- Python: Ruff (`uvx ruff@0.17.3 check`, root `ruff.toml`) lints the six workspace members. Do not add per-file ignores or new noqa comments, and do not reformat. Follow existing style. Minimum 3.11.
- Tests are local-only and untracked. Run `uv run python -m unittest discover -s tests`
  per Python package or `npm run test` in `web`; fresh clones have no test files.
- Frontend: TypeScript strict, TailwindCSS utility classes, Solarized light/dark
  theme. Control patterns (4px radius, `shadow-float`, host classes `.y-check` /
  `.y-field`) are documented in `docs/prd/design-language.md` and the approved
  visual reference `docs/prd/design-language.html`.
- Storage pattern: Entity (ORM) → Repository (CRUD) → Service (business logic) →
  Controller (API). Do not call repos directly from controllers.
- `chat` stores its DTO as a `json_content` blob **plus** promoted columns, so a
  promoted field is persisted twice. The column is the write target and the only
  side SQL can reach, so every promoted field must be re-read in
  `_entity_to_chat`; a field left out of it makes any manual migration against
  its column a silent no-op (todo 2930 broke 983 chats this way). Before writing
  a migration that rewrites one of these columns, check that the read path
  honours it — and that NULL means what the migration intends it to mean.
- All tool_calls use OpenAI format internally; providers convert to native format.
- Cross-skill communication: `y chat --role <manager|leader> -m "..."` (fire-and-forget,
  the default top-level mode of `y chat`; all flags independently optional) with
  trace context auto-propagation via env vars (`Y_TRACE_ID`, `Y_ROLE`).
- Global config: `~/.y-agent/config.toml` (preferred) or `.env` loaded from
  `Y_AGENT_HOME`. Key vars: `DATABASE_URL`, `JWT_SECRET_KEY`, `SQS_QUEUE_URL`,
  `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, `GOOGLE_CLIENT_ID`,
  `Y_AGENT_S3_BUCKET`, `Y_AGENT_TIMEZONE`, `Y_AGENT_WEB_URL`, `ALPHAVANTAGE_API_KEY`,
  `OPENROUTER_API_KEY` (must be the standard inference key, the same one a bot
  uses: direct inference, voice transcription and account balances; never a copy
  of the provisioning key),
  `OPENROUTER_MANAGEMENT_KEY` (OpenRouter Analytics usage reads; API and worker),
  `DEEPSEEK_API_KEY` (DeepSeek account-balance reads in the API process, via the
  bot module Usage card; a missing key renders `not_configured`),
  `Y_AGENT_MODULE_BUNDLE_DIR` (local module bundle store used when
  `Y_AGENT_S3_BUCKET` is unset; defaults to `~/.y-agent/ui-bundles`),
  `Y_AGENT_MODULE_MAINTAINER_USER_ID` (the public string `user.user_id` of the
  single account that owns every module: publishing always 403s for everyone else,
  and backend dispatch 403s for everyone else unless the active version declares
  `dispatch_scope: authenticated`. Both fail closed when this is unset; required in
  any environment that publishes or dispatches backend modules. The worker needs it
  too: MCP connectors launch only for this account),
  `Y_AGENT_MCP_GATEWAY_URL` (worker) for MCP connectors (`docs/mcp-connectors.md`).
  Separately, the worker synthesizes `DEEPSEEK_API_KEY` into each dsh launch env
  from `bot_config`; that is the launch credential, not this API-process one.
- DB migrations: only generate the SQL — the maintainer runs it manually via `psql`.
  Do not wire up automatic migrations. Place new SQL under `migration/` (e.g.
  `migration/<todo_id>_<short_desc>.sql`). The directory is gitignored and shared
  across worktrees: the main repo owns the real `migration/`, and `worktree/post-create.sh`
  symlinks `migration` → `/Users/roy/luohy15/code/y-agent/migration` in each new
  worktree, so SQL written inside a worktree survives `y dev wt rm`. For an existing
  worktree that predates this setup, run
  `ln -sfn /Users/roy/luohy15/code/y-agent/migration migration` from the worktree
  root once.

### ID Convention

Every entity has two kinds of identifier:

| Kind | Type | Where to use |
|------|------|-------------|
| **Internal ID** | Integer (autoincrement PK) | DB foreign keys, ORM joins, internal queries only |
| **Public ID** | String/UUID (`chat_id`, `todo_id`, `user_id`, `activity_id`, `trace_id`, etc.) | API requests/responses, JWT payloads, S3 keys, cache keys, URLs, logs |

**Rules:**
- API controllers MUST NOT expose integer `id` or integer FK fields (e.g. `user_id` as int) in request/response payloads or URL path params.
- JWT tokens MUST use the string `user_id` (from `UserEntity.user_id`), not the integer PK.
- S3 keys and cache keys MUST use public string IDs (e.g. `lifelog/link/<link_id>/...`).
- DTOs returned to the API layer MUST omit internal integer IDs; use dedicated response dicts or filter fields in the controller.
- Entities without a public string ID (`BotConfig`, `VmConfig`, `PipelineLock`) should be addressed by their natural key (e.g. `name`) rather than exposing the integer PK.

## Maintenance

These three docs drift fast. Baseline cadence since 2026-04-23:

- **CHANGELOG.md** — one `0.5.x` entry per ISO week (Mon–Sun), dated to that week's
  final day. Mid-week edits land under `## [Unreleased]`; on Sunday, swap that header
  for `## [<next version>] - <YYYY-MM-DD>` and start a fresh `[Unreleased]` block on
  the next edit. Run `git log --since="1 week ago" --no-merges --oneline`, pick 3–8
  user-facing highlights, group under Added / Changed / Fixed / Removed, commit as
  `docs(changelog): weekly update <YYYY-MM-DD>`. A weekly reminder handles the
  trigger.
- **AGENTS.md** — update opportunistically when a PR introduces a new entity,
  controller, CLI subcommand group, or architectural convention. A quarterly audit
  reconciles the "Notable Subsystems", "Data Models", and "API Routes" sections with
  what's actually in `storage/entity/`, `api/controller/`, and `cli/commands/`. Keep
  numbers vague ("see the directory") to avoid stale counts.
- **README.md** — update when user-visible capability changes (new subsystem, changed
  install flow). Same quarterly audit window as AGENTS.md.

Audit checklist (run quarterly):

- [ ] Entity list matches `storage/src/storage/entity/*.py`?
- [ ] Controller groupings match `api/src/api/controller/*.py`?
- [ ] CLI subcommand list matches `cli/src/yagent/commands/`?
- [ ] `Notable Subsystems` has an entry for every new cross-cutting feature?
- [ ] `Commands` section — every snippet still runs?
- [ ] README `Capabilities` and `Install / Run` still match reality?

### Role transition (todo 4091)

Backend contract v28 adds `role` to chat rows and a role list filter. Routing,
claims, Telegram eligibility and runtime classification use roles exclusively.
`--topic`, `--from-topic`, and routine `--target-topic` are hidden deprecated
aliases. CLI sends canonical fields plus transition aliases for old APIs;
workers export `Y_ROLE` plus the `Y_TOPIC` transition mirror. Old queued bodies, process records and wakeups
map legacy role topics through `storage.role`. No automatic migration runs.
