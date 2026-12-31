# Maintenance, Audits and Role History

Read this before updating `CHANGELOG.md`, `AGENTS.md`, `README.md`, this documentation set, or the audit checklist.

Reference PRDs and rules: [module-system.md](../prd/module-system.md), [todo-admission-sla.md](../prd/todo-admission-sla.md), [README.md](../prd/README.md), and the shared feature-documentation rules in `$Y_AGENTS_ROOT/skills/prd/references/feature-documentation.md`.

## CHANGELOG.md

`CHANGELOG.md` follows Keep a Changelog plus weekly `0.5.x` releases (one per ISO week, Mon to Sun, dated to the week's final day). The scheduled `daily-changelog` skill maintains it: new commits since the last CHANGELOG-touching commit are classified under `## [Unreleased]` under Added / Changed / Fixed / Removed, folding commits of the same feature into one bullet with its todo id; on Monday the completed week is stamped as the next `## [0.5.x]` block and a fresh `[Unreleased]` starts. The routine commits and pushes the daily update; do not duplicate this cadence by hand. Full workflow: `$Y_AGENTS_ROOT/skills/daily-changelog/SKILL.md`.

## Documentation Principles

- Docs record only non-derivable facts: incident motivation and todo anchors, settled policy / limit / threshold decisions, authorization and privacy decisions, owner boundaries, rejected options and why, delivered limits, and out of scope. Code paths, schema, fields, commands, formulas and step-by-step mechanisms stay in code.
- One fact lives in its owner doc; other docs point to it.
- PRD shape: front matter (`title`, `type`, `project`, `feature`, `status`) then `# Title`, `## Motivation`, `## Decisions`, `## Out of Scope`. Behavior authority lives in `docs/prd/<slug>.md`, indexed by [docs/prd/README.md](../prd/README.md).
- `docs/agents/` holds only architecture invariants and this maintenance policy; the `AGENTS.md` trigger table points directly at PRDs and code.
- `AGENTS.md` is the always-loaded resident core, held to at most 250 lines and 14 KB; a size guard routine checks that budget. `README.md` is product narrative, updated when user-visible capability changes.
- Design, plan, decision and review artifacts for a todo live in `$Y_AGENT_WORKSPACE/assets/<todo-id>-<slug>/` and link to the feature home with `feature_doc` metadata; never copy requirements into every artifact or add a delivery ledger to a PRD. The MCP deployment runbook is [docs/mcp-connectors.md](../mcp-connectors.md).

## Quarterly Audit Checklist

- [ ] Every fact in `AGENTS.md`, `README.md`, `docs/agents/*.md` is non-derivable policy/motivation or a one-line pointer; derivable details are absent.
- [ ] Trigger-table links all exist under `docs/prd/` or `docs/agents/`, and every active cross-cutting PRD is reachable from the table.
- [ ] Every active PRD has front matter plus `## Motivation` and `## Decisions`, and its `Out of Scope` is current.
- [ ] `AGENTS.md` is within its size budget; `README.md` still matches user-visible capabilities and deployment constraints.
- [ ] Relative links across repo docs resolve.
- [ ] The trigger table and owner PRDs still name the right owner after cross-cutting changes (awaiting inbox, language preference, provider cache routing, chat steer, session tree recovery, web refresh, filetree navigation, learning, media). Design language is owned by the separate `y-design` project (`/Users/roy/luohy15/code/y-design`).

## Role Transition (todo 4091)

Roles replace topics: routing, claims, Telegram eligibility and runtime classification use roles exclusively. `--topic`, `--from-topic`, and routine `--target-topic` are hidden deprecated aliases; new code uses canonical role fields. Legacy queued bodies, process records and wakeups map legacy role topics during transition. No automatic migration runs.
