# y-agent

Personal AI agent platform: web UI, CLI, and Telegram/WeChat channels over a shared workspace and task store, running agentic CLIs on execution nodes. One entry point across devices; a shared todo/trace connects sessions that plan, implement and review work.

## Architecture

- Host owns auth, sessions, dependencies, execution-node access and kernel tables; hot-loadable modules own their domain tables, repository, service, API, CLI and UI in the separate `y-module` repository. See [module-system.md](docs/prd/module-system.md).
- Storage follows Entity (ORM) -> Repository (CRUD) -> Service -> Controller; controllers never call repositories directly. `chat` persists a JSON DTO plus promoted columns; every promoted field must be re-read when hydrating the entity.
- Internal integer IDs stay in DB keys and joins; external surfaces use public string IDs. A todo also accepts its 6-hex `global_id`, stored references stay numeric. Details: [docs/agents/architecture.md](docs/agents/architecture.md).
- All tool calls use OpenAI format internally; providers convert to native format.
- Python 3.11+ across the six workspace Python members, React + Tailwind web, CloudFormation infrastructure (`template.yaml` authoritative for shared resources; the persistent EC2 control plane runs the scheduler). See `y --help` and per-package configs for commands; `README.md` for deployment assumptions.

## Conventions

- Python: Ruff (`scripts/lint.sh`, which runs `uvx ruff@0.17.3 check` against root `ruff.toml`; enable the shared pre-commit hook with `git config core.hooksPath .githooks`). Do not add per-file ignores or new noqa comments, and do not reformat. Minimum Python 3.11.
- Tests are local-only and untracked (`.gitignore`); fresh clones have no test files. Do not write unit tests; verify the changed area with targeted checks (see `$Y_AGENTS_ROOT/references/engineering.md` "Deterministic verification contract").
- Frontend: TypeScript strict, TailwindCSS utility classes, Solarized light/dark. Control patterns (4px radius, `shadow-float`, host classes `.y-check` / `.y-field`) are in [design-language.md](docs/prd/design-language.md) and `docs/prd/design-language.html`.
- DB migrations: never wire automatic migrations; put SQL under `migration/<todo_id>_<short_desc>.sql` (gitignored, shared through the worktree symlink). Agents run safe SQL (reads and additive DDL) themselves; apply additive DDL with `psql -X -v ON_ERROR_STOP=1 --single-transaction -f <file>`. Data changes and destructive DDL need the user's approval first.
- Repo docs and commit messages stay English. Commit/push/publication follow the `dev` skill (`$Y_AGENTS_ROOT/skills/dev/SKILL.md`).

## On-Demand References

Read the matching reference before acting. PRD links are the behavior authority; [docs/agents/architecture.md](docs/agents/architecture.md) and [docs/agents/maintenance.md](docs/agents/maintenance.md) hold invariants and doc maintenance policy.

| Before working on | Read (behavior authority) |
|---|---|
| Agent backends, launch patches, steer, context/resume gate, detached execution, Lambda handoff, skills view | [chat-core.md](docs/prd/chat-core.md), [chat-steer.md](docs/prd/chat-steer.md), [dsh-agent-patch.md](docs/prd/dsh-agent-patch.md), [provider-cache-routing.md](docs/prd/provider-cache-routing.md), [session-tree-recovery.md](docs/prd/session-tree-recovery.md), [bot-usage.md](docs/prd/bot-usage.md), [module-system.md](docs/prd/module-system.md); code: `agent/`, `worker/` |
| Trace, dispatch/notify, roles, wakeups, Telegram, gateway, WeChat, chat markdown, language preference, session-tree recovery | [chat-core.md](docs/prd/chat-core.md), [telegram-delivery.md](docs/prd/telegram-delivery.md), [notify-gateway.md](docs/prd/notify-gateway.md), [channel-gateway.md](docs/prd/channel-gateway.md), [wechat-channel.md](docs/prd/wechat-channel.md), [user-language-preference.md](docs/prd/user-language-preference.md), [session-tree-recovery.md](docs/prd/session-tree-recovery.md) |
| Todo SLA, sharing/global_id, awaiting inbox and hold, note/entity/tag, vocabulary, reminders, routines, learning | [todo-admission-sla.md](docs/prd/todo-admission-sla.md), [todo-awaiting-inbox.md](docs/prd/todo-awaiting-inbox.md), [todo-detail-view.md](docs/prd/todo-detail-view.md), [english-vocabulary.md](docs/prd/english-vocabulary.md), [learning.md](docs/prd/learning.md), [user-language-preference.md](docs/prd/user-language-preference.md), [module-system.md](docs/prd/module-system.md) |
| RSS, link archive/downloads, image transport, email/calendar/finance, bot usage/pricing, bot resolution, inline search, media, file transfer | [bot-usage.md](docs/prd/bot-usage.md), [provider-cache-routing.md](docs/prd/provider-cache-routing.md), [xai-inline-search.md](docs/prd/xai-inline-search.md), [email-module.md](docs/prd/email-module.md), [media-management.md](docs/prd/media-management.md), [bot-routing.md](docs/prd/bot-routing.md), [cli-file-transfer.md](docs/prd/cli-file-transfer.md), [chat-core.md](docs/prd/chat-core.md) |
| Homepage admission, execution nodes/idle-stop, modules and module host contract, API latency, voice objects, dev worktrees/publication slot, MCP connectors, tenant encryption, bot config modal | [public-homepage-admission.md](docs/prd/public-homepage-admission.md), [multi-machine-execution.md](docs/prd/multi-machine-execution.md), [vm-wake-lifecycle.md](docs/prd/vm-wake-lifecycle.md), [module-system.md](docs/prd/module-system.md), [ui-dynamic-artifacts.md](docs/prd/ui-dynamic-artifacts.md), [api-latency-monitoring.md](docs/prd/api-latency-monitoring.md), [mcp-connectors.md](docs/prd/mcp-connectors.md), [hosted-tenant-confidentiality.md](docs/prd/hosted-tenant-confidentiality.md), [bot-config-detail-modal.md](docs/prd/bot-config-detail-modal.md) |
| Web UI leaves, refresh behavior, file-tree navigation, design language, todo detail tabs | [design-language.md](docs/prd/design-language.md), [web-refresh-policy.md](docs/prd/web-refresh-policy.md), [filetree-navigation-state.md](docs/prd/filetree-navigation-state.md), [todo-detail-view.md](docs/prd/todo-detail-view.md), [ui-dynamic-artifacts.md](docs/prd/ui-dynamic-artifacts.md); code: `web/` |
| Package layout, ID conventions, module ownership invariants | [docs/agents/architecture.md](docs/agents/architecture.md) |
| CHANGELOG cadence, AGENTS/README upkeep, doc principles, quarterly audits, role transition history | [docs/agents/maintenance.md](docs/agents/maintenance.md), [docs/prd/README.md](docs/prd/README.md) |

## Maintenance

`AGENTS.md` stays the slim resident core; domain behavior lives in `docs/prd/`, architecture invariants and doc maintenance policy in `docs/agents/`. `CHANGELOG.md` is maintained by the scheduled `daily-changelog` routine (weekly `0.5.x` cut on Monday). Refresh the trigger table when a change moves a policy owner; run the quarterly audit in [docs/agents/maintenance.md](docs/agents/maintenance.md).
