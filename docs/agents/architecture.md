# Architecture and Entry Points

Read this before moving code across packages, adding an entity / controller / CLI group / web leaf, or touching auth, message flow or ID conventions.

## Topology

```
Web (React) / Telegram / WeChat / CLI (y)
        |
        v
API (FastAPI/Lambda) --> SQS --> Worker (Lambda)
                                  |--> claude_code | codex | pi | agy | dsh (EC2 or SSH node)
                                  |--> inline backends (perplexity / openai / xai_web / xai_x)
                                  |--> post-hooks (trace, telegram, todo)

Storage (SQLAlchemy / PostgreSQL) is shared by API / Worker / CLI / admin.
```

- **API** (`api/src/api/app.py`, port 8001): FastAPI REST + SSE, JWT auth, controllers, and the module runtime dispatcher.
- **Worker** (`worker/src/worker/runner.py`, `worker/handler.py`): runs agentic CLI subprocesses in detached tmux sessions on the chat's execution node, streams events back to `Message` rows, runs post-hooks, and handles scheduled steps. Lambda hands off long runs to a new invocation through SQS.
- **Admin** (`admin/handler.py`): DB init and scheduled jobs (reminders, model context sync, todo SLA digest, routines, access notification retry).
- **CLI** (`cli/src/yagent/command_option.py`): built-in `y` command groups plus lazy module groups under `code/y-module/<slug>/cli.py`.
- **Web** (`web/src/main.tsx`, port 5174+): React 19 + Vite + TailwindCSS SPA with host shell and runtime-loaded module surfaces.
- **Hot-loadable modules** live at the fixed canonical source `/Users/roy/luohy15/code/y-module/<slug>/` (standalone, independent of `Y_AGENT_HOME`). The host owns auth, sessions, dependencies, VM execution and kernel tables; a module owns its domain tables, repo, service, API routes, CLI and UI. See [module-system.md](../prd/module-system.md).

## Packages

| Package | Purpose | Main entry |
|---------|---------|------------|
| **storage** | ORM entities, repositories, services, DTOs, celery config, global config loader | `storage/src/storage/` |
| **agent** | Backend runners (`claude_code`, `codex`, `pi`, `agy`, `dsh`), SSH/EC2 pool, MCP runtime, detached staging, module host contract | `agent/src/agent/` |
| **api** | FastAPI REST + SSE, JWT auth, controllers, module runtime | `api/src/api/app.py` |
| **worker** | Celery/SQS task consumer, backend subprocesses, monitors, RSS/link/usage steps | `worker/src/worker/runner.py`, `worker/handler.py` |
| **cli** | Click CLI (`y`), built-in commands and lazy module command groups | `cli/src/yagent/command_option.py` |
| **admin** | Lambda handler for DB init and scheduled jobs | `admin/handler.py` |
| **web** | React 19 + React Router 7 + Vite 7 + TailwindCSS 4 + SWR SPA | `web/src/main.tsx` |

Other top-level directories: `docs/agents/` (these on-demand maps), `docs/prd/` (feature behavior authority; index [README.md](../prd/README.md)), `docs/mcp-connectors.md` (MCP runbook), `scripts/` (deploy, schema gate, tenant and Mac helpers), `template.yaml` / `samconfig.toml` (SAM), `migration/` (gitignored, shared across worktrees through a symlink created by `worktree/post-create.sh`), `worktree/post-create.sh`.

## Tech Stack

- **Python 3.11+**, UV workspace with six Python members (`storage`, `cli`, `api`, `worker`, `admin`, `agent`), Hatchling build.
- **FastAPI** + Uvicorn + SSE (sse-starlette) + Lambda Web Adapter (response streaming).
- **SQLAlchemy 2.0** + PostgreSQL (psycopg v3), DynamoDB (per-process lease cache).
- **Celery 5.3** (filesystem broker in local dev, SQS in production).
- **React 19** + React Router 7 + Vite 7 + TailwindCSS 4 + SWR; TypeScript strict.
- **AWS SAM** (`template.yaml`): API / Worker / Admin Lambdas, SQS queues (`JobQueue`, `UploadQueue`), S3 buckets (web, photo, upload staging) and CloudFront, DynamoDB lease table (`CacheTable`), and EventBridge schedules for worker and admin steps. The authoritative schedule list is `template.yaml`; it includes upload recovery, release grant recovery, RSS XML/link fetch, link batch download, usage sync, API latency rollup, retention maintenance, idle-stop nodes, usage limit refresh, trace liveness, chat wakeup delivery, DB init, reminders, model context window sync, todo SLA digest, routine tick and access notification retry.
- **Integrations**: Telegram Bot API, WeChat iLink bridge, Google OAuth, SSH/Paramiko, EC2 lifecycle (boto3), Oxylabs (WeChat / generic pages / YouTube / Bilibili), xAI search (`grok-web`, `grok-x`), OpenRouter, DeepSeek-compatible endpoints.

## Data Models (`storage/src/storage/entity/`)

Each entity has a Repository under `repository/` and a Service under `service/` unless noted. Key entry points by category:

- **Identity / admission / preferences**: `user`, `user_access` (admission decision and notice state), `user_preference`, `tenant_key`.
- **Chat / transcript / wakeups**: `chat`, `chat_voice_message` (derived take to inbound message index), `chat_request_usage`, `chat_context` (`chat_context_session`, `chat_context_request`, `chat_context_contributor` in one file), `chat_model_activity`, `chat_wakeup`, `trace_runtime_snapshot`.
- **Tasks / time**: `todo` (per-user numeric `todo_id`, globally unique `global_id`, coordinator claim columns `leader_chat` / `leader_claimed_at` / `leader_state`), `todo_share` / `todo_share_item`, `todo_visit`, `calendar_event`, `reminder`, `routine` (scheduled routines).
- **Notes / knowledge graph / tags**: `note`, `note_todo_relation`, `note_share`, `entity`, `entity_note_relation`, `entity_rss_relation`, `entity_link_relation`, `entity_tag`, `tag_vocabulary`.
- **Link / RSS / uploads**: `link`, `link_todo_relation`, `link_download_task`, `link_cookie` (`link_cookie_state` / `link_cookie_request`), `rss_feed`, `pipeline_lock` (no service), `upload_job`.
- **English learning**: `english_word`, `english_word_capture`; the legacy physical `english_correction` table stays without a host ORM entity.
- **Usage / pricing / context window**: `model_request_usage`, `model_usage_window`, `subscription_limit_attempt`, `subscription_limit_observation`, `model_context_window`.
- **Messaging / gateway**: `gateway_delivery`, `wechat` (account, peer, outbox and inbound tables).
- **Dev / modules / MCP**: `dev_worktree`, `dev_release`, `dev_release_waiter`, `module`, `module_version`, and `mcp_connector`, `mcp_credential`, `mcp_oauth_transaction`, `mcp_launch`, `mcp_launch_connector` (all MCP classes in `storage/src/storage/entity/mcp.py`, one service `storage/src/storage/service/mcp.py`).
- **Telemetry**: `api_latency_event`, `api_latency_rollup`.
- **Configuration / execution nodes**: `bot_config`, `bot_route_state`, `vm_config` (execution-node registry), `email`, `email_account`.
- **Base / DTO**: `base.py`, `dto.py` (Message, BotConfig, VmConfig structures).

`chat` stores its DTO as a `json_content` blob plus promoted columns, so a promoted field is persisted twice. The column is the write target and the only side SQL can reach, so every promoted field must be re-read in `_entity_to_chat`; a field left out of it makes a manual migration against its column a silent no-op. Before writing a migration that rewrites one of these columns, check the read path and make sure NULL means what the migration intends. All tool calls use OpenAI format internally; providers convert to native format.

## API Controllers (`api/src/api/controller/`)

Routes mount under `/api` in `api/src/api/app.py`; module-owned domain routes are dispatched under `/api/module/<slug>/*` by `api/src/api/module_runtime/` (`dispatcher.py`, `loader.py`, `preflight.py`, `prewarm.py`) instead of a built-in controller per domain. Per-module route inventories live in `/Users/roy/luohy15/code/y-module/<slug>/README.md`.

- **Auth / core**: `auth.py` (Google OAuth to JWT), `access.py` (verified-email application; maintainer-only list, approval and inventory), `chat.py` (create + SSE streaming + stop + steer + trace read-state + public share read + union send/dispatch route `POST /api/chat/message` + `GET /api/chat/bot-options` + registered-wakeup routes `POST/GET /api/chat/wakeup` and `POST /api/chat/wakeup/cancel`; browse `list` / `content` and share creation are module-owned), `trace.py` (listing, share, lookup by chat_id, `GET /api/trace/usage`), `git.py` (status/diff/discard, VM execution through `agent.vm_command`), `terminal.py` (shell exec), `overview.py`, `health.py`, `inline.py` (`POST /api/inline`), `user_preference.py`, `upload.py`, `tenant_encryption.py`.
- **Tasks / notes**: `todo.py`, `todo_share.py` (private grant, incoming/outgoing lists, shared detail, visit, public history), `reminder.py`, `calendar_event.py`, `note.py` (five host share routes and sharing helpers only), `entity.py`, `entity_note_relation.py`, `entity_rss_relation.py`, `entity_link_relation.py`, `routine.py`.
- **Content pipelines**: `link.py`, `link_todo_relation.py`, `rss_feed.py`, `email.py`, `english_word.py` (`/english/vocab`).
- **Usage / context**: `model_usage.py` (window reads `model-daily` / `model-hourly` / `daily-totals`, window-derived `rate`, bounded `limit-history`, `model-activity`, sync endpoint, transcript ingest routes `POST /api/usage/requests/resolve`, `POST /api/usage/requests`, `POST /api/usage/requests/ingest-run`, and context analysis upload/read `POST/GET /api/usage/context`).
- **Modules**: `module.py` (list / versions / publish / activate / rollback / enable / disable / delete / bundle).
- **Infrastructure**: `gateway.py` (`POST /api/gateway/send`, `GET /api/gateway/status`, `PUT /api/gateway/config`), `telegram.py` (private-only webhook, bind/unbind, routing), `wechat.py` (multi-account bridge, inbound/outbound routes), `mcp.py` (launch-grant-authenticated runtime gateway only; management and OAuth completion are the `mcp` module over `mcp_*` host capabilities), `vm_config.py` (owner-scoped node list/upsert, enable/disable, guarded delete; responses omit SSH keys), `dev_worktree.py` (supported compatibility worktree routes), `dev_release.py` (publication slot transitions plus waiter queue).

## Agent Package (`agent/src/agent/`)

- `claude_code.py`, `codex.py`, `pi_cli.py`, `agy.py`, `dsh.py`: agentic backend adapters.
- `detach.py` (shared detached-tmux launch skeleton `DetachBackendSpec`), `chat_target.py` (strict node resolution, cached `NodeTarget` layouts, SSH jump transport, target-aware stop teardown), `ssh_pool.py` (SSH connection reuse), `ec2_wake.py` (wake-on-demand), `orphan_reaper.py`, `input_ledger.py`, `poll_loop.py` (steer / interrupt polling), `tmp_guard.py`, `startup_diagnostic.py`.
- `perplexity.py`, `openai_chat.py`, `xai_search.py` (inline single-shot backends; `xai_search.py` serves `xai_web` and `xai_x`), `telegram_delivery.py`, `usage_limits.py`.
- `config.py` (provider factory, bot/vm config resolution), `kernel_version.py`, `agents_publish.py` (kernel validation / archive publishing), `module_json.py`.
- `module_host.py`: backend host contract for modules, `BACKEND_CONTRACT_VERSION = 50`. Current capabilities include `session`, `run_vm_command` with work_dir/stdin, `cli_user_id`, external-table protocol, request-scoped `bot_config_*`, `chat_*` (including `sort_by` / `sort_order`, `chat_message_bounds`, `chat_voice_take_links`), `note_list_at_path`, owner-bound `note_*` (including redundant note-todo relation handling), `tag_*` (vocabulary create/delete and rename plan/apply), `english_vocab_capture`, `dev_worktree_*`, pure `normalize_project_key` / `ProjectKeyError`, fixed `api_latency_*`, configured-maintainer-only `mcp_*`, and owner-bound `voice_put_speech` / `voice_get_speech`. Version history and per-capability details live in [module-system.md](../prd/module-system.md).
- `mcp/`: host MCP connector runtime (`egress.py`, `oauth.py`, `client.py`, `manager.py`, `gateway.py`, `launch.py`, `staging.py`, `adapter.py`). Modules never import it.
- `dsh_overrides.py`, `dsh_module_bundle.py`, `dsh_openrouter.py`, `dsh_bearer.py`, `dsh_steer.py`, `dsh_replay.py`, `dsh_prompt.py`, `dsh_fallback/` (host fallback copies of the OpenRouter normalization and replay-repair plugins).
- `vm_command.py`: local/SSH VM execution primitive; `module_host.run_vm_command` delegates to it after owner validation, and host `note.py` / `git.py` / `link.py` import it directly.
- `tools/`: `local_exec.py`, `ssh_exec.py`, `errors.py` only. There are no bash/file descriptor shims and no in-repo skills discovery module; backend tools and skills come from each CLI and the composed agents view.

## Worker Package (`worker/src/worker/`)

- `runner.py`: `run_chat()` is the main entry (loads chat, resolves config, starts detached subprocess, runs post-hooks such as plan save-to-todo and Telegram delivery, registers trace participants). `_start_detached` handles Lambda lease and handoff; `_run_inline` runs `perplexity` / `openai` / `xai_web` / `xai_x`.
- `tasks.py` (Celery task `process_chat()`), `monitor.py` (tails detached stdout, flushes to DB, normal-closeout session-end reconcile), `session_end.py` (`reconcile_session_end`: one owner probe, shared idle claim), `process_manager.py`, `link_downloader.py`, `death_delivery.py`, `celery_app.py`, `main.py`.
- `steps/`: `fetch_rss_xml.py`, `fetch_rss_links.py`, `batch_download_links.py`, `recover_upload_jobs.py`, `transfer_upload.py`, `upload_placement.py`, `recover_release_grants.py`, `deliver_chat_wakeups.py`, `sync_model_usage.py`, `rollup_api_latency.py`, `retention_maintenance.py`, `idle_stop_nodes.py`, `refresh_usage_limits.py`, `check_trace_liveness.py`, `trace_runtime.py`.
- `downloaders/sources/`: `page.py`, `oxylabs.py`, `weixin.py`, `youtube.py`, `bilibili.py`, `twitter.py`. Link source fetching runs in Worker Lambda with no SSH/EC2 path.
- Lambda entry: `worker/handler.py` (SQS records and scheduled `action` events).

## Web Frontend (`web/src/`)

- `App.tsx`: multi-panel layout; module shell slot resolution lives under `web/src/host/` (`web/src/host/artifacts.ts`, `web/src/host/loader.ts`, `web/src/host/contract.ts`, `web/src/host/commands.ts`). Modules are runtime-loaded against the versioned `@y/host` contract (current browser contract **v45**, see [module-system.md](../prd/module-system.md)); inline chart rendering was removed in v43 so visualizations are HTML.
- Components live under `components/`: host chat leaves `HostMessageView.tsx`, `ChatFallbackView.tsx`, `ChatSnapshotView.tsx`, `ShareView.tsx`, right-drawer `ChatList.tsx`; chat turn presentation in `components/chat/`; shell chrome in `components/shell/`; `FileViewer.tsx`, `TraceView.tsx`, `PublicTraceApp.tsx`, `PublicNoteList.tsx`, `PublicLinkList.tsx`, `DiffViewer.tsx`, `GitPanel.tsx`, `CommandPalette.tsx`, `TodoSharePanel.tsx`, `SharePopover.tsx`, `SettingsModal.tsx`, and other host UI. Live conversation / Files / Notes panels are module surfaces (`/Users/roy/luohy15/code/y-module/{chat,file,note}/README.md`).
- `web/src/host/`, `web/src/hooks/`, `web/src/utils/`, `web/src/i18n/` (`en.json`, `zhs.json`), `web/src/fixtures/`. File selection uses `file.open` / `file.close` / `file.search` (`web/src/utils/fileHost.ts`); workspace tab state lives in `web/src/utils/fileWorkspace.ts`. English translate / polish / vocabulary are the UI-only `english` module; Link browsing and the folded RSS list are the UI-only `link` module (`/Users/roy/luohy15/code/y-module/link/README.md`).
- Frontend behavior PRDs: [design-language.md](../prd/design-language.md) (Solarized light/dark, 4px radius, `shadow-float`, host classes `.y-check` / `.y-field`, visual reference `design-language.html`), [web-refresh-policy.md](../prd/web-refresh-policy.md), [filetree-navigation-state.md](../prd/filetree-navigation-state.md), [todo-detail-view.md](../prd/todo-detail-view.md), [ui-dynamic-artifacts.md](../prd/ui-dynamic-artifacts.md).

## CLI Package (`cli/src/yagent/`)

- `command_option.py`: root `y` group with lazy module groups (`LazyModuleGroup` reads `module.json` `label` for help).
- Built-in `commands/`: `access`, `assoc` / `unassoc`, `calendar`, `chat` (dispatch/stop/attach/attention/wakeup/import stay built-in; browse `get`/`list`/`search`/`share` load from the chat module), `english`, `entity`, `gateway`, `image`, `init`, `link`, `login`, `logout`, `module`, `node`, `overview`, `pdf`, `preference`, `reminder`, `routine`, `rss`, `skills`, `telegram`, `tenant_encryption`, `todo`, `trace`, `usage`, `wechat`. Domain groups such as `y dev`, `y email`, `y finance`, `y bot`, `y file`, `y note`, `y tag` resolve lazily from `/Users/roy/luohy15/code/y-module/<slug>/cli.py`.
- `sdk/`: build-time UI SDK (`contract.json` is the `@y/host` version source of truth, shims, `build.mjs`, templates).

## Infrastructure

- `template.yaml`: SAM template (SQS, Lambda x 3, S3, CloudFront, DynamoDB, EventBridge schedules; authoritative schedule and env list).
- `samconfig.toml`: deploy config (stack `y-agent`, region `us-east-1`).
- `scripts/deploy.sh`, `scripts/deploy-web.sh`, `scripts/schema_check.py`, `scripts/mac/link-cookie-queue/` (Mac Bilibili cookie API watcher assets).
- `worktree/post-create.sh`: symlinks shared non-environment assets (`web/node_modules`, `web/.env.local`, `.env`, `migration`) and local-only test directories into new worktrees; never symlinks `.venv`.

## Auth Flow

Google OAuth to `POST /api/auth/google` (verified identity plus admission check) to JWT (HS256) stored in localStorage. `POST /api/access/request` verifies the Google ID token directly and does not issue a JWT. Middleware checks the bearer token and admission on protected routes. Exceptions include `/api/auth/*`, `/api/telegram/*`, public share routes (`/api/chat/share/*`, `/api/trace/share/*`) and `/api/mcp/runtime/<launch_id>` (authenticated by the per-launch grant instead of a JWT). Homepage admission is owned by [public-homepage-admission.md](../prd/public-homepage-admission.md).

## Message Flow

1. User enters a prompt via web, CLI, Telegram or WeChat. Web/CLI hit `POST /api/chat` (or a variant); bot channels route through their webhook / bridge path.
2. API persists the user message, marks `chat.running=True`, and enqueues to SQS (Celery filesystem broker in dev).
3. Worker `process_chat` to `run_chat` resolves the target backend (`claude_code`, `codex`, `pi`, `agy`, `dsh`, or an inline backend `perplexity` / `openai` / `xai_web` / `xai_x`), sets up trace participants, and either starts a detached tmux subprocess on the execution node or runs the inline path with streaming output.
4. Subprocess stdout is streamed JSON; monitor writes each chunk as a `Message` to DB and updates usage/context provenance.
5. Steer messages (mid-conversation) and interrupts are polled from the chat row and delivered through the backend's live-input channel or closeout relaunch.
6. On completion, worker runs post-hooks (Telegram / gateway reply, plan-to-todo hook, trace registration). Near a Lambda deadline it hands off via SQS to continue.
7. Frontend loads the initial snapshot via REST and subscribes to SSE (`GET /api/chat/messages?chat_id=&last_index=`).

## ID Convention

Every entity has two kinds of identifier:

| Kind | Type | Where to use |
|------|------|-------------|
| **Internal ID** | Integer (autoincrement PK) | DB foreign keys, ORM joins, internal queries only |
| **Public ID** | String/UUID (`chat_id`, `todo_id`, `user_id`, `activity_id`, `trace_id`, etc.) | API requests/responses, JWT payloads, S3 keys, cache keys, URLs, logs |

Rules:

- API controllers must not expose integer `id` or integer FK fields in request/response payloads or URL path params.
- JWT tokens must use the string `user_id` (from `UserEntity.user_id`), not the integer PK.
- S3 keys and cache keys must use public string IDs (for example `lifelog/link/<link_id>/...`).
- DTOs returned to the API layer must omit internal integer IDs; use dedicated response dicts or filter fields in the controller.
- Entities without a public string ID (`BotConfig`, `VmConfig`, `PipelineLock`) are addressed by their natural key (for example `name`) rather than exposing the integer PK.
- A todo also carries `global_id` (6 lowercase hex); owner routes and `--todo` accept either the per-user numeric `todo_id` or the `global_id`, while stored references stay numeric.
