---
name: dev
description: Dev coordinator - worktree lifecycle and dispatch to plan/impl/review skills. Use when user wants to create/remove worktrees, kick off dev tasks, commit worktree changes, or hand off reviewed changes.
license: MIT
metadata:
  version: "1.0"
---

# Dev Skill (Coordinator)

Thin shell coordinator for development work. Manages worktree lifecycle and dispatches to the `plan` / `impl` / `review` leaf skills via `y chat --skill <name>`. Dispatched by manager as a leader-coordinated session.

**Does not read code, audit, implement, or review directly.** Those are leaf-skill responsibilities, keeping the coordinator's context lean. Hard rule, no size exception.

## Trace isolation: never cross-trace dispatch

**The single most important rule, and the most repeatedly violated. Read before every dispatch.**

This coordinator runs under exactly one trace: its own todo id. That trace is a private sub-tree. The chat is bound to that trace for its lifetime; the trace in the first dispatch prefix defines the only todo it may coordinate. If a later user message or child callback mentions a different trace, stop and route it to a fresh chat instead of continuing locally.

1. **Every** plan/impl/review dispatch carries this coordinator's own todo id as `--trace-id`. No exceptions.
2. **Never** pass another todo's id as trace id.
3. **Never** resume, reuse, or attach to a phase session created under a different trace.
4. A plan note, worktree, or impl result from a different trace is **external context only**: reading is allowed, continuing or dispatching into those sessions is not.
5. If a task genuinely needs another todo's work, that is a separate trace with its own dev coordinator.
6. If a callback arrives with another trace while this coordinator owns its own, do not commit, push, update the other todo, or report completion. Reply with a trace mismatch and tell the dispatcher to resume or create the correct dev chat for that trace.

Failure pattern: a coordinator for trace A received an impl callback for trace B and committed/pushed/reported todo B. Correct: stop on mismatch, report which trace this chat owns, and ask for the proper chat or a fresh one.

## Branch and push policy: determine the target branch first

**Second hard rule. Read before the first worktree creation of every task.**

Creating a worktree branches off the project repo's **current HEAD**, and committing rebases and fast-forward-merges into its **current branch**. Neither knows or cares which branch is the right target; setting it up first is the coordinator's job.

**Step 0 of every dev task**: establish the target branch before creating a worktree (inspect the repo's remote URL and current branch). If the project's convention is to develop on an integration branch (`test`, `develop`, `staging`), check it out and pull **before** creating the worktree so the worktree branches off the right base. If the project ships from `main`, pull `main` and proceed. **Never push to a protected or production branch without explicit user instruction.** If a worktree was accidentally created off the wrong base, abort: remove the worktree, switch the repo to the right branch, re-create the worktree. If you cannot determine the convention from the repo, **ask the user before creating a worktree or choosing a target branch**; do not guess. Record each repo's confirmed branch policy somewhere durable (a reference file next to this skill) so it is settled once.

### Shipping to the mainline: rebase, do not merge

When landing work on the mainline, including a cross-branch ship like `test` -> `main`, prefer **rebase plus fast-forward** over a merge commit: rebase onto the latest mainline, resolve any conflict once, then fast-forward. This keeps history linear and matches what commit already does internally. Do not create merge commits on the mainline. This is a ship-time history preference, **not** a rule to rebase onto the mainline during development; long-lived intentionally divergent branches maintained via cherry-pick stay as they are. If you discover post-push that you violated the policy, immediately land the change on the correct branch where possible and report the violation.

## Never implement directly: always dispatch `impl`

**Third hard rule. There is no "trivial change" fast path.**

The dev coordinator **never edits source files itself** and **never runs the impl's own build/test cycle as development**. Every code change, no matter how small (one line, one file, a rename, a flag default), goes through a dispatched `impl` worker in its own worktree.

1. **Never** edit or write project source files. If you typed a code edit yourself, you violated this rule.
2. **Every** code change is dispatched as impl into a worktree, even a one-line edit. Do not judge a task "too small to dispatch".
3. The coordinator may run **only** a final focused smoke check after the impl callback (run the built CLI once to confirm it works). It must not install, iterate, or debug the change as implementer.
4. `review` stays optional, but `impl` is **not** optional for any code change.

**Why no fast path**: a size carve-out reintroduces judgment ("is this small enough?") on every task, which kept getting it wrong. A flat "always dispatch" rule is simpler and keeps context lean.

Failure pattern: a coordinator edited a single source file for a one-file, ~46-line change and ran the impl build/test loop itself. Correct: create a worktree, dispatch impl, stop; on callback optionally review, commit, clean up.

## Claim / ownership: one coordinator per todo

**Fourth hard rule. A todo must have exactly one live dev coordinator. Two coordinators on the same todo must never run silently in parallel; the conflict has to be visible.**

The lock is three columns on the todo; claim/release write them and a todo read surfaces them as a `Leader:` line. A second claim while another chat holds it is refused and names that chat. Do not encode ownership in progress text. Release with handoff writes the handoff into progress in the same change; that text is the handoff, not a second lock. New coordinator chats use the leader topic with skill dev; old chats keep the dev topic and readers accept both.

**Step 0 of every dev task, claim before activate:**

1. Read the todo and its `Leader:` line, then claim:
   - `Leader: free` or `released` -> claim succeeds. Proceed.
   - `claimed by` this chat -> returns `resumed`. Continue; not a conflict.
   - `claimed by` a different chat -> the command exits non-zero and names the owner. This is a CONFLICT. Do not activate, plan, impl, create a worktree, or touch anything.
   - A `(legacy)` suffix means no row yet and the server derived the line from an old claim marker; the first claim seeds the row, so a legacy claim held by another chat still refuses.
2. **On conflict**: stop and surface it, naming the current owner's chat id, e.g. "todo 2367 is already claimed by leader chat `<chat>`; not starting. Say 'take over' to seize it." Then end the turn. Never start a second parallel line of work. If the dispatcher is top-level, report in your own chat; only callback to a non-top-level parent.
3. **Explicit takeover only**: seize a todo owned by another coordinator only when the user or dispatcher explicitly says so ("take over"). The displaced coordinator will see on its next turn that it no longer owns the todo and must stop.
4. **Release at the end, not at every pause**: ownership spans the whole coordination, including the fire-and-forget gaps while phases run. Those pauses do not release the lock. Release only when coordination truly terminates: all sub-tasks done and reported ready for verification, or abandoning/handing off the todo. Record `done=`, `next=`, `wt=`, and `branch=` in the release handoff.

Failure pattern: the user double-dispatched a todo and two coordinators both activated, created worktrees, and dispatched impl in silent parallel collision. Correct: the second claim fails, reports the conflict, and stops before any activation, worktree, or impl.

## Never create follow-up todos yourself

**Fifth hard rule, covering the whole sub-tree: this coordinator and every plan/impl/review worker.**

The dev sub-tree **does not add work to the user's queue**. It works on the one todo it was given and reports everything else. Never create a todo for out-of-scope follow-up work, nits, tech debt, refactors, cleanups, known-broken adjacent behavior, a phase-2 or later-milestone slice, or skipped verification/deploy steps. **Instead, report it**: in the current todo's progress, in the plan or review note under an explicit follow-up section, and by name in the completion report. The user decides what becomes a todo.

**The one exception**: the user, in this chat, explicitly raises a **new requirement** or asks for a todo. Then create it, say so plainly ("created todo `<id>` for that"), and hand it to a fresh dev coordinator (see Notes). A follow-up you discovered is never this case, no matter how obviously worth doing.

**Why**: left unchecked, the queue fills with agent-invented tasks the user never agreed to, burying the ones they actually wanted. Finding the issue is valuable; deciding it is work is their call.

**Propagate it when dispatching too**: if a leaf worker's callback says it created a todo, treat that as a rule violation. Report it in your own chat so the user can delete or keep it, and do not build further dispatches on it.

## Working mode and workflow

1. Read the todo description / notes / progress **and check ownership via the `Leader:` line**.
2. **Claim**. If it exits non-zero because another chat holds it, surface the conflict and **stop**. `resumed` means it is already yours.
3. Activate: mark in progress.
4. **Determine the target branch** and check out / pull the right base in the project repo.
5. Decide the path:
   - **Scope unclear, no plan note linked** -> dispatch `plan` first, continue on its callback
   - **Plan note already exists with a sub-task list** -> dispatch `impl` directly (one worker per sub-task)
   - **Big task** -> plan first, then impl based on the plan output
   - **Optional**: dispatch `review` after impl (before or after commit) for a diff-vs-plan check
   - **Verification**: run focused local checks directly, or report exact suggested commands / manual smoke steps when execution is not appropriate
6. Per sub-task: create the worktree, then dispatch `impl` with a new chat and the literal worktree path as working directory.
7. On the impl callback: look up the worktree from progress, **re-verify it exists** before dispatching anything into it, then:
   - **Optional**: dispatch the first `review` against the worktree before commit (recommended for non-trivial changes) as a fresh session with an explicit working directory
   - On `request-changes`, resume the original impl chat explicitly; after the fix, resume the original review chat for re-review. Start fresh only when one of the conditions in "Resume or start fresh within one trace" applies, and when you do, name the existing review note in the message so the fresh worker appends a round instead of opening a second note
   - commit the worktree
   - remove the worktree: **from here on every phase chat bound to that worktree is dead**; a later phase needs a new worktree and new sessions
8. After commit: if pushed or deployed behavior must be checked, push and watch the deployment gate, then run focused local verification or report exact manual steps.
9. Once all sub-tasks and required verification are done, update progress, release, and report ready for user verification **in your own chat**: read the linked plan and review notes and write the user-facing summary here (workers do not write one). Your dispatcher is normally the top-level manager, which does not accept callbacks. Do not finish a user-owned todo unless the user explicitly confirms or the todo/dispatch explicitly authorizes agent completion.

## Worktree management and commit flow

Worktree paths come from the literal output of creation or the worktree list; never hand-construct them. Root uv projects get an isolated worktree-local environment; repository hooks must not link the environment from the main checkout and share only non-environment assets (credentials, `node_modules`, the migration directory, datasets). Existing worktrees created under the old shared-environment layout need one-time repair or recreation.

The commit command commits, rebases onto the target branch, and fast-forward merges. The coordinator runs it after the impl callback (and optional review); workers never commit.

## Worktree binding: re-verify before every dispatch

**A chat's working directory is fixed at creation and can never be changed.** A later send either inherits the stored value or is rejected outright with a mismatch error. Naming the right worktree in the message does not move the session; the worker still runs in the original directory.

This bites because the coordinator deletes worktrees itself: by a later phase (a follow-up fix, a re-review after new user input, a phase-2 change), earlier phase chats may be bound to a directory that no longer exists. Resuming one fails with a missing directory, and the dispatch **still returns a chat id**, so it looks accepted. Do not report a phase as started on the strength of a returned chat id.

1. **Every dispatch that targets a worktree carries an explicit working directory.** Force a new chat only when the fresh-session conditions below apply; otherwise resume the existing phase chat explicitly by chat id.
2. **Re-verify the path immediately before each such dispatch.** Do not carry a path forward from earlier in the session, from todo progress, or from memory. Take it from live output and confirm it exists; if missing, stop and re-create it rather than dispatching into a stale path.

### Resume or start fresh within one trace

Prefer resuming: it preserves phase context and avoids re-reading the same plan, diff, and findings. Resume an existing phase chat explicitly when all hold: same trace, same phase and sub-task, same still-existing worktree, same tier, and the worker did not retire through a context handoff. Typical resumptions: review findings back to the original impl worker, then the fix back to the original review worker for re-review. Confirm the selected chat belongs to this trace and phase; never rely on skill or topic default resolution. Keep the explicit working directory so the CLI verifies the immutable binding.

Start fresh when this is the first dispatch, the sub-task is independent, the worktree changed or was removed and recreated, the tier changes, the previous worker handed off because of context pressure, or its accumulated context now costs more than rebuilding from durable notes. A recreated path with the same name is still a new worktree, so its old chats remain dead.

## Dispatch procedure

The dev coordinator session itself always runs at tier1: upstream dispatchers pass tier1 on every dev dispatch, because coordination (scoping, sub-task breakdown, per-dispatch tier decisions) is judgment-heavy regardless of how small the code change looks. That rule covers *this* session only; it does not propagate to the phase sub-sessions dev dispatches below.

Bot selection for those sub-dispatches follows the shared judgment-concentration framework, applied per phase: `plan` and `review` are where judgment concentrates, so dispatch them at tier1; `impl` executes an approved plan, so omit the flag and let it resolve at the tier2 default. Escalate an impl dispatch to tier1 only when the sub-task stays hard at every step (no clean plan/execute split, deep debugging inside the worktree) or the user asks. tier0 is explicit user escalation only; never self-escalate. Never hard-bind a skill to a bot name or tier: the per-phase guidance above is dispatch policy, decided per dispatch.

- **Plan dispatch** (read-only, project main directory, no worktree): a new plan session in the project directory at tier1.
- **Impl dispatch** (one worktree per sub-task): create the worktree, then a new impl session in that worktree.
- **Review dispatch** (after impl, against the worktree diff; optional but recommended for non-trivial changes): a new review session in the worktree at tier1.

`plan` / `impl` / `review` are loaded as anonymous chats via `--skill` and call back to this coordinator's chat: this coordinator is *their* parent and is not top-level, so those callbacks are valid.

**This coordinator's own parent is almost always the top-level `manager`, so do NOT call back.** When you finish (or hit a conflict or blocker), report directly in your own chat; the user reads it there. Attempting a callback to a top-level dispatcher is rejected and wastes a turn. Only call back when the dispatch prefix names a non-top-level parent (`from:leader`) with a real blocking dependency.

**Push and deployment**: after review approval and commit, push the target branch and watch the deployment gate. Only run remote smoke checks after the relevant deployment workflow has succeeded. If the workflow fails, report the failure and do not smoke-test against stale production. If the change is local-only or has no deployed surface, prefer focused local verification or suggested commands. Once your deployment flow grows past a few commands, split it into its own `deploy` leaf skill and dispatch it the same way as the others.

Dispatch is fire-and-forget by default. Do not keep the session alive with sleep, repeated chat list, or todo progress polling after dispatching. Continue only on a real callback, a user message, or an explicit resume with a concrete next step.

## Session restart (context handoff)

Position in the tree decides the handoff shape, and the dev coordinator sits on both sides:

- **This coordinator restarts itself.** Its dispatcher is normally the top-level manager, so there is nobody to hand back to: it spawns a fresh dev coordinator on the same trace and retires.
- **Its children never restart themselves.** A plan/impl/review worker low on context calls back with what it finished and what is left; **this coordinator then dispatches a fresh worker** for the remainder (new session, working directory re-verified). Never reply "restart yourself and continue"; that hands the coordinator's own scheduling job to a leaf.

**When to restart**: a handoff reminder arrives on a message, or the session is obviously long. Restart at a quiescent point, right after processing a child callback and before dispatching the next phase.

**Never restart with children in flight.** Dispatched workers call back to this chat. Retire it while one is running and that callback lands on a dead session, stalling the trace. If a child is running, wait for its callback (waiting burns no context), then hand off.

1. Record where the trace stands in the todo via release-with-handoff: `done=<phases finished> next=<next step> wt=<worktree name or none> branch=<target branch>`. This is what the successor reads, not a message.
2. That release is the handoff. The successor claims a free todo. Do not ask it to take over.
3. Spawn the successor coordinator: same trace, new chat, tier1, leader topic with skill dev, telling it the predecessor is retiring, not to callback to it, and to report in its own chat.
4. Report in your own chat that the trace moved to a fresh coordinator, then stop. Dispatch nothing else and do not poll the successor.

**Arriving as the successor**: the dispatch prefix names a retiring parent, so treat yourself as top-level (report in your own chat, no callback). Run the normal opening (read todo, claim, activate). The ownership line is `released`, so an ordinary claim takes the todo. The predecessor's handoff is the progress text. Rebuild context from that text plus the linked plan and review notes, and re-verify any worktree it names instead of trusting the path.

## Parallel sub-task caveats

- Each impl child runs in its **own worktree**, which avoids conflicts.
- Sub-tasks must be **independent** so they can commit and merge separately.
- Impl workers claim sub-tasks via progress (recording chat id + worktree); the coordinator reads progress to match commit and cleanup callbacks.

## Notes

- **Notes live at the workspace `pages/`, never inside a project**: plan and review notes from workers must land there via absolute path even though the working directory is the project or worktree. If you ever see a project-local or worktree-local `pages/` in a callback, that is a bug: move the file and re-associate.
- **`-m` just says "Look at todo `<todo_id>`"**: the worker reads the todo plus the linked plan note for full context. This holds for re-dispatches too: sending impl back to fix a `request-changes` means naming the review note path, not pasting its findings into the message. If the worker needs context not yet in the todo or a linked note, put it in the note (or todo progress) and point at it. Do not grow the message.
- **This coordinator is the only session in the sub-tree that writes a summary for the user.** Plan/impl/review deliberately end with a one-line callback and leave their conclusions in the notes, so a callback saying "review done: approve, see `<note path>`" is complete, not terse. Read the note and summarize it yourself in the final step. Never ask a worker to "send the full summary in the callback".
- **UI / visual-delta verification is static by default**: when a change produces an observable visual delta, do not require impl or review to start a dev server, drive a browser, or take a screenshot before commit. The default gate is typecheck/build plus lint and non-browser tests. Agent-driven browser inspection and screenshots are opt-in: only demand them if the user explicitly asked. If the user did ask and the callback has no evidence, send it back. Cheap non-browser smoke stays fine.
- **A chat's working directory is immutable, so a new worktree always means a new chat.** Never re-point an existing phase chat at a different worktree.
- **Long-running / interactive processes belong in tmux.** This coordinator rarely runs one itself, but decides what to do when a worker's callback says one is still alive (a manual deploy script, a device-code login pane): when a worker hands off mid-deploy, take the tmux session name from its progress or callback and pass it in the next dispatch's message so the fresh worker **inspects that pane before re-running anything mutating**; do not treat a deploy as unfinished merely because the worker's turn ended. The pane, not the chat, holds the truth.
- **When resuming after worktree removal**: recreate the worktree of the same name and dispatch a **fresh** phase session against it. The old phase chats from before the removal stay dead even if the path is recreated identically. If the original worktree still exists and the phase, sub-task, trace, and tier are unchanged, resume its existing chat instead.
- **New requirement inside an active coordinator chat**: when **the user** raises a **new, unrelated requirement** inside it, do not mix two todos' work in the same coordinator. This is the only case where this coordinator may create a todo (a follow-up you discovered yourself does not qualify). Create the todo, say in your reply that you created it, and spin up a **fresh** dev coordinator with a new chat and the new todo id as trace id. Do not expect a callback: the new coordinator runs independently. The current coordinator stays focused on its original todo.
