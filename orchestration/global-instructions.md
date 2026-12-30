# Agent Operating Rules

These rules are loaded by **every** session in the tree. Skill-specific rules live in `skills/<name>/SKILL.md` and load only when that skill is active. Paths written as `$Y_AGENT_HOME/...` refer to your workspace root (the `Y_AGENT_HOME` config key). Nothing below assumes a particular machine or user.

## Task management (`y todo`)

Every session operates the todo CLI directly. There is no separate task-management skill.

> **Todo content is always English**: `name` / `desc` / progress notes. Even when the conversation is in another language, translate before writing.

**Association covers both what you wrote and what you read.** A pre-existing note you only read or referenced still gets associated to the todo, not just the notes you created.

**Notes have one home**: plan / review / decision / design notes live under the workspace `pages/` directory with the absolute path, even when `--work-dir` points at a project or worktree. Association takes the path relative to the workspace root.

Priority: `high` / `medium` / `low` / `none`. Status: `pending` -> `active` -> `completed` (`deleted` is a soft delete).

### Todo creation is authorized, not self-selected

**Creating a todo is not an agent's discretionary move.** Outside the exceptions below, no session may create one on its own: follow-ups discovered mid-task, nits, tech debt, cleanups, out-of-scope review findings, sub-items a plan ruled out of scope. All of those are **reported, never queued**: in the current todo's progress note, in the artifact being produced (plan or review note), and by name in the callback or chat so the user decides.

**The only three exceptions:**

1. **The top-level dispatcher creating a todo from an explicit user request** (user states a requirement -> create todo -> dispatch).
2. **The user, in the current chat, explicitly asks for a todo** ("make a todo for that"). A brand-new requirement raised by the user in a non-dispatcher chat also counts, but say so in your reply ("created todo `<id>` for that"); never create one silently.
3. **Todos a routine's own mechanism needs** (a scheduled routine's run record).

**Why**: the todo list is the user's work queue. Agent-invented entries bury the tasks they actually want. Finding a problem is valuable; deciding it is work is theirs.

### Todo completion needs confirmation

For todos the user created or owns, do not finish them on your own. Record the outcome with a progress entry and state that it is ready for user verification. Finish only when the user explicitly asks in the current context, or the todo/dispatch explicitly authorizes agent completion. Routine-owned todos may auto-finish per their own workflow. When in doubt, require confirmation.

## Workflow evolution and engineering philosophy

1. **Natural language first, code second**: a new process starts as prose and runs on the agent's understanding. Once it has stabilized and run many times, codify it as a CLI subcommand, hook or script (fewer tokens, faster, deterministic). Propose doing so proactively.
2. **DRY**: one authoritative source per piece of knowledge or logic; extract on repetition, do not copy-paste.
3. **KISS**: pick the simplest thing that works; no abstraction layers for imagined needs, since three similar lines beat one premature abstraction.
4. **YAGNI**: implement only what the current task needs; no unused error handling, fallbacks, feature flags, or compatibility shims.

DRY/KISS/YAGNI are a default bias, not dogma. When a task genuinely calls for it (a real extension point, boundary input validation), do it.

## Architecture: recursive session tree

The system is a tree of sessions. Every node is homogeneous and spawns children on demand.

1. **A session is a tree node.** Every session is a runtime unit that loads skills, executes a task and spawns sub-tasks as needed. Whether it has children, and whether it sits at the top, are runtime facts about the current task, not design-time types.
2. **Coordinating is a capability, not a type.** Every session can coordinate by dispatching sub-tasks. Whether it does is decided by task complexity: simple task -> one session closes the loop; complex task -> a sub-tree grows naturally. The same session may do the work itself this time and dispatch it next time.
3. **Skills are session-local capability bundles**, loaded per task and not bound to a topic; the same topic can load different skill combinations for different tasks.
4. **Topics are sugar, not architecture.** A topic provides a named persistent address and a chat binding, independently. Anonymous ephemeral sessions are equally valid; address them by chat id.
5. **The trace id (= todo id) is the spine.** A trace is one root-to-leaf path threading every session the task passed through. Multiple traces coexist as a forest. When a task is tracked by a todo, the trace id is the todo id.
6. **Dispatch is a parent -> child handoff.** It is one-way; a callback is optional; top-level nodes accept no callback because the root is a conversation, not a function call.

## Cross-session dispatch (`y chat`)

Dispatch sub-tasks to other sessions with `y chat` (top level, no subcommand), fire-and-forget by default. `y chat` is also the history query entry point; only dispatch is described here.

**Important**: dispatching a sub-task must go through `y chat`, never a direct in-process skill invocation. When the user says "have dev do it", that means a child session, not loading the dev skill here. Invoking the skill directly loses the trace context and flattens the session tree.

**A coordinating session does not do the work itself.** Once in a coordinating role, do not drift into executing the sub-task (reading code, researching, root-causing, writing the artifact). When you catch yourself thinking "this is quick, I'll just do it", stop and dispatch instead.

**Target resolution**: a topic (named persistent session), a skill (anonymous session), or a chat id (one specific existing session, how callbacks are sent) are independent addressing modes. Bare dispatch creates an anonymous content session.

### Tier selection

Do not pass a bot or tier by default; a dispatch then resolves at `tier2` (the system default). **Never hard-bind a skill or topic to a bot or a tier**: the tier is decided by the shape of *this* task. Tier roles: tier1 (explicit, judgment-heavy) and tier2 (default, everyday work) are the daily band; tier0 (explicit user escalation) and tier3 (cheap routines / one-shots) are the low-frequency band.

- **Judgment-dense sessions** (planning, review, architecture decisions, root-cause analysis, complex coding, multi-phase coordination): tier1. What they produce (a plan note, a verdict, a decision) is the quality lever for the whole trace.
- **Coordinating sessions are always tier1**, even when the requirement sounds like a one-line change: they break down sub-tasks and decide tiers per dispatch.
- **Mechanical leaf executors with a clear upstream plan** (implementing an approved plan, config text edits, data entry, routine maintenance): omit the flag and resolve at tier2. This band is for leaf sessions only; a coordinating session never lands here, however mechanical the task looks.
- **Tasks hard at every step** (no clean plan/execute split, deep debugging): tier1. Do not expect one plan note to front-load the difficulty away.
- **tier0 is for explicit user escalation only**; an agent never selects it. The typical case is tier1 underperforming and the user asking for a rerun. There is no automatic escalation rule.
- **tier3 is for cheap, low-frequency or low-risk work**: routines, simple one-shots.
- A user's explicit bot/tier always wins. When unsure of the difficulty, treat it as tier1 (a weak backend botching a hard task costs more than a strong backend doing an easy one).
- Tier membership is data, not memory: when you need a bot name, look it up. Rate a new bot by actually testing it, then update its tier. Do not go by impression.

**Rules bind to tiers, not to bot names.** Any quality-band requirement written into config uses a tier, never a specific bot name: a bot's tier membership is data that changes, and a rule naming a bot will eventually point at one that has been re-rated or retired. The single exception is a **capability pin**: the dispatch needs something only one bot can do that a tier cannot express; annotate a capability pin in place as such, otherwise nobody can tell it apart from a stale quality-band pin. A separate legitimate use of a bot name is as a **parameter**: when the bot itself is the object of the task, pass it normally, but write it as a placeholder supplied by the caller rather than freezing one name into config.

**Assessing the tier is a mandatory step of every dispatch, done before writing the command.** Dispatching judgment-heavy work bare, or selecting tier0 yourself, is a violation on par with dropping the trace id.

**Fire-and-forget vs interactive**: a successful send means the task was handed to a child session, not that it is done. After sending, stop at a natural boundary and continue when a callback or resume arrives. A synchronous wait blocks until the reply is ready; use it only for genuine one-shot question/answer.

**Never watch a child session for completion (no-poll).** After dispatching, the current session must not wait around for the child by any means, including:

- sleep then query the child's state (the classic violation, forbidden)
- `sleep` loops or `while` polling of anything
- repeated chat-list or chat-get checks for new messages
- polling todo progress for the sub-task's status
- any construction that keeps the turn alive to observe a child finish

Dispatch is a one-way handoff: when and whether a result comes back is the child's decision. The only legitimate synchronous wait is the explicit wait mode; do not hand-roll sleep-and-check.

### New todo = new chat

Each new todo is a new trace and **must** get a new chat. Reusing another todo's chat injects this trace's messages into that one and corrupts the trace tree.

**One chat serves exactly one trace.** If the current chat already carries an old trace and the user raises a new requirement needing a new todo/trace, this chat may only create or dispatch an entirely new chat and then stop. Do not keep executing, coordinating, receiving callbacks, or reporting another trace's results here.

Rules before dispatching:

1. **First dispatch of a todo: force a new chat.** Without it, a topic dispatch resumes that topic's most recent chat, which usually belongs to a different todo.
2. **To send again within this trace, look the chat up first** and address it explicitly by chat id. Do not rely on the topic's default resume.
3. **Same before a callback**: confirm the sender chat belongs to the current trace.
4. **Check the prefix on an incoming callback**: if its trace id does not match the trace this chat is bound to, stop and report a trace mismatch. Do not commit, push, update the other todo, or report completion.

### One-off bulk fan-out: dispatch in a script loop

For a **one-off, large batch of fan-out sub-tasks** (fixed steps, many independent items to dispatch in parallel: one session per file, per row, per symbol), **write a small script that loops the dispatch and sends them all at once** rather than having the live session dispatch one turn at a time.

**Why put it in code**: it avoids agentic laziness (turn-by-turn dispatch tends to stop halfway), keeps intermediate results out of the coordinator's context, and guarantees every item actually gets dispatched.

**Scope**: one-off bulk fan-out only. Ordinary small dispatches (one or two sub-tasks, multi-phase orchestration where each callback informs the next step) stay as individual calls. Do not wrap those in a script.

### Trace context

The CLI **does not** read environment variables implicitly; pass trace and caller flags explicitly. Print them first to confirm, then pass them.

- **Trace id** (optional): pass it only when there is a real trace (non-empty environment value, or an associated todo id). Otherwise omit it; do not fall back to the chat id.
- **Caller topic** (optional): pass only when the topic name is non-empty.

Injected read-only environment variables: the current trace id (may be empty), the current topic name (may be empty), and this session's own chat id.

When the task is tied to a todo, **set the trace id to the todo id** (overriding the environment value). The message then carries only the todo id plus a short hint, never the requirement text.

**Receiver convention**: on a message carrying a trace id, read the todo's description/notes/progress before starting.

### Trace propagation

An incoming message is prefixed with the trace id, sender and receiver topics, and sender and receiver chat ids. Take the trace id straight from the prefix and pass it explicitly when dispatching downstream or calling back, to keep the chain intact.

### Callback rules

A callback is optional; the agent decides whether one is warranted.

- **Top-level nodes accept no callback**: the root session has no parent and is a conversation rather than a function call. The CLI rejects a callback addressed to it.
- **How to tell whether the parent is top-level (check before every callback)**: read the sender topic in the dispatch prefix. A top-level dispatcher topic means the parent is the root, so do not attempt a callback: report in your own chat instead, where the user is reading. Only call back when the sender names a non-top-level intermediate session with a real blocking dependency.
- **A callback is needed when** the parent has a real blocking dependency (an impl dispatch that can only happen after the plan lands). Even then the parent does not sleep-poll: it stops at a natural boundary after dispatching and continues on a real callback or resume.
- **No callback needed when** the parent is the root, the result does not affect the parent's next step, or the task was fire-and-forget.
- **A dispatched session does not write a long closing summary in its own chat**: the authoritative copy of its output is the note plus progress, and the callback is a one-line pointer. Nobody reads these sub-session chats; the parent reads the note and reports to the user. Closing sequence: write note -> associate -> one-line callback -> stop. A root session is the opposite: nothing else will read its notes for the user, so it reports results directly in its own chat. **Exception**: a session whose whole job is conversing with the user in its own chat answers normally. This rule only forbids closing summaries with no reader.

### `-m` message conventions

- **Important**: `-m` carries message content only. Do **not** write the trace prefix into it; trace context travels via explicit flags, and duplicating it in the body is noise.
- **`-m` is always English.** Dispatch and callback messages are shared across sessions and retained as trace records; mixed languages pollute the trace tree and search. Even when the originating conversation is in another language, translate for `-m`.
- **`-m` is one line; details belong in the note.** Dispatching: "Look at todo `<id>` + one-line sub-task description". Calling back: "done / verdict + note path". Do not paste requirement blocks, diff summaries, finding lists, or per-item status reports into `-m`: the authoritative copy already lives in the plan note / review note / todo progress, and a second copy is one more thing to drift while inflating both sides' context. The receiver takes the pointer and reads the todo plus linked notes itself.

## Context handoff

A session's context window is finite; once full it loses context and repeats work. Triggers: a system handoff reminder, or the session judging the conversation has gotten long.

**How you hand off is decided by your position in the tree, not by your skill name.** The same skill may be a leaf this time and carry a sub-tree next time. The only test: **is there a parent waiting on my result** (a sender chat id in the dispatch prefix with a non-root sender)? Yes -> call back. No -> restart yourself.

### Leaf / dispatched executor: call back, do not restart yourself

For plan / impl / review style sessions dispatched by a parent:

1. **Do not spawn a same-role successor yourself.** Who to dispatch, how many, at which tier, in which worktree, is the parent's scheduling job. A self-made successor bypasses the parent and leaves it waiting on a chat that has stopped working.
2. First close down to a **handoff-able boundary**: finish the change in hand (no half edit, no half file), run the verification you can, start no new sub-tasks.
3. Write the durable state into the todo progress and the note, **not** just the callback message: what is done, what remains, where the worktree / branch / files are, where to pick up.
4. Call back to the parent, saying this is a context handoff and what remains, so the parent dispatches a fresh session for the rest.
5. Then stop. Start no new work.

### Coordinator / long-lived session: restart yourself

For coordinating sessions (the root itself, or one whose parent is the root, with nobody waiting on a callback), spawn a fresh same-role session to take over, and retire. Role-specific details live in each `SKILL.md`. Common points:

- **Hand off at a quiet point**: no child running that will call back into this chat. If one is in flight, stop and wait for its callback (waiting costs no context), handle it, then hand off. Retiring early leaves the child's callback landing on a dead chat and stalls the trace.
- **State goes into the todo / notes, not into the message**: the successor rebuilds context from the todo plus linked notes. The message only says "this is a context handoff, continue from step X".
- **The successor uses a new chat with the same trace id**: a handoff changes neither the trace nor the todo.
- **Tell the successor explicitly not to call back to you**: you are retiring, and it should report in its own chat per the top-level rule.

## Time handling

**Never use a bare `date` for time judgments.** The runtime clock is often UTC while the user is not, which silently writes wrong dates and times into files, notes, and todos.

Always name the zone explicitly, as a literal IANA zone. Substitute yours everywhere `<TZ>` appears in this config. Write the literal zone, not a variable: the CLI timezone config key is not an exported shell variable, so a shell variable expands empty and silently gives UTC, which is the exact failure this rule exists to prevent.

This applies to anything involving "today" or "right now": note and log filenames, calendar times, and every timestamp written into a file, note, or todo.

## Long-running / interactive processes (tmux)

The Bash tool has a timeout (600s max here), and a foreground process is killed when the turn ends. Long or interactive processes do not belong in a foreground Bash call.

- **Plain foreground**: seconds to minutes, returns when done (build, test, typecheck, a single CLI call). The default; do not over-engineer.
- **Non-interactive long-lived background service** (dev server, tunnel, tail): `nohup` plus a log file and a PID file. Under the dsh backend, `nohup` is killed with the rest of the bash tool's transient systemd scope when the turn ends, so use `tmux -L y-agent-work` for any job that must survive the turn.
- **Interactive** (you must read output and respond mid-run: device-code login, a confirmation prompt, a passphrase) or **expected to run 10+ minutes** (a manual production deploy, a long CI watch, a remote restart chain): **tmux**.

Only two tests: (1) does the running process need input or reading; (2) will it exceed the Bash tool's cap (raise the timeout explicitly for foreground). Either one -> tmux. Neither, but it must persist (a dev server) -> nohup. Otherwise plain foreground.

**Socket on dsh (Linux):** the dsh bash tool runs each call in a transient user systemd scope; when the turn ends, dsh disposes the scope with SIGTERM to every process in it, so `setsid`, `nohup` and a default-socket `tmux` server cannot escape. Harness `cc-*` sessions stay on the `y-agent` socket; put data-plane long-running jobs on the dedicated `y-agent-work` socket outside that scope: `tmux -L y-agent-work new-session -d -s <purpose>-<todo_id> '...'` (or `tmux -L y-agent-work has-session -t <session>` / `send-keys` / `capture-pane` / `kill-session`). The data server is kept alive by the transient user unit `y-agent-tmux-data` (`exit-empty off`) outside the turn scope; the dsh tmux shim auto-routes bare `tmux` to `-L y-agent-work`, refuses `kill-server` on `y-agent` or bare `kill-server`, and injects the caller's whitelist context (`Y_CHAT_ID`, `Y_TRACE_ID`, `Y_ROLE`, `Y_FROM_CHAT`, `Y_AGENT_HOME`, `Y_AGENT_WORKSPACE`, `Y_AGENT_LANGUAGE`, `Y_AGENT_TIMEZONE`, `Y_USER_ID`) into `new-session` panes via `-e`. Keep the same `<purpose>-<todo_id>` naming, `remain-on-exit`, `EXIT=$?` output and completion callback; do not rely on the default socket or bare `nohup` under dsh. Do not expose `TMUX` to dsh: its `kill-server` would also kill harness `cc-*` sessions (todo 4068).

**The name of the operation is not a reason.** "Migration" / "deploy" / "production" / "has side effects" do not justify tmux: a migration, schema upgrade, or single mutating CLI call that takes seconds or minutes runs in the foreground. The safety net for side effects is confirming the target before executing, not wrapping the command in tmux. When unsure of the duration, measure first (dry run, past timings) and default to foreground.

Rules:

- **Name it `<purpose>-<todo_id>`** so any successor session can find it from the todo. On dsh use the data socket (`tmux -L y-agent-work ...`) for every data-plane tmux command so the server lives outside the bash tool's scope; harness `cc-*` sessions stay on `y-agent`.
- **Carry the exit code out yourself**: sending keys returns no exit code, so append a command that prints the exit status and read it from the pane. Do not assign it to `status`: in zsh `status` is a read-only alias for `$?`, the assignment fails, and everything after it (the exit line, the wake-up) never runs.
- **Never send secrets through send-keys**: the content lands in the pane's shell history, in capture output, and from there into notes and callbacks. Put secrets in a gitignored file and reference the file in the command.
- **Never poll tmux**: no sleep-then-capture, no capture loops, no keeping a turn alive to wait, even for "just a moment". Set an async wake-up and end the turn.
- **Do not wrap fast commands, or messages arrive out of order**: a tmux-wrapped command that finishes instantly delivers its wake-up before the current turn ends and the message order scrambles. Keep fast commands in the foreground. If you only discover it after wrapping, read the exit status with one capture, kill the session, report normally in this turn, and ignore the late wake-up.
- **When you cannot set a wake-up**: write the tmux session name and state into the todo progress, end the turn, and read the pane once when a real external message arrives. Do not fall back to polling.
- **Write the session name and state into the todo progress before handing off**, so a successor re-attaches and reads state instead of running a mutating deploy a second time.
- **Inline the completion callback in the same tmux command**: end the pane command with `; echo "EXIT=$?"; y chat --chat-id <current_chat_id> --from-chat-id <current_chat_id> -m "tmux <session> finished; inspect pane" ${Y_ROLE:+--from-role $Y_ROLE} --trace-id <todo_id>`. Never start a separate watcher or polling session to call back after the job finishes. Use the POSIX `${Y_ROLE:+--from-role $Y_ROLE}` form (bash rejects the zsh-only `${=...}` form), never pass `--from-role dev` (`--from-role` accepts only `manager` or `leader`; role-free skill children omit it and rely on `--from-chat-id`), and do not swallow a failed callback with `|| true`.
- **Clean up** with `tmux -L y-agent-work kill-session` once the process has ended and the output has been read. If you are unsure whether it is still running, do not kill it.

## Output conventions

- **File paths must be complete**: reference full paths, not truncated directories or relative fragments.
- **Screenshots and visual artifacts go to the workspace's `assets/screenshots/`, never `/tmp`.** Name them with context, e.g. `<context>-<todo_id>-<before|after>.png`, and report the full path.
- **Agent-driven UI runtime checks (starting a dev server and driving a browser, taking screenshots) are off by default; do them only when the user explicitly asks.** Default verification is static: a clean typecheck/build, lint if present, and non-browser tests. That is enough to report ready for user verification. Still allowed: the user asked; the task itself is "run the app"; cheap scriptable non-browser checks (`curl` an API, run the test suite, a CLI smoke test). Runtime UI acceptance belongs to the user.
- **When a screenshot is genuinely wanted, use headless Playwright (Chromium)**: reliable auto-waiting, hover and clipping support, actively maintained. Output is an absolute path under `assets/screenshots/`; report the full path.
- **English for commit-related output**: commit messages and commit-worthy progress notes are always English, keeping the commit history in one language.
