# Maintenance, Audits and Role History

Read this before updating `CHANGELOG.md`, `AGENTS.md`, `README.md`, this documentation set, or the audit checklist.

Reference PRDs and rules: [module-system.md](../prd/module-system.md), [todo-admission-sla.md](../prd/todo-admission-sla.md), [README.md](../prd/README.md), and the shared feature-documentation rules in `$Y_AGENTS_ROOT/skills/prd/references/feature-documentation.md`.

## CHANGELOG.md

`CHANGELOG.md` follows Keep a Changelog plus weekly `0.5.x` releases (one per ISO week, Mon to Sun, dated to that week's final day). It is maintained by the scheduled `daily-changelog` skill (routine `y-agent CHANGELOG daily update`, daily 07:05 Asia/Shanghai): new commits since the last CHANGELOG-touching commit are classified under `## [Unreleased]` under Added / Changed / Fixed / Removed, folding commits of the same feature into one bullet with its todo id. On Monday the routine stamps the completed week's `[Unreleased]` block as `## [<next 0.5.x>] - <Sunday>` and starts a fresh `## [Unreleased]` block, then appends today's commits. Example: 0.5.38 was cut on Monday 2026-12-14 07:21 Asia/Shanghai (commit `docs(changelog): cut 0.5.38 + start new unreleased`) and dated to Sunday 2026-12-13. The routine commits and pushes `CHANGELOG.md` with `docs(changelog): daily update <YYYY-MM-DD>` (or the cut message); do not duplicate this cadence by hand. Full workflow: `$Y_AGENTS_ROOT/skills/daily-changelog/SKILL.md`.

## AGENTS.md and docs/agents/

`AGENTS.md` is the always-loaded resident core (target at most 250 lines and 14 KB): positioning, architecture diagram, packages and directory entries, core commands and conventions, the trigger table, and maintenance pointer. Domain detail lives in `docs/agents/*.md` and is read on demand. A size guard routine checks the entrypoint budget.

Update `AGENTS.md` or the matching `docs/agents/` file opportunistically when a change adds an entity, controller, CLI subcommand group, architectural convention or cross-cutting subsystem, or when an entry pointer moves. Keep file lists as key entries and directory globs, not exhaustive per-file inventories. Every listed fact must match current code; after a split, run the link/invariant checks from the plan or audit list below.

## README.md

Update when user-visible capability changes (new subsystem, changed install flow, backend or channel description). Same quarterly audit window as this documentation set.

## Docs and PRDs

Feature behavior authority lives in `docs/prd/<slug>.md` with the index in [docs/prd/README.md](../prd/README.md); the PRD owns requirements, design and acceptance criteria, while `docs/agents/*.md` are operation maps, ownership boundaries and entry pointers. Design, plan, decision and review artifacts for a todo live in `$Y_AGENT_WORKSPACE/assets/<todo-id>-<slug>/` and link to the feature home with `feature_doc` metadata; never copy requirements into every artifact or add a delivery ledger to a PRD. The MCP deployment runbook is [docs/mcp-connectors.md](../mcp-connectors.md).

## Quarterly Audit Checklist

- [ ] `docs/agents/architecture.md` entity groups match `storage/src/storage/entity/*.py`?
- [ ] API controller groups match `api/src/api/controller/*.py` and `api/src/api/module_runtime/`?
- [ ] CLI built-in groups match `cli/src/yagent/command_option.py` and `cli/src/yagent/commands/`?
- [ ] Agent and worker file lists match `agent/src/agent/` and `worker/src/worker/`?
- [ ] Web entries match `web/src/` (`components/`, `host/`, `hooks/`, `utils/`, `i18n/`, `fixtures/`)?
- [ ] Backend contract version in `agent/src/agent/module_host.py` and browser contract version in `cli/src/yagent/sdk/contract.json` match the docs?
- [ ] `template.yaml` schedule list and env variables still match this documentation?
- [ ] Every `docs/agents/*.md` file is linked from the `AGENTS.md` trigger table, and every PRD linked from it exists under `docs/prd/`?
- [ ] Trigger table covers active cross-cutting PRDs (awaiting inbox, language preference, provider cache routing, chat steer, session tree recovery, web refresh policy, filetree navigation state, learning, media, design language)?
- [ ] `Commands` snippets and `y --help` groups still run?
- [ ] `README.md` Capabilities / Install / Run still match reality?

## Role Transition (todo 4091)

Backend contract v28 adds `role` to chat rows and a role list filter. Routing, claims, Telegram eligibility and runtime classification use roles exclusively. `--topic`, `--from-topic`, and routine `--target-topic` are hidden deprecated aliases. CLI sends canonical fields plus transition aliases for old APIs; workers export `Y_ROLE` plus the `Y_TOPIC` transition mirror. Old queued bodies, process records and wakeups map legacy role topics through `storage.role`. No automatic migration runs.
