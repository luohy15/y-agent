# Orchestration config

The agent configuration that runs this system: one always-loaded rules file, five skills, and one small stdlib script (`bin/compose-zones`) that builds the runtime view from the copied config.

It is a distilled, personal-content-free core of a config in daily use for months. The rules are opinionated because each was written after something went wrong.

## The model

One idea, applied recursively: **a session is a tree node**.

The root conversation dispatches task sessions; a dev coordinator owns worktrees and dispatches plan / impl / review leaves. Six properties do the work:

1. **Sessions are homogeneous.** Every node loads some skills, does a task, and spawns children if needed. Coordinator and leaf are runtime positions, not types. The same skill can be a leaf today and carry a sub-tree tomorrow.
2. **Coordinating is a capability, not a role.** Whether a session dispatches is decided by task complexity, not declared in advance. Simple task, one session; complex task, a sub-tree grows.
3. **A trace id threads the tree.** One trace is one root-to-leaf path. When the task is tracked by a todo, the trace id is the todo id, so the task record and trace registry are the same object. Multiple traces coexist as a forest.
4. **Dispatch is a one-way handoff, not a function call.** The parent hands work to a child and stops at a natural boundary. A callback is optional and the parent never polls. The root accepts no callback at all: it is a conversation, not a call site.
5. **The note is the deliverable; the message is a pointer.** A leaf writes its output to a linked note and calls back with one line. Nobody reads sub-session chats, so a closing summary there has no reader.
6. **Skills are session-local capability bundles**, loaded per dispatch and not bound to any topic. A topic is just a stable address plus a chat binding; anonymous sessions are equally valid.

Two consequences matter most:

**A coordinating session does not do the work.** The moment it thinks "this is quick, I'll just do it", the tree flattens, its context fills with detail it should never have seen, and it stops being able to coordinate. Manager may not read code at all. The dev coordinator may not edit a single line, not even a one-character fix. There is no size carve-out, deliberately: a size carve-out reintroduces a judgment call on every task, which is exactly what kept going wrong.

**Nobody polls.** After dispatching, a session ends its turn. It does not sleep and re-check, does not loop on a status query, does not keep itself alive to watch a child finish. Results arrive as real messages that resume the session. This is what keeps a deep tree affordable.

## What is here

- `global-instructions.md`: always-loaded rules (tree model, dispatch, trace rules, callback and handoff rules, shared conventions).
- `cli-contract.md`: the CLI surface the rules depend on, and how to rebind it.
- `bin/compose-zones`: stdlib script composing the copied config into the runtime view.
- `skills/manager/SKILL.md`: root dispatcher (intent -> todo -> dispatch -> report).
- `skills/dev/SKILL.md`: coordinator (worktrees, phase dispatch, ownership, branch policy).
- `skills/plan/SKILL.md`: leaf (read code, scope, write a plan note with verify steps).
- `skills/impl/SKILL.md`: leaf (implement one sub-task in one worktree).
- `skills/review/SKILL.md`: leaf (effect-first review against the plan note, approve or request changes).

Partition rule: **global-instructions.md holds what every session needs**; **a SKILL.md holds what only that skill needs**. A SKILL.md may tighten a rule from that file but never repeats one. Skill prose still says "AGENTS.md" for this file; that name is the global-instructions file, not a project `AGENTS.md`.

## Running it

The rules are written against the `y` CLI from this repository, which makes them executable rather than aspirational. Install the CLI, log in to a hosted instance or your own deployment, put the config under the fixed base directory, compose the runtime view, and point harness links at that view (never directly at the kernel source). `compose-zones` builds the view's AGENTS.md (user-zone rules first, then kernel rules) and combined skills, and links `~/.claude/CLAUDE.md`, `~/.claude/skills`, and (when `~/.codex` exists) `~/.codex/skills`.

Claude Code 2.1.277 and later reads a project `AGENTS.md` natively when that project has no `CLAUDE.md`. Keep these rules in the global-instructions file and let `compose-zones` link `~/.claude/CLAUDE.md` to the composed view. Do not also install an ancestor copy, and do not add a project `CLAUDE.md` symlink: it turns native `AGENTS.md` loading off for the whole walk. Any harness loading one global instructions file plus per-skill instruction files works the same way; only paths change.

Backends need a tier each, since the rules select a quality band rather than a model name. **Not running `y`?** `cli-contract.md` lists the whole assumed surface and what to supply instead. Most of the config survives rebinding unchanged.

## Adapting it

- **Branch policy** (`skills/dev/SKILL.md`): encode your repositories' fixed branch convention there so it is settled once.
- **Dispatch targets** (`skills/manager/SKILL.md`): add the topics manager can address as you grow the system.
- **Deployment** (`skills/dev/SKILL.md`): the shipped version pushes and watches a CI gate inline. Once that grows past a few commands, split it into a `deploy` leaf skill dispatched like the others.
- **Timezone**: replace every `<TZ>` placeholder with your literal IANA zone. The rules ban bare `date` because the runtime clock is usually UTC and silently writes wrong timestamps; use a literal, not a variable, since the CLI timezone config key does not exist in the shell.

## Why the rules read the way they do

Several are stated as hard prohibitions with anti-examples attached. That is deliberate. Each marks a failure that actually happened and recurred: a coordinator editing source because the change looked trivial, two coordinators silently working the same task in parallel, a session dispatching into another task's trace, an agent filling the queue with unasked follow-up todos, a chat resumed against a deleted worktree. Softly-worded rules did not hold. A flat prohibition plus the concrete failure it came from does, and it also tells the next reader why the rule exists.

## License

MIT, same as the rest of this repository.
