# CLI contract

The rules in `AGENTS.md` and `skills/*/SKILL.md` are written against the `y` CLI. This page lists **the entire command surface those rules depend on**, so you can either run them as written or rebind them to your own tooling. Exact flags live in `y --help`; everything else in `y` is unrelated to orchestration.

## 1. Dispatch (`y chat`)

The one primitive the whole model rests on: hand a task to another agent session. Four contract pieces matter:

- **Three addressing modes**: a named persistent session (topic), an anonymous session that loads a named skill, or one specific existing chat (how callbacks are sent). A first dispatch on a trace forces a new chat; re-sends within the trace look the target up and address it explicitly.
- **Immutable work directory**: a chat's working directory is fixed at creation and a later send with a different value is rejected. A new worktree therefore always needs a new chat.
- **Trace threading and caller identity**: the message prefix carries the trace id, sender and receiver topics, and sender and receiver chat ids. Sessions receive the trace, topic and chat ids as read-only environment variables; the chat id makes the dev claim protocol possible.
- **Rejecting callbacks to the root**: a callback addressed to the top-level dispatcher is rejected by the CLI. That rejection is load-bearing: it stops a root session from being treated as a function call.

A synchronous wait exists for genuine one-shot question/answer and is the only sanctioned way to block for a reply.

## 2. Task state (`y todo`)

The trace id is a todo id, so the todo table doubles as the trace registry and durable handoff surface between sessions. Required properties:

- **Progress is append-only and readable back.** Handoff notes and sub-task claims live there.
- **Coordinator ownership is atomic and separate from progress**: claim/release write ownership columns, and a todo read surfaces ownership as one `Leader:` line so a coordinator does not page through history. A second claim while another chat holds the todo is refused and names the owner. Release-with-handoff stores the handoff in progress in that same write. A legacy claim marker is only a bridge while those columns are null.
- Status vocabulary is `pending` -> `active` -> `completed`, with `deleted` as a soft delete.

## 3. Artifacts (`y note` / `y assoc`)

Plan, review and decision notes are files under the workspace's `pages/` directory. The association lets a downstream session rebuild context from the todo alone. The rule that matters: **a todo read must list the associated notes**, because the note-is-the-deliverable convention depends on the receiver finding the note from the todo id. Association covers notes read as well as notes written.

## 4. Worktrees (`y dev`)

Only the `dev` skill uses this; it is a thin convenience wrapper over `git worktree`. Behaviors the rules rely on:

- Creating a worktree branches off the repository's **current HEAD** (hence set the target branch first) and prints the created path; listing prints the **authoritative** path (hence never hand-construct worktree paths).
- For a root uv project, creation runs the repository post-create hook and provisions a worktree-local locked environment; hooks must not link `.venv` and share only non-environment assets. Existing shared-venv worktrees need one-time repair or recreation.
- Commit commits, rebases onto the target branch, and fast-forward merges.

Plain `git worktree` plus a shell function substitutes for this entirely, at the cost of owning environment isolation yourself.

## 5. Backend registry (`y bot`)

Used to look up which backend sits in which tier, and to re-rate a bot by testing it. The rule: **config never names a bot for quality reasons**, only a tier. The registry makes tiers reassignable data instead of a constant frozen into prose.

## Rebinding to other tooling

If you are not running `y`, these are the capabilities you must supply. The rules assume this shape, not this implementation.

| Capability | Minimum you need |
|------------|------------------|
| **Dispatch** | Start or resume another agent session with a message, working directory and chosen backend; return immediately. |
| **Addressing** | A stable name, a fresh anonymous session, and a specific existing session. |
| **Trace threading** | An id travelling with every dispatch and visible to the receiver. |
| **Caller identity** | The receiver can tell who dispatched it and whether that caller is root. |
| **Callback** | Send into a specific existing session. Reject callbacks to root. |
| **Task record** | A record per trace with description and an append-only progress log both sides read. |
| **Artifact linking** | Attach file paths to that record, retrievable by trace id. |
| **Backend tiers** | Request a quality band rather than a named model. |

Two capabilities are easy to under-build and degrade quietly: **an append-only progress log the receiver can read** (without it, context handoff, sub-task claims and the dev lock stop working) and **caller identity in the received message** (without it, a session cannot tell a callback from a fresh dispatch, detect cross-trace messages, or decide whether to call back).

Things safe to skip when rebinding: topics (use ids), tiers (use one model), and the worktree wrapper (use `git worktree` directly).
