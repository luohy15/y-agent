# y-agent

Personal AI agent platform: React web UI + FastAPI backend + async worker, deployed as AWS Lambda (SAM). Runs agentic CLIs (`claude_code`, `codex`, `pi`, `agy`, `dsh`) on EC2 or registered SSH nodes, with Telegram / WeChat bot surfaces and cross-skill orchestration through trace context.

## Architecture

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

## Packages

UV workspace with six Python members + one React frontend:

| Package | Purpose | Entry |
|---------|---------|-------|
| **storage** | ORM entities, repositories, services, DTOs, global config loader | `storage/src/storage/` |
| **agent** | Backend runners (`claude_code`, `codex`, `pi`, `agy`, `dsh`), SSH/EC2 pool, MCP runtime, module host contract | `agent/src/agent/` |
| **api** | FastAPI REST + SSE, JWT auth, controllers, module runtime | `api/src/api/app.py` (port 8001) |
| **worker** | Lambda/Celery task consumer, backend subprocesses, monitors, scheduled steps | `worker/src/worker/runner.py`, `worker/handler.py` |
| **cli** | Click CLI (`y`), built-in groups and lazy module groups | `cli/src/yagent/command_option.py` |
| **admin** | Lambda handler for DB init and scheduled jobs | `admin/handler.py` |
| **web** | React 19 + React Router 7 + Vite 7 + TailwindCSS 4 + SWR SPA | `web/src/main.tsx` (port 5174+) |

Other top-level paths: `docs/agents/` (on-demand reference maps), `docs/prd/` (feature behavior authority; index `docs/prd/README.md`), `docs/mcp-connectors.md` (MCP runbook), `scripts/` (deploy, schema gate, tenant, Mac helpers), `template.yaml` / `samconfig.toml` (SAM), `migration/` (gitignored, shared through `worktree/post-create.sh`), `worktree/post-create.sh`.

## Tech Stack

- **Python 3.11+**, UV workspace (`storage`, `cli`, `api`, `worker`, `admin`, `agent`), Hatchling.
- **FastAPI** + Uvicorn + SSE (sse-starlette) + Lambda Web Adapter.
- **SQLAlchemy 2.0** + PostgreSQL (psycopg v3), DynamoDB (per-process lease cache).
- **Celery 5.3** (filesystem broker locally, SQS in production).
- **React 19** + React Router 7 + Vite 7 + TailwindCSS 4 + SWR; TypeScript strict.
- **AWS SAM**: API / Worker / Admin Lambdas, SQS, S3 + CloudFront, DynamoDB, EventBridge schedules (`template.yaml` is authoritative).
- **Integrations**: Telegram Bot API, WeChat iLink bridge, Google OAuth, SSH/Paramiko, EC2 (boto3), Oxylabs, xAI search, OpenRouter, DeepSeek-compatible endpoints.

## Core Commands

```bash
# Install CLI
uv tool install --force -e ./cli

# Lint the six Python workspace members (root ruff.toml; ruff@0.17.3, no per-file ignores)
uvx ruff@0.17.3 check

# Dev API server
cd api && uv run uvicorn api.app:app --reload --port 8001

# Dev web (port 5174+, next free port per worktree)
cd web && npm install && npm run dev

# Dev worker (Celery filesystem broker)
cd worker && uv run celery -A worker.celery_app worker --loglevel=info

# Deploy backend / web
./scripts/deploy.sh
./scripts/deploy-web.sh

# Build web
cd web && npm run build
```

Full CLI, publication, module and config commands: `docs/agents/commands.md`.

## Conventions

- Python: Ruff (`uvx ruff@0.17.3 check`, root `ruff.toml`) lints the six workspace members. Do not add per-file ignores or new noqa comments, and do not reformat. Minimum Python 3.11.
- Tests are local-only and untracked (`.gitignore`); fresh clones have no test files. Do not write unit tests; verify the changed area with targeted checks (see `$Y_AGENTS_ROOT/references/engineering.md` "Deterministic verification contract").
- Frontend: TypeScript strict, TailwindCSS utility classes, Solarized light/dark theme. Control patterns (4px radius, `shadow-float`, host classes `.y-check` / `.y-field`) are in `docs/prd/design-language.md` and `docs/prd/design-language.html`.
- Storage pattern: Entity (ORM) -> Repository (CRUD) -> Service (business logic) -> Controller (API). Do not call repositories directly from controllers. `chat` persists a JSON DTO plus promoted columns; every promoted field must be re-read in `_entity_to_chat`.
- All tool calls use OpenAI format internally; providers convert to native format.
- IDs: internal integer PKs stay in DB joins/queries; API payloads, URLs, JWT, S3 and cache keys use public string IDs (`chat_id`, `todo_id`, `user_id`, `activity_id`, `trace_id`, etc.). A todo also accepts its 6-hex `global_id` on owner routes and `--todo`; stored references stay numeric. Details: `docs/agents/architecture.md`.
- DB migrations: never wire automatic migrations; put SQL under `migration/<todo_id>_<short_desc>.sql` (gitignored, shared through the worktree symlink). Agents run safe SQL (reads and additive DDL) themselves; apply additive DDL with `psql -X -v ON_ERROR_STOP=1 --single-transaction -f <file>` and follow the shared engineering rules. Data changes and destructive DDL need the user's approval first.
- Repo docs and commit messages stay English. Commit/push/publication follow the `dev` skill (`$Y_AGENTS_ROOT/skills/dev/SKILL.md`).

## On-Demand References

Read the matching reference before acting. PRD links are the behavior authority; reference files are operation maps, ownership boundaries and entry pointers.

| Before working on | Read | Behavior authority (PRDs) |
|---|---|---|
| Package topologies, entity/controller/CLI/Web/worker entries, auth/message flow, ID conventions | [docs/agents/architecture.md](docs/agents/architecture.md) | [multi-machine-execution.md](docs/prd/multi-machine-execution.md), [module-system.md](docs/prd/module-system.md) |
| Agent backends (`claude_code`, `codex`, `pi`, `agy`, `dsh`), launch patches, steer, context/resume gate, detached EC2, Lambda handoff, skills view | [docs/agents/backends.md](docs/agents/backends.md) | [chat-core.md](docs/prd/chat-core.md), [chat-steer.md](docs/prd/chat-steer.md), [provider-cache-routing.md](docs/prd/provider-cache-routing.md), [dsh-agent-patch.md](docs/prd/dsh-agent-patch.md), [session-tree-recovery.md](docs/prd/session-tree-recovery.md), [bot-usage.md](docs/prd/bot-usage.md), [module-system.md](docs/prd/module-system.md) |
| Trace, dispatch/notify, roles, wakeups, Telegram, gateway, WeChat, chat markdown, language preference, session-tree recovery | [docs/agents/subsystems-chat.md](docs/agents/subsystems-chat.md) | [chat-core.md](docs/prd/chat-core.md), [telegram-delivery.md](docs/prd/telegram-delivery.md), [notify-gateway.md](docs/prd/notify-gateway.md), [channel-gateway.md](docs/prd/channel-gateway.md), [wechat-channel.md](docs/prd/wechat-channel.md), [user-language-preference.md](docs/prd/user-language-preference.md), [session-tree-recovery.md](docs/prd/session-tree-recovery.md) |
| Todo SLA, sharing/global_id, awaiting inbox and hold, note/entity/tag, English correction/vocabulary, reminders, routines, learning | [docs/agents/subsystems-todo.md](docs/agents/subsystems-todo.md) | [todo-admission-sla.md](docs/prd/todo-admission-sla.md), [todo-awaiting-inbox.md](docs/prd/todo-awaiting-inbox.md), [todo-detail-view.md](docs/prd/todo-detail-view.md), [english-correction.md](docs/prd/english-correction.md), [english-vocabulary.md](docs/prd/english-vocabulary.md), [learning.md](docs/prd/learning.md), [user-language-preference.md](docs/prd/user-language-preference.md), [module-system.md](docs/prd/module-system.md) |
| RSS, link archive/downloads, image transport, email/calendar/finance interfaces, bot usage/pricing, bot resolution, inline search, media | [docs/agents/subsystems-content.md](docs/agents/subsystems-content.md) | [bot-usage.md](docs/prd/bot-usage.md), [provider-cache-routing.md](docs/prd/provider-cache-routing.md), [xai-inline-search.md](docs/prd/xai-inline-search.md), [email-module.md](docs/prd/email-module.md), [media-management.md](docs/prd/media-management.md), [bot-routing.md](docs/prd/bot-routing.md), [chat-core.md](docs/prd/chat-core.md) |
| Homepage admission, execution nodes/idle-stop, modules and module host contract, API latency, voice objects, dev worktrees/publication slot, MCP connectors, tenant encryption | [docs/agents/subsystems-platform.md](docs/agents/subsystems-platform.md) | [public-homepage-admission.md](docs/prd/public-homepage-admission.md), [multi-machine-execution.md](docs/prd/multi-machine-execution.md), [vm-wake-lifecycle.md](docs/prd/vm-wake-lifecycle.md), [module-system.md](docs/prd/module-system.md), [ui-dynamic-artifacts.md](docs/prd/ui-dynamic-artifacts.md), [api-latency-monitoring.md](docs/prd/api-latency-monitoring.md), [mcp-connectors.md](docs/prd/mcp-connectors.md), [hosted-tenant-confidentiality.md](docs/prd/hosted-tenant-confidentiality.md) |
| Web UI leaves, refresh behavior, file-tree navigation, design language, todo detail tabs | [docs/agents/architecture.md](docs/agents/architecture.md) (Web Frontend) | [design-language.md](docs/prd/design-language.md), [web-refresh-policy.md](docs/prd/web-refresh-policy.md), [filetree-navigation-state.md](docs/prd/filetree-navigation-state.md), [todo-detail-view.md](docs/prd/todo-detail-view.md), [ui-dynamic-artifacts.md](docs/prd/ui-dynamic-artifacts.md) |
| CLI groups, publication and module commands, global env vars, migration apply path | [docs/agents/commands.md](docs/agents/commands.md) | [module-system.md](docs/prd/module-system.md), [bot-routing.md](docs/prd/bot-routing.md), [chat-core.md](docs/prd/chat-core.md), [multi-machine-execution.md](docs/prd/multi-machine-execution.md) |
| CHANGELOG cadence, AGENTS/README upkeep, quarterly audits, role transition history | [docs/agents/maintenance.md](docs/agents/maintenance.md) | [docs/prd/README.md](docs/prd/README.md), [todo-admission-sla.md](docs/prd/todo-admission-sla.md), [module-system.md](docs/prd/module-system.md) |

## Maintenance

`AGENTS.md` stays the slim resident core; domain detail lives in `docs/agents/*.md`. `CHANGELOG.md` is maintained by the scheduled `daily-changelog` routine (weekly `0.5.x` cut on Monday). Refresh entries when a change adds an entity, controller, CLI group, architectural convention or cross-cutting subsystem; run the quarterly audit in [docs/agents/maintenance.md](docs/agents/maintenance.md).
