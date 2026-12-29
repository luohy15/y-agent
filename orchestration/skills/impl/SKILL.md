---
name: impl
description: Impl - implement code changes inside an existing worktree, also handles dev server. Use when a sub-task is ready to be coded (worktree already created) or when running a dev server.
license: MIT
metadata:
  version: "1.0"
---

# Impl Skill

Leaf skill for the implementation phase of dev work. Codes inside an existing worktree. **Does not create worktrees** (the caller already created one) and **does not commit or push** (the dev coordinator commits after the impl callback).

Loaded via `y chat --skill impl`, usually dispatched by the dev coordinator after a plan, or directly when the sub-tasks are already known. Runs inside an **existing worktree**; the caller passes the worktree path as working directory.

## Workflow

1. Read the todo description plus the linked plan note, and locate the sub-task you are assigned.
2. Activate the todo: mark in progress (skip if already active).
3. **Claim the sub-task** (when parallel sub-tasks exist) by recording a progress entry naming the sub-task, chat id, and worktree. Recording the chat id and worktree lets the coordinator match commit and cleanup callbacks.
4. Read code, implement.
5. Record a progress entry for the finished sub-task: what changed, what was verified, and anything the coordinator must know goes **here**, not in the callback.
6. Call back to the caller with a one-line "done", then **stop**. No closing walkthrough of the change in this chat (AGENTS.md "Callback rules"): the coordinator reads the progress note and reports to the user. Anything that would block the coordinator (a blocker, an unresolved choice, a follow-up it must decide on) gets one clause appended to that line; the details stay in the progress note.

## Context handoff (running low on context)

Impl is a dispatched leaf, so per AGENTS.md "Context handoff" it **calls back to the coordinator and never restarts itself**. Do not spawn a successor impl and do not pick up further sub-tasks. The dev coordinator decides who continues, in which worktree, at which tier.

On a handoff reminder (or an obviously long session):

1. **Stop at a clean boundary**: finish the edit in hand, leave no half-written file or broken build, and run the sub-task's verify step if it is within reach. Uncommitted changes stay in the worktree; that is normal, the coordinator commits.
2. **Record durable state** (the successor reads this, not your callback): a progress entry naming the sub-task, what works, what is left, the worktree and chat, files touched, and whether verification ran.
3. **Call back** with the same summary in one line, saying explicitly that this is a context handoff and the remaining work needs a fresh impl session.
4. Stop. Do not start the remaining work "just a bit further".

## Dev server

**Do not auto-start** the dev server. Only start one when the user explicitly asks, or when the task itself is "run the app". Starting a dev server and driving a browser to inspect the UI is **not** a default verification step (AGENTS.md: agent-driven UI runtime checks are opt-in). Default UI verification is static checks only. When you do run one, keep each worktree's instance isolated so parallel sub-tasks do not collide: allocate ports from a per-worktree range, track PIDs in a per-worktree file, and clean up when the check is done.

## Notes

- **No worktree creation here**: the dev coordinator creates the worktree and passes it via the working directory. **No commit or push here**: the coordinator commits on the impl callback; leave changes uncommitted in the worktree.
- **No large audits**: if scope is unclear, call back and ask for a plan dispatch first. Do not quietly expand scope.
- **Surgical changes**: every changed line should trace to the assigned sub-task. Do not refactor adjacent code, reformat unrelated regions, or "improve" comments and naming you happened to read. Match the surrounding style even if you would write it differently. If you spot unrelated dead code or follow-up issues, mention them in the progress note instead of editing them.
- **Never create a todo**: follow-ups, nits, and tech debt you find go in the progress note and the callback, never into a new todo. The user decides what gets queued. You may only update progress on the todo you were given.
- **Clean up only your own orphans**: remove imports, variables, and helpers that *your* changes made unused. Do not delete pre-existing dead code.
- **Surface ambiguity, do not guess**: if the plan or todo leaves a real choice undecided (multiple reasonable interpretations, a missing API contract, an unclear edge case), call back with the options and your recommendation before coding. Silent guesses cause rework.
- **Verify before the callback**: run the verify step from the plan's sub-task (test, command, manual check). If there is no verify step, propose one in the progress note. "I think it works" is not done.
- **Record durable decisions once**: if implementation reveals a lasting decision the plan does not cover, write a decision note under the workspace's `pages/`, associate it to the todo, and report it to the coordinator. Do not duplicate requirements or routine implementation details.
- **UI / visual-delta changes: static checks by default; browser inspection and screenshots only if the user asks.** For a change with an **observable visual delta**, default verification is the AGENTS.md static gate (typecheck or build, lint if present, non-browser tests). Do **not** auto-start a dev server, drive a browser to inspect the UI, or screenshot as routine self-verification. Cheap non-browser runtime checks remain fine.
- **Never write automatic DB migration logic**: only generate the SQL. The user applies it.
- **No foreground-blocking commands** (`npm run dev`, `uvicorn ...`, a tunnel): long-running processes run in the background with `nohup ... &`. That stays the right form for dev servers (unattended, no input, safe to kill and restart) on backends without a per-turn scope. Under dsh, the bash tool's transient systemd scope is terminated when the turn ends, killing `nohup` and default-socket `tmux` servers; run anything that must survive the turn with `tmux -L y-agent-work ...` per AGENTS.md "Long-running / interactive processes" (harness `cc-*` sessions stay on `y-agent`). If a process instead needs input mid-run (an interactive login) or would run past the Bash tool's cap, use `tmux` (on dsh, `tmux -L y-agent-work`). A command that finishes in seconds stays a plain foreground call even when it mutates something.
- **Never create a pages dir inside the worktree.** To record a design decision, requirement, or follow-up note, write it under the workspace's `pages/` (absolute path) and associate it to the todo. `pages/` exists only at the workspace root.
