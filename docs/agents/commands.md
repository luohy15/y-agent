# Commands, Configuration and Migrations

Read this before running or changing build / dev / deploy commands, CLI command groups, publication or module commands, or global configuration and migration conventions.

Reference PRDs: [module-system.md](../prd/module-system.md), [bot-routing.md](../prd/bot-routing.md), [chat-core.md](../prd/chat-core.md), [multi-machine-execution.md](../prd/multi-machine-execution.md). Dev-workflow procedures live in the `dev` skill: `$Y_AGENTS_ROOT/skills/dev/SKILL.md`.

## Core Commands

```bash
# Install CLI (links the workspace into a tool venv)
uv tool install --force -e ./cli

# Lint the six Python workspace members (root ruff.toml; no per-file ignores)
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
```

`web/package.json` scripts are `dev` (vite), `test` (vitest run), `test:e2e` (playwright test), `build` (vite build), and `preview` (vite preview). `pyproject.toml` workspace members are `storage`, `cli`, `api`, `worker`, `admin`, `agent`. The deploy workflow `.github/workflows/deploy.yml` runs `uvx ruff@0.17.3 check --output-format github` before deploy and ignores `web/**`, `scripts/deploy-web.sh`, `.github/workflows/deploy-web.yml`, and `**.md` path changes on push.

Tests are local-only and untracked (see `.gitignore`); fresh clones have no test files. When present, run `uv run python -m unittest discover -s tests` per Python package or `npm run test` in `web`. Do not write new unit tests; verify the changed area under the deterministic verification contract.

## CLI Groups

Built-in top-level commands (`cli/src/yagent/command_option.py`):

- `y access list|approve|inventory` (homepage admission)
- `y assoc note|file|prune` and `y unassoc` (todo resource associations)
- `y calendar`, `y reminder`, `y routine add|list|get|update|enable|disable|delete|run`
- `y chat` (dispatch / REPL / stop / attach / attention / wakeup / import; browse `get`/`list`/`search`/`share` load from the chat module)
- `y english` (vocabulary), `y entity`, `y link`, `y rss`, `y trace`, `y todo`
- `y gateway send|config|status|channels status|bind|unbind`
- `y telegram`, `y wechat`, `y image`, `y pdf export`
- `y module create|list|versions|publish|activate|rollback|enable|disable|delete|schema-sql`
- `y node list|add|show|enable|disable`
- `y preference get|set`, `y overview`, `y skills check|export|publish`
- `y usage sync|backfill|backfill-activity|rate|limits|limit-history|credentials|pricing|provider|ingest-transcripts` (context analysis is `y usage ingest-transcripts --backfill-context` plus `/api/usage/context`)
- `y tenant-encryption`, `y init`, `y login`, `y logout`

Domain groups such as `y dev`, `y email`, `y finance`, `y bot`, `y file`, `y note`, `y tag` resolve lazily from `/Users/roy/luohy15/code/y-module/<slug>/cli.py`; use `y <slug> --help` for the authoritative command list. `LazyModuleProxy` uses `module.json` `label` for help.

`y todo` subcommands: `add`, `get`, `list`, `update`, `status`, `activate`, `deactivate`, `finish`, `reopen`, `delete`, `pin`, `unpin`, `renew`, `claim`, `release`, `handle`, `hold`, `audit`, `usage`, `share`, `unshare`, `shares`, `shared`, `public`.

`y dev` subcommands: `wt add|rm|list|status|gc|server-sync`, `commit`, `delivery`, `project`, `release ...`.

`y link` subcommands: `fetch`, `get`, `list`, `tldr`, `import-page`, `sync-chrome`. `y rss` subcommands: `add`, `list`, `update`, `remove`, `restore`, `import-opml`, `list-deleted`. `y chat wakeup list|cancel` manages registered wakeups.

## Chat Dispatch and REPL

```bash
# Cross-skill notify (--role / --skill / --chat-id are all independently optional)
y chat -m "..." [--role <manager|leader>] [--skill <name>] [--chat-id <id>] \
  [--bot <name>] [--trace-id ...] [--from-role ...] [--on <node>] [--new]

# Interactive REPL: same `y chat` command with -i
y chat -i [-c <id>] [-l] [-b <bot>] [-p "one-off prompt"]

# Registered wakeup (requires an existing traced --chat-id and -m)
y chat --chat-id <id> -m "..." --at +30m
```

Dispatch flags include `--work-dir`, `--env KEY=VALUE`, `--on`, `--new`, `--from-chat-id`, `--wait` / `--wait-timeout`, and `--at`. `$Y_TRACE_ID`, `$Y_ROLE`, `$Y_CHAT_ID` and `$Y_FROM_CHAT` propagate the caller context.

## Dev Worktree Commands

```bash
# Create a worktree (runs worktree/post-create.sh; root uv projects also
# provision a worktree-local locked .venv via `uv sync --locked`)
y dev wt add <project_path> <name>
y dev wt rm <name>
y dev wt list

# Land one verified SHA on the canonical checkout's current branch (fetch, rebase if
# base moved, fast-forward remote and canonical checkout; never stages or commits)
y dev commit <worktree_name> [--candidate <sha>] [--remote <name>]
```

Worktree paths come from `y dev wt add` / `y dev wt list` (`<project_basename>-<wt_name>` next to the project checkout). Local commits in the worktree are always allowed; `y dev commit` is integration plus push and runs only under authorization and slot ownership. Repository post-create hooks share only non-environment assets and never link `.venv`.

## Publication Ownership Commands

One slot per canonical project (`host/owner/repo`), managed by `storage.service.dev_release` and `/api/dev-release/*`; `y dev release` is the CLI. Short owner commands resolve git, trace, chat, claim and generation from the environment:

```bash
# Show the slot and the next safe step
y dev release status [--project-path <checkout> | --project <host/owner/repo>] [--next] [--verbose]

# One-shot owner publication: enqueue, publisher check, preflight, y dev commit,
# optional --module publish, then release. Queued calls return without polling.
y dev release publish --authorization "<pointer>" [--worktree <name>] [--module <slug>] [--todo <id> ...]

# Stepwise form: enqueue takes the slot now or registers a FIFO waiter receipt;
# check tests owner or delegated publisher; release records outcome + quiescence.
y dev release enqueue --trace-id <t> --chat-id <c> --authorization "<pointer>" \
  [--baseline <sha>] [--candidate <sha>] [--todo <id> ...] [--target <ref>]
y dev release check --trace-id <t> --chat-id <c> --role owner|publisher
y dev release release --trace-id <t> --chat-id <c> --outcome "<evidence>" \
  --quiescence-evidence "<evidence>"
```

Other transitions (`claim`, `handoff`, `publisher`, `takeover`, `cancel-waiter`) still exist and take the expected generation, current claim id and a caller-generated `--request-id` reused verbatim on retry; `status --verbose`, `waiters --verbose` and `--json` show those internal coordinates. `y dev release list` lists active claims across projects, and `y dev release waiters [--all-projects] [--limit <n>]` shows waiter receipts. Queued is a success: end the turn, do not poll and do not ask the user. The slot covers only the bounded publication write and is released when that write finishes (including failure), not during CI observation, smoke or delivery bookkeeping. Full procedure: `$Y_AGENTS_ROOT/skills/dev/references/release-procedure.md` and `$Y_AGENTS_ROOT/skills/dev/SKILL.md`.

## Module Commands

Canonical source is `/Users/roy/luohy15/code/y-module/<slug>/` (`module.json` + `ui/index.tsx`; API/CLI/data optional). Domain CLI groups resolve lazily from that source.

```bash
y module create <slug> --icon <key|file.svg> [--label <text>] [--force] [--no-register]
y module list
y module versions <slug>
y module schema-sql <slug>   # print DDL only; migrations are hand-applied SQL
# slug defaults to cwd under code/y-module/<slug>; --source-sha defaults to that
# repo's HEAD; -d defaults to the HEAD commit subject. Live tip still must match.
y module publish [<slug>] [--source-sha <sha>] [--no-activate] [--label <text>] [--icon <key>] [-d|--desc <text>]
y module rollback <slug>
y module activate <slug> <version_no>
y module enable <slug> | y module disable <slug>
y module delete <slug> [-y|--yes]
```

## PDF Export

```bash
# Markdown -> PDF export, reusing the file module's react-markdown + WeasyPrint
# pipeline (todo 3371). `y pdf export` is a host alias that lazily resolves
# the same module command; both names run identical code.
y pdf export <md> [-o <pdf>]
y file export-pdf <md> [-o <pdf>]
```

## Global Configuration

Global config: `~/.y-agent/config.toml` (preferred) or `.env` loaded from `Y_AGENT_HOME`. Key environment variables:

- Core: `DATABASE_URL`, `JWT_SECRET_KEY`, `SQS_QUEUE_URL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, `GOOGLE_CLIENT_ID`, `Y_AGENT_S3_BUCKET`, `Y_AGENT_TIMEZONE`, `Y_AGENT_WEB_URL`, `ALPHAVANTAGE_API_KEY`.
- LLM and usage: `OPENROUTER_API_KEY` (standard inference key used for direct inference, voice transcription and account balances; never a copy of the provisioning key), `OPENROUTER_MANAGEMENT_KEY` (OpenRouter Analytics usage reads; API and worker), `DEEPSEEK_API_KEY` (DeepSeek account-balance reads in the API process via the bot module Usage card; a missing key renders `not_configured`). Separately, the worker synthesizes `DEEPSEEK_API_KEY` into each dsh launch env from `bot_config`; that is the launch credential, not this API-process one. `X_API_BEARER_TOKEN` and Oxylabs credentials feed inline search / downloaders.
- Modules: `Y_AGENT_MODULE_BUNDLE_DIR` (local module bundle store used when `Y_AGENT_S3_BUCKET` is unset; defaults to `~/.y-agent/ui-bundles`), `Y_AGENT_MODULE_MAINTAINER_USER_ID` (the public string `user.user_id` of the single account that owns every module: publishing always 403s for everyone else, and backend dispatch 403s for everyone else unless the active version declares `dispatch_scope: authenticated`; both fail closed when unset; required in any environment that publishes or dispatches backend modules. The worker needs it too: MCP connectors launch only for this account).
- MCP: `Y_AGENT_MCP_GATEWAY_URL` (worker) for MCP connectors ([docs/mcp-connectors.md](../mcp-connectors.md)).
- Channels: `Y_AGENT_WECHAT_BRIDGE_KEY` (WeChat relay bridge; empty fails closed), `Y_AGENT_ATTACHMENTS_DIR` (default under `/Users/roy/luohy15/assets/attachments/`).
- Runtime: `Y_AGENT_LANGUAGE` (per-launch owner language snapshot, `en` default or `zhs`), `Y_CODEX_HARNESS` (`app-server` in deployment; `exec` or unset falls back), `Y_AGENT_RESUME_CONTEXT_LIMIT` (default 100000, 0 disables), `Y_AGENT_RESUME_WARM_WINDOW_SECONDS` (default 300, 0 disables grace), `Y_AGENT_WORKSPACE`, `Y_AGENT_TENANT_MASTER_KEY_PARAMETER` (tenant encryption), `DSH_HOME` (default `/Users/roy/luohy15/agent/dsh`, overridable per chat through `chat.launch_env`).

## Database Migrations

Do not wire automatic migrations. Place new SQL under `migration/` (for example `migration/<todo_id>_<short_desc>.sql`). The directory is gitignored and shared across worktrees: the main repo owns the real `migration/`, and `worktree/post-create.sh` symlinks `migration` to `/Users/roy/luohy15/code/y-agent/migration` in each new worktree, so SQL written inside a worktree survives `y dev wt rm`. For an existing worktree that predates this setup, run `ln -sfn /Users/roy/luohy15/code/y-agent/migration migration` from the worktree root once.

Agents run safe SQL themselves: reads and additive DDL (`CREATE`, nullable / non-volatile-default `ADD COLUMN`, additive constraints, non-lossy widening) need no confirmation; changing existing data or destructive DDL asks the user first. Apply additive DDL with `psql -X -v ON_ERROR_STOP=1 --single-transaction -f <file>` after converting a SQLAlchemy URL from `postgresql+psycopg://` to `postgresql://`; `scripts/schema_check.py apply` is not the apply path, and `uv run python scripts/schema_check.py` in a new process is the schema-gate evidence for mapped columns/tables (`missing=0`, exit 0). Never apply DDL through SQLAlchemy `Engine.raw_connection()` or an autocommit wrapper. See the shared engineering rules in `$Y_AGENTS_ROOT/references/engineering.md` for the exact database operating rules and post-deploy verification contract.
