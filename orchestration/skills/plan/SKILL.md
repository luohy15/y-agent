---
name: plan
description: Plan - read code, audit, scope, and produce a plan note at pages/plan-{id}.md. Use when a coding task needs research, audit, or sub-task breakdown before implementation.
license: MIT
metadata:
  version: "1.0"
---

# Plan Skill

Leaf skill for the planning phase of dev work. Reads code, scopes the requirements, and produces a plan note. **Does not open worktrees, change code, or commit.**

Loaded via `y chat --skill plan`, usually dispatched by the dev coordinator, but it can also be invoked directly for a standalone audit. Runs in the **project main directory** (no worktree needed, since it is read-only); the caller passes the project path as working directory.

## Workflow

1. Read the todo description plus linked notes.
2. Activate the todo: mark in progress (skip if already active).
3. Read code, understand the requirements, identify sub-tasks.
4. **Write the plan to the workspace's `pages/plan-<todo_id>-<slug>.md`** (mandatory, **absolute path**: the working directory is the project dir, but the plan file must land in the top-level `pages/`, not in the project's pages dir). Include:
   - Requirements recap, design decisions, and **assumptions**: everything the plan takes for granted (input shape, library behavior, deploy target). If an assumption is load-bearing and unverified, flag it for the caller rather than picking silently.
   - Sub-task breakdown. Every sub-task gets a concrete **verify** step: the smallest check that proves it is done (a command, a test, an observable behavior). No "make it work" success criteria.
   - **Length budget and keep/drop rule**: target **100 to 200 lines** for the whole note; **250 lines is a hard cap**. Within that, keep only (a) a 1 to 3 sentence scope recap, (b) binding decisions and load-bearing assumptions, (c) the current sub-task breakdown with one concise verify step each, and (d) a concise out-of-scope / follow-up list. Requirements recap, decisions, assumptions, and out-of-scope are each normally **10 bullets or fewer**; each sub-task is normally **one bullet plus its verify line**. If genuinely independent workstreams cannot fit under 250 lines, split them into separately linked plan notes rather than making one note encyclopedic.
   - **Drop aggressively**: do not restate todo background; do not inventory every file or completed deliverable; do not preserve superseded options, audit chronology, status diaries, or completed-task narratives; do not paste code, config, or log excerpts; no reference-implementation tours; no surveying options after a decision is binding; no repeating rationale across sections; no speculative edge cases, defensive caveats, operational telemetry, capacity arithmetic, or rollback detail unless it changes an implementation task or is required for a hard-to-reverse step. Prefer a pointer to the durable source over copied detail. A plan is a forward-looking execution index, not a design archive, runbook, or incident record.
   - **On every update, prune before adding**: remove completed and superseded material, collapse settled rationale to the binding decision, and keep only current work. The budget applies to the resulting whole note, not merely the newly added section. If an existing note exceeds 250 lines, condense it as part of the planning task before the callback.
5. **Link the plan to the todo** (path relative to the workspace root).
6. **Trim the todo description**: keep 1 to 3 sentences of the core requirement; do not dump plan content into it. If the existing description is bloated, slim it down now.
7. Call back to the caller with "plan done" and the plan path, then **stop**. No closing summary of the plan in this chat (AGENTS.md "Callback rules"): the note is the deliverable and the caller reports it to the user. Unresolved choices and blockers get one clause each in the callback ("2 open questions in the note"), not a restatement. Their full text lives in the note.

## Context handoff (running low on context)

Plan is a dispatched leaf, so per AGENTS.md "Context handoff" it **calls back to the caller and never restarts itself**. Do not spawn a successor plan session. The caller decides whether the remaining audit needs a fresh plan dispatch or is enough to go to impl.

On a handoff reminder (or an obviously long audit):

1. **Write and link the plan note now, partial**, at the normal path. A plan note covering three of five areas plus an explicit `## Not yet audited` section is worth far more to the successor than an unwritten complete one.
2. Mark clearly inside the note what is settled and what is still open: which files and areas were read, which sub-tasks are fully specified (with verify steps), and what remains to scope.
3. Associate the note to the todo so the successor finds it from the todo read.
4. **Call back** saying this is a context handoff, naming the note path and what is left to audit.
5. Stop. Do not keep reading code past the handoff point.

## Notes

- **Read-only**: no code changes, no worktrees, no commits.
- **All plan and design notes live under the workspace `pages/`** (absolute path), filename `plan-<todo_id>-<slug>.md`. **Never** write to a project's or worktree's pages dir, or anywhere else. Common pitfall: when the working directory is a project dir, a relative pages path silently lands there. Always use the absolute path.
- **Plan files must be linked to a todo** via the association command.
- **The todo description stays concise (1 to 3 sentences)**: plans, design decisions, and sub-task checklists belong in the linked plan file, never in the description. A bloated description makes todo reads and lists unreadable.
- **Do not expand scope**: scope is set by the todo plus caller intent. If you find related issues out of scope, note them in the plan under "out of scope / follow-up"; do not pull them in.
- **Never create a todo**: out-of-scope items and follow-ups stay as text in the plan note and the callback. Do not create todos for them, not even obviously needed ones. The user decides what gets queued. You may only update progress on the todo you were given.
- **Surface ambiguity instead of guessing**: if the requirement has multiple reasonable interpretations, list them in the plan with a recommendation and call out the unresolved choice in the callback. Do not pick one silently and proceed.
