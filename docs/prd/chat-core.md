# Core Chat System

## Problem Statement

Everything in y-agent happens through conversations with agent sessions, but
those sessions run as subprocesses on a remote VM, take minutes per turn, and
are started from three different surfaces (web, CLI, Telegram). The user needs
one durable conversation model behind all of them: a way to browse and filter
past and running conversations, watch a running turn stream in live, send a
message from any surface and trust exactly one agent run handles it, and
address a conversation programmatically (from another agent session) without a
human in the loop. Without this, each surface would invent its own session
handling, running state would be invisible, and cross-session dispatch (the
session tree) would have no transport.

## Solution

A chat is a durable, per-user conversation record: an ordered message list
plus identity metadata (role, skill, trace id, backend, bot, work dir) and a
derived status (running / interrupted / idle). All surfaces converge on the
same lifecycle: the API persists the user message and marks the chat running
synchronously, then enqueues a task; an async worker resolves the bot
configuration and drives the agent backend (usually a detached tmux subprocess
on EC2 over SSH); every event the backend emits is appended to the chat as a
message; readers observe progress by polling the same record (the web UI via a
snapshot fetch plus an SSE stream, the CLI via snapshot polling).

The GUI exposes this as a filterable chat list (with the root manager chat
pinned) and a chat detail view that live-streams the running turn, shows tool
calls and context usage, and offers steer / stop while running and follow-up /
share when idle.

The CLI's top-level `y chat -m` is the programmatic dispatch edge of the
session tree: fire-and-forget by default (send, print the chat id, return
immediately), with an opt-in `--wait` mode that blocks until the assistant
reply is ready and prints the reply text instead. A separate interactive REPL
mode (`-i`) serves a human at a terminal.

- **File attachments (browser contract v32):** the host-owned `ChatMessageFiles`
  leaf renders `Message.files` after images in user and assistant bubbles,
  including fallback/share/snapshot and PNG export. Chips show an extension
  badge and basename, with the full path as their title.
  Clicking opens the file in the host File tab through `file.open`, with no
  `vmName` or `workDir`
  (absolute attachment paths live on the default execution node). The File
  detail owns preview, download, and unviewable-type handling: a binary `/read`
  415 or a file over 10 MB shows that tab's download-only pane. The chip never
  downloads directly, and render/export never fetches file bytes. Without an
  image scope or token, or with `allowLocalAttachments=false`, chips are dimmed
  and inert. A missing File module shows "Files module is unavailable." The
  chat module carries the field into the shared host presentation. Every
  composer entry accepts any file type (todo 4642): non-image bytes go browser
  → S3 → the chat's node through the existing upload control plane, the
  message carries server-resolved paths in `Message.files`, and the agent
  reads them with its own tools. No assistant attachment producer, inline
  preview or Telegram outbound change is added.

## User Stories

### GUI: chat list

1. As a web user, I want a list of my chats ordered by recent activity by
   default, so that I can find and resume any conversation. In the left
   activity-bar chat panel only, I also want to choose server-side sorting by
   updated time or created time, each ascending or descending, so that the
   order is globally correct across infinite-scroll pages rather than only
   among already-loaded rows (todo 3152). The closed options are
   `sort_by=updated_at|created_at` and `sort_order=asc|desc`, defaulting to
   `updated_at` + `desc`. The right-side chat drawer does not expose sort
   controls and always requests the default ordinary-list order
   (`updated_at` + `desc`); its per-location localStorage sort keys from the
   earlier both-mounts ship are ignored. Manager and right-drawer leader pin
   requests stay newest-updated navigation shortcuts and do not take the
   ordinary-list sort mode.
2. As a web user, I want the root manager chat pinned above the list, so that
   my main inbox conversation is always one click away regardless of filters.
   In the right-side chat drawer specifically, when the query is filtered by
   `todo:<id>`, I also want the newest `leader` chat for that trace pinned
   directly below manager, so that I can jump straight to whichever session
   is actually coordinating that todo (this second pin does not apply to the
   left activity-bar panel or to an unfiltered list). Migrated legacy `dev` chats have role `leader` and use the same pin. When that right-drawer `todo:` filter is applied,
   default selection follows the rendered eligible order rather than an
   independent "newest regular list row" pick: if the leader pin is shown,
   select that chat; otherwise select the first regular list result. Manager
   stays a navigation pin and does not win the default under a todo filter
   (todo 3070, role rename todo 4080).
3. As a web user, I want each list row to show the title (first user
   message), timestamp, and badges for trace id, chat id, role, skill, and
   routine, so that I can identify a chat's place in the session tree at a
   glance. List rows also carry `execution_target` (host contract v34; an
   empty string means the default node) so a row can badge the execution node
   without opening the chat (todo 4246).
4. As a web user, I want a running spinner, an interrupted icon, and one
   attention marker per row, so that I can see which conversations need
   attention without opening them. The marker reflects one of three mutually
   exclusive states, `needs_attention`, `unread`, or `none` (an orange marker
   for the first, the existing blue dot for the second, nothing for the
   third). The marker is display-only: attention flags never influence row
   order. Default list order is pure recency (`updated_at` descending, with a
   deterministic internal-id tiebreaker in the same direction as the chosen
   timestamp), so opening a chat or flipping an attention flag never
   repositions its row under the default sort. Running and interrupted stay
   independent execution statuses that render alongside the attention marker,
   not additional attention states.
5. As a web user, I want to filter the list through one compact `key:value`
   query input (GitHub/Lucene style: space-separated terms AND together, a
   repeated key overwrites the earlier one, an empty value like `todo:`
   clears that key, and bare words are free text) instead of a stack of
   separate filter boxes, so that I can narrow hundreds of chats to the ones
   relevant to a task with one field. Values that contain whitespace are
   written and parsed as double-quoted spans (e.g. `routine:"Daily Scan"`);
   a bare value never needs quotes. The recognized keys are:

   | Term | Filters by |
   |------|------------|
   | `todo:<id>` | todo / trace id |
   | `role:<name>` | role |
   | `skill:<name>` | skill |
   | `bot:<name>` | bot |
   | `routine:<name>` / `routine:"Name With Spaces"` | routine name |
   | `tier:<tier>` | bot tier |
   | `tag:<tag>` | exact tag on the todo of the chat's trace |
   | `is:running` | running status |
   | `is:routine` | routine-originated chats only |
   | bare word(s) | free-text search |

   The input surfaces this vocabulary while focused (a one-line key hint, and
   prefix autocomplete on the token under the caret). Choosing a suggestion
   (Tab/Enter or a click on the dropdown option) replaces the active token
   with that key. The raw query string is persisted in localStorage with a
   distinct key per panel location (`left` activity bar vs `right` drawer), so
   filter state survives refresh and view switches without the two mounts
   overwriting each other (todo 3072; same localStorage restore pattern as the
   bot table sort and todo panel query). On the right drawer the host's trace
   filter still takes precedence for the `todo:` term: if the host holds a
   restored `chatListTraceId`, remount re-applies that value over a
   panel-local override (3046 R7/R8).
6. As a web user, I want clicking a row badge to write that badge's value as
   the matching `key:value` term in the query input (replacing any earlier
   term for that key, and auto-quoting the value when it contains whitespace),
   so that I can pivot from one chat to all its trace / role / skill / bot /
   routine siblings in one click.
7. As a web user, I want infinite-scroll pagination, so that old chats load
   on demand instead of slowing the initial view.
8. As a web user, I want a copy-chat-id button on each row, so that I can
   address the chat from the CLI or a dispatch message.
9. As a web user, I want opening a chat to clear its unread marker
   (optimistically in the list, persisted server-side), so that unread state
   reflects what I have actually seen. Opening does not clear
   `needs_attention`: merely reading a question a session is blocked on does
   not unblock the session, so a `needs_attention` chat stays that way until I
   actually reply. Clicking the already-selected row reloads that chat's
   messages and context with the same effect as the shell header's Refresh
   chat and context button (todo 3715). Switching to a different chat still
   loads once through the ordinary path, and a bot or trace-filter change is
   not itself a reload. Clicking a Todo sidebar row body whose latest chat is
   already the selected chat reloads it the same way (todo 3715); a different
   latest chat is an ordinary switch, a todo with no chat still opens Todo
   Detail, and only the most recent todo open may act. The Todo ID badge
   (Todo Detail) is unchanged. This needs the matching host build, so a
   browser running an older cached host must reload once.
10. As a web user, I want the list to refresh when a chat I am watching
    completes, and a manual refresh button, so that statuses stay current.

### GUI: chat detail

11. As a web user, I want opening a chat to load its full message history
    immediately, and to attach a live stream only when the chat is running,
    so that idle history is cheap and running turns are live.
12. As a web user, I want assistant output, tool calls, and tool results
    rendered as they happen, with tool results merged into their pending tool
    call, so that I can follow the agent's work in real time.
13. As a web user, I want a toggle to show or hide intermediate progress
    (tool activity), persisted across sessions, so that I can read a chat as
    either a transcript or a summary.
14. As a web user, I want a context-usage badge (percent of the model window,
    with a token breakdown and turn count on hover), so that I can judge when
    a session is close to needing a restart.
15. As a web user, I want Steer and Stop controls while a turn is running,
    so that I can redirect or interrupt the agent without leaving the view.
16. As a web user, I want a follow-up input once the turn completes, so that
    the conversation continues in the same chat and session.
17. As a web user, I want to share a chat via a public link, optionally
    protected by a password (mine or generated), so that I can show a
    conversation to someone without granting account access.
18. As a web user, I want to select messages and export them as an image, so
    that I can capture part of a conversation for posting elsewhere.
19. As a web user, I want file paths in agent output to be clickable and open
    in the file viewer (resolved against the chat's work dir), so that I can
    jump from conversation to code.
20. As a web user, I want inline rendering of artifact fences (diagrams,
    charts, SVG) and a sources sidebar for citation links, so that rich
    assistant output is readable in place.
21. As a web user, I want a table of contents and a scroll-to-bottom button
    on long chats, so that navigation stays manageable at hundreds of
    messages.
21a. As a web user, I want message attachment images and assistant markdown
     images in a chat transcript to start loading only once their slot has
     positive overlap with the chat scrollport, so that a long image-heavy
     conversation does not fetch every offscreen image up front (todo 3612).
     Initially visible images load normally. Scrolling away and back within
     the same mounted conversation must not refetch an already admitted
     image. Opening a preview may admit the selected attachment even if it
     has not yet been seen in the transcript, without prefetching neighbors.
     Explicit PNG export of selected messages loads those images offscreen
     and waits for them before capture. Switching chats may release
     resources; a hidden public-trace snapshot pane must not fetch while it
     is not shown. Native `loading="lazy"` is not this contract.

21b. As a chat reader, I want non-image `Message.files` attachments in user
     and assistant messages to show filename chips.
     Clicking opens the file in the host File tab. A type that tab cannot
     render (binary, or over 10 MB)
     falls back to its download-only pane. File-only assistant messages must
     survive parsing and empty-tail filtering. Public shares and snapshots must
     show inert chips even if the browser has an owner token. PNG exports
     include the chips without opening a tab or fetching file bytes.

### GUI: sending

22. As a web user, I want to start a new chat by typing a prompt (optionally
    with pasted or uploaded images or any file), so that starting a
    conversation is one action. Attaching a file shows one chip per file with
    its name, size and upload state, and Send waits until every chip is saved.
22a. As a web user, I want a file attachment to fail visibly, never silently:
     a node that cannot receive files names that node, a file over 200 MB or an
     eleventh file is rejected before upload with the limit text, and a failed
     transfer offers retry while the draft and the other chips are kept.
23. As a web user, I want the new chat to appear at the top of the list
    immediately (optimistic update) and its running state to show without
    waiting for the worker, so that the UI confirms my send instantly.
24. As a web user, I want a follow-up send to reuse the chat's existing work
    dir and bot identity, so that the conversation stays in one session.
25. As a web user, I want sending into a running chat to steer it rather
    than start a parallel run (delivery mechanics per the chat-steer PRD), so that
    one chat never has two concurrent workers.
25a. As a web user on a phone or tablet, I want Return to insert a newline
     and to confirm an in-progress Chinese (or other) IME composition instead
     of sending, and I want one always-visible Send button, so that Return
     cannot send by accident (todo 3860). This applies to the module
     new-chat, follow-up, and steer composers and to the host fallback
     composer. Desktop keeps Enter to send and Shift+Enter for a newline.
     The newline policy is an explicit iPhone, iPad, iPod, or Android user
     agent; a Mac-style platform with more than one touch point (iPad
     requesting the desktop site); or a primary coarse pointer that cannot
     hover. A known phone or tablet stays on that policy when a mouse or
     keyboard is attached. The choice is re-read on each keydown. A desktop
     user agent with a fine, hovering primary pointer, including a narrow
     window or a touch laptop, keeps desktop Enter. Missing browser signals
     stay on desktop Enter. Viewport width is not an input. This is a
     heuristic: a Windows tablet that reports a desktop user agent and a fine
     pointer is treated as a desktop. Send stays enabled for an image with no
     text, stays disabled while that submission is in flight, and does not
     drop attachments when the send fails.

### CLI: dispatch (fire-and-forget vs wait)

26. As an agent session, I want `y chat -m` to return immediately after the
    message is accepted, printing only the target chat id, so that dispatching
    a subtask never blocks my own turn.
27. As an agent session, I want to address a dispatch by closed system role
    (`manager` or `leader`), explicit chat id, or skill, independently.
    A role-free skill session has no named persistent address.
27a. `--from-role` resolves from the explicit flag, then `Y_ROLE`, then the
     legacy mapping of `Y_TOPIC`. Only a human terminal with no `Y_CHAT_ID`
     defaults to manager. A role-free child omits `from:` so callbacks are not
     mistaken for top-level manager reports. Trace inheritance is unchanged.
28. A role + trace dispatch resumes that role's chat for the same trace.
    A role-free session continues with `--chat-id`, or by the same-phase reuse
    in 29a. Callers of the deprecated `--topic hr` alias stay role-free.
    Skill names do not provide resume keys.
29. `--new` forces a new chat, including a new role chat. For a role-free
    dispatch, resolution is explicit chat id, then same-phase reuse (29a)
    unless forced new, then creation. A role dispatch keeps role + trace
    resolution unless forced new, and does not use phase reuse. An explicit
    role mismatch fails. Legacy `--topic` maps manager to manager, leader/dev
    to leader, and other names to a default skill with no role. Explicit role
    and skill win.
29a. A role-free dispatch with a trace, an exact work_dir, and a phase, and
     with neither `--new` nor the deprecated `fresh` input, delivers into the
     existing same-phase worker instead of creating another chat. Delivery is
     the same path as explicit `--chat-id`: the message is appended, a running
     worker is steered, and `ChatReadOnly` / `EffortOnRunningChat` still return
     HTTP 409. No match creates a chat. Phase is the leftmost case-insensitive
     `design|plan|impl|review|deploy phase` token in the prompt, falling back
     to a phase-named skill. Candidate phase comes from its first user message
     with the same fallback. The owner, trace, phase, and exact work_dir must
     match; tier, bot, effort and sub-task are ignored. Role chats and archived
     topics are excluded, but running workers and old workers count. The target
     is re-read for the owner before delivery; a vanished row falls through to
     creation. `fresh` is accepted only as an alias of `force_new` (a warning
     is logged) so an old client does not silently reuse. The response is the
     chat id only. New chats persist work_dir before worker launch.
30. As an agent session, I want the dispatch to stamp a machine-readable
    metadata prefix (`[trace:... from:... to:... from_chat:... to_chat:...]`)
    onto the delivered message, so that the receiver can identify the trace
    and reply address without extra lookups.
31. As an agent session, I want callbacks to a root role (manager) rejected
    at the API with a clear error, so that a conversation inbox is never
    treated as a function-call return address.
32. As an agent session, I want a one-shot query to use `--wait` and get the
    assistant's reply text (plus citation references) printed directly, so
    that quick lookups (e.g. a Perplexity fact check) behave like a synchronous
    command instead of a dispatch-then-poll dance.
33. As an agent session, I want `--wait` to time out after a configurable
    period (default 300s), falling back to printing the chat id with an error
    on stderr and a nonzero exit, so that a slow or stuck reply never hangs my
    turn forever.
34. As an agent session, I want `--wait` to detect an interrupted chat and
    exit nonzero with whatever partial reply exists, so that interruption is
    distinguishable from success.
35. As an agent session, I want to attach images and set the working
    directory, bot, or tier on a dispatch, so that a child session starts with
    the right context (bot/tier selection policy per the tier-routing PRD).
36. As a dispatcher, I want a work-dir that conflicts with the target chat's
    existing work-dir rejected with an explicit error, so that a session never
    silently changes its filesystem context mid-conversation.
36a. As a dispatcher, I want an explicit `--tier` value validated against the
     closed set (`tier0`/`tier1`/`tier2`/`tier3`) before any HTTP call, so
     that a typo (or wrong case) fails loudly at my terminal instead of
     silently degrading to `tier2` on the backend (todo 3597 / A4). Omitting
     `--tier` still permits normal default routing; the validation is
     CLI-local and does not change the backend's own empty-pool tier
     fallback.
36b. As a dispatcher, I want an explicit `--skill` value checked against the
     locally installed skills (immediate child directories containing a
     `SKILL.md` under the combined view `/Users/roy/luohy15/.agents-view/skills`,
     the kernel `/Users/roy/luohy15/.agents/skills`, and the user zone
     `/Users/roy/luohy15/.agents-user/skills`) before image
     staging or any network call, so that a misspelled skill name fails at my
     terminal instead of silently producing a session with no skill loaded on
     the receiving end (todo 3597 / A5, todo 4836). This is a caller-local
     preflight, not proof of remote capability: it does not validate an omitted
     skill, role-inferred skill selection, project/plugin skills, or an
     unsynchronized remote installation. Model-visible skill paths use the
     absolute combined view root (`_agents_view_root()`, default
     `/Users/roy/luohy15/.agents-view`, overridable with `Y_AGENTS_VIEW` or
     `AGENTS_VIEW`), never `~`: the worker injects that absolute
     `<view>/skills/<name>/SKILL.md` into every fresh skill preamble and dsh
     sets `DSH_AGENTS_HOME` to the same view root (todo 4836). `Y_AGENTS_ROOT`
     remains the kernel reference root.

36c. A dispatcher may repeat `y chat --new -m ... --env KEY=VALUE` to set
     per-chat launch environment variables, including `CODEX_HOME` and package
     install/cache redirects. `launch_env` is persisted in the chat JSON, without
     a schema migration, and reused for subsequent process launches on both
     agentic backends. Absent values preserve existing behavior. Existing-chat
     sends (explicit id, role lookup, or same-phase reuse) reject a supplied map
     with HTTP 400 rather than changing or silently ignoring it. CLI `--env`
     rejects `--chat-id`, `--at`, and `-i`; use `--new` to avoid implicit reuse.
     Keys must be shell variable names and values strings without NUL. Reserved
     prefixes `Y_`, `OPENAI_`, `ANTHROPIC_`, `CLAUDE_`, `_CLAUDE_` and exact
     keys `PATH`, `HOME`, `TMPDIR` are rejected at admission and filtered again
     at launch. Worker credentials, trace context and auth-mode rules apply
     after the map. This is environment routing, not an OS sandbox or a place
     to store secrets; inline backends have no subprocess environment.

### CLI: interactive and query

37. As a terminal user, I want `y chat -i` to open a streaming REPL (new
    chat, `-l` latest, `-c` specific, `-p` one-off prompt), so that I can hold
    a conversation without the web UI.
38. As a terminal user, I want Ctrl-C during streaming to stop the running
    turn (same interrupt as the web Stop button), so that escape is always
    available.
39. As a user, I want `y chat list / get / search` with the standard time and
    identity filters, so that chat history is queryable from scripts and other
    sessions. `--tag` is one filter shared by `list` and `search`: an exact tag
    on the todo of the chat's trace (chats have no tag of their own), matched
    through the host's single trace-tag predicate.
40. As a user, I want `y chat stop <id>` as an explicit interrupt path, so
    that any surface can stop a runaway turn.

### Underlying lifecycle

41. As a user on any surface, I want my message persisted and the chat marked
    running before the send call returns, so that no message is lost even if
    the worker lags or dies, and every reader sees the running state
    immediately.
42. As a user, I want a message sent to an already-running chat to be
    appended without enqueuing a second worker task, so that steer never
    creates duplicate runs.
43. As a user, I want each chat's backend fixed at first run, so that
    changing my default bot never migrates an existing conversation between
    agent backends mid-session. Agentic backends are `claude_code`, `codex`, `pi`,
    and `agy` (todo 4357; todo 4460). This pins a chat to the runtime that owns its native session
    and keeps that session resumable, and it still pins a chat away from the
    inline query backends. A codex chat stores the Codex thread id; a pi chat
    stores its pi session id; an agy chat stores its Antigravity conversation id. Pi accepts a mid-turn `steer` command on its RPC stdin pipe and keeps the same native session.
    A Codex chat steers in place on the `Y_CODEX_HARNESS=app-server` harness
    (`turn/steer`), which the worker deployment sets. On the fallback `codex
    exec` harness (`Y_CODEX_HARNESS=exec`, or unset) it has no live input
    channel: a message sent while that turn is running ends the turn, and the
    same thread resumes with that message as the next prompt (the chat-steer
    PRD owns the delivery mechanics). The bot
    itself is not pinned: a chat runs on its own bot until a later message
    names a different one, and that bot change is honored (bot name and tier
    follow it) when the name resolves to a runnable bot on the chat's
    backend. Anything else keeps the current bot;
    the routing rules live in the bot-routing PRD.
44. As a user, I want follow-up turns to resume the backend's native session
    (via the stored external session id, only when the work dir still
    matches), so that the agent keeps its full context across turns.
45. As a user, I want a chat created with a skill (defaulting to the role
    for non-root roles) to have that skill force-loaded at session start, so
    that a dispatched session always runs with its intended capability set.
46. As a user, I want every event the running backend emits appended to the
    chat as it happens, so that all surfaces (web SSE, CLI polling, trace
    view) observe the same single source of truth.
47. As a user, I want turn completion defined by one predicate everywhere
    (chat not running and the last message is an assistant message with no
    pending tool calls), so that the web done event, the CLI `--wait` return,
    and completion hooks all agree.
48. As a user, I want a failed backend launch to mark the chat idle and
    append a visible error message, so that a chat never appears stuck
    running with no process behind it.
49. As a user, I want long runs to survive the platform's execution time
    limit via lease handoff between worker invocations, so that a turn's
    length is bounded by the task, not the infrastructure.
50. As a user, I want a completed turn to mark the chat unread and deliver
    the reply to the chat's bound Telegram role (if any), so that I learn of
    completion without watching the screen.
51. As a user, I want simple query backends (Perplexity, plain OpenAI-style
    chat) to run inline in the worker without a VM subprocess, so that
    one-shot questions stay cheap and fast.
52. As an operator, I want chat identity fields (role, skill, trace id,
    backend) immutable once set, with mutation attempts logged and refused,
    so that a chat's place in the session tree cannot drift. Bot name and
    tier are excluded: they are routing state that follows the bot each run
    actually used, so an accepted re-bot is persisted rather than refused.
53. As a user sending a message into a chat that has already used more
    tokens than the recommended context-handoff threshold
    (`min(50% of its context window, 200k tokens, its resume gate minus
    ~20k headroom)`), I want a
    `[context-handoff-reminder]` block before my message's task text (after a dispatch trace prefix),
    stating the session's actual usage, so that the receiving session is
    nudged to wrap up and hand off per AGENTS.md rather than running
    unboundedly long. Because the threshold is clamped below the gate, the
    reminder can arrive before the gate refuses the message.
54. As a running agent session, I want an explicit built-in command
    (`y chat attention [CHAT_ID]`, defaulting to `Y_CHAT_ID`, with `--clear`
    to reverse it) that flips a chat's `needs_attention` signal, so that I can
    announce I am blocked on Roy answering or confirming without the runtime
    guessing it from my prose. This stays a built-in runtime command, like
    dispatch and stop, so a missing chat module can never prevent a running
    agent from signaling that it is waiting.
55. As a user, I want a completed turn's unread marking to never downgrade an
    already-`needs_attention` chat, so that a session's explicit blocked
    signal survives its own completion hook rather than being silently
    overwritten by the same turn's "mark unread" post-hook.
56. As a user, I want any new user message accepted into an existing chat
    (web/CLI send, dispatch, Telegram routed message, Telegram DM append) to
    clear both `needs_attention` and `unread`, so that replying always
    resolves whatever the chat was waiting on or announcing.
57. As a user, I want a monitoring lease acquirable only for a live run of
    the same generation, so that a finished run's record can never be
    re-tailed and a replayed stream event is never stored twice, while
    distinct tool results that share one event uuid still persist (todo 3496).
58. As a web or CLI client, I want `GET /api/chat/messages/snapshot` and
    `GET /api/chat/messages` to accept an optional `tool_content_limit=<n>`
    (`n` an integer in `0..1000000` characters; anything else is 422) so that
    large `role="tool"` results can be truncated on an explicit opt-in. Absent
    the parameter, the payload is field-for-field identical to the untruncated
    response. Truncation applies only to a tool message that has a non-empty
    `tool_call_id` unique within the chat and whose `content` is a string
    longer than `n`; that message then carries `content_truncated: true`,
    `content_length` (full character count), and a shortened `content` (first
    `n` characters plus a one-line marker). User and assistant prose,
    `tool_calls`, `arguments`, ordering, indexes, `running`, and `interrupted`
    are untouched. A tool message without a `tool_call_id`, or whose id
    matches more than one message, is never truncated, because the content
    route could not retrieve it (404 / 409).
59. As a client that opted into truncation, I want
    `GET /api/chat/messages/content?chat_id=&tool_call_id=` to return
    `{chat_id, tool_call_id, role, content, content_length}` for that one
    stored tool result so I can load the full output on demand. Lookup is
    owner-scoped through `chat_service.get_chat(user_id, chat_id)`: 404 for an
    unknown or other-owner chat and for an unmatched id, 409 if the id matches
    more than one message, 401 without a token. Retrieval returns whatever
    that `tool_call_id` currently holds; nothing is spliced into a stale
    string.
60. As an agent session using `y chat --wait`, I want snapshot polls to opt
    in at `tool_content_limit=4096` so large chats stay cheap to wait on, and
    I want an interrupted wait whose last message is a truncated tool result
    to fetch that result in full through the content route before printing, so
    the terminal still shows the complete partial output. A completed wait
    still prints the last assistant message (unchanged by truncation).
61. As a chat reader, I want a generic or MCP tool call (any tool without a
    specialized view, such as `mcp__connector_0__GLOBAL_QUOTE`) to show the
    arguments it was submitted with: a `key=value` summary in the header, and
    a labeled Input block above a separate Output block when expanded. This
    holds while the call is pending, after it completes, and after reload;
    empty arguments show no header summary and `(no arguments)` as Input.
    Bash, file, search, todo, and skill tools keep their existing views.
62. As a chat owner, I want fresh and resumed launches on the dsh, claude_code
    and codex backends to carry the node's validated kernel version and the
    same composed global instructions (user zone plus kernel), so that Codex
    loads the global `AGENTS.md` deployment rules like the other backends.

## Implementation Decisions

- **One record, many readers.** The chat row owns the ordered message list
  (JSON), identity metadata, derived status, and unread flag. Workers write
  messages into it as the backend emits them; every surface reads the same
  row. There is no separate streaming channel with its own state: the web SSE
  endpoint and the CLI `--wait` loop are both pollers over the persisted chat.
- **Three-state attention model (todo 3137).** Every chat carries two
  booleans, `unread` (existing) and `needs_attention` (additive: `chat`
  gained a `needs_attention BOOLEAN NOT NULL DEFAULT false` column). The
  projected state a reader sees is `needs_attention` > `unread` > `none`, in
  that precedence: `needs_attention` wins even if legacy or racing writes
  temporarily leave both booleans true. `needs_attention` is never inferred
  from turn content or punctuation — the runtime cannot reliably classify
  whether a successful assistant turn is a completed result or a question, so
  the state has one explicit producer: `POST /api/chat/attention` /
  `y chat attention [CHAT_ID] [--clear]`, owner-scoped like every other
  per-chat mutation (a missing or cross-owner chat both 404 identically
  because the lookup itself is scoped to the authenticated owner). All
  attention/unread writes go through raw-SQL repository setters
  (`set_chat_attention`, `clear_attention_and_unread`,
  `mark_completion_unread`, `set_chat_unread`) that never touch `updated_at`, so toggling either
  flag never bumps a chat to the top of the recency-ordered list on its own.
  All four take `user_id` alongside `chat_id` and filter on both in the
  SQL predicate, not `chat_id` alone: `(user_id, chat_id)` is the unique key
  on `chat` (see identity allocation below), so a public chat id is only
  unique per user and a `chat_id`-only predicate could mutate a different
  user's same-id row. Every caller threads its already-known owner through:
  the API endpoint and the four other inbound-reply write sites use the
  authenticated request's `user_id`, the three worker completion sites use
  the `user_id` already carried on their process/proc record. Read/unread
  setters also require the owner; snapshot, SSE, and explicit mark-read
  requests pass the authenticated request's `user_id`.
  Three transition rules compose the lifecycle:
  - **Completion preserves a stronger state**: successful completion marks
    `unread` only when `needs_attention` is false (`mark_completion_unread`),
    so a turn that called the attention command mid-run is not immediately
    downgraded by its own completion hook.
  - **Opening clears only `unread`**: inspecting a chat's content does not
    resolve what it is blocked on.
  - **Accepting a new user message clears both flags** (`clear_attention_on_reply`
    / `clear_attention_and_unread`), wired at all five existing-chat inbound
    write sites (the same five as the handoff-reminder mechanism below): a
    reply resolves whatever the chat was waiting on or announcing, whether it
    lands on an idle chat or steers a running one.
  - Ordinary list queries (`storage.repository.chat.list_chats`) accept
    optional closed `sort_by` (`updated_at` | `created_at`) and `sort_order`
    (`asc` | `desc`), defaulting to `updated_at` + `desc` so callers that omit
    them keep the pure-recency order from todo 3141. Ordering is applied after
    every filter and before offset/limit. The chosen timestamp column is paired
    with internal `id` in the same direction as the deterministic pagination
    tiebreaker; `id` stays SQL-only and is never exposed in response payloads.
    On the `created_at` branch only, `created_at_unix` uses `NULLS LAST` in both
    directions: a large historical cohort has NULL `created_at_unix` (and no
    recoverable source column), and Postgres would otherwise put those rows at
    the top of `desc`. The `updated_at` branch stays without an explicit NULLS
    clause so `idx_chat_user_updated` remains usable (`updated_at_unix` has no
    NULLs in production). Attention flags are display-only markers and never
    influence row order, so opening a chat or flipping an attention flag never
    repositions a row under the default sort, and `limit=1` pin fetches remain
    "newest updated".
  - The module contract (`agent.module_host.chat_list`) exposes
    `needs_attention` alongside the existing `unread` (todo 3137, contract v6)
    and optional `sort_by` / `sort_order` (todo 3152, contract v7, floor for
    the chat module). The `chat` module's UI (marker rendering, left-sidebar
    sort controls with a fixed default order on the right drawer,
    `min_backend_version`) is that module's surface, documented in
    `code/y-module/chat/README.md`.
- **Synchronous accept, asynchronous run.** Every send path (create, message)
  persists the user message and sets `running` before returning, then
  enqueues a queue task (SQS in production, Celery filesystem broker in dev)
  carrying the chat id plus routing hints. If the chat is already running, no
  task is enqueued; the running worker's steer polling picks the message up
  (mechanics owned by the chat-steer PRD). Todo 3643 adds a reserved run
  identity and locked closeout arbitration shared with acceptance: closeout
  either retains busy ownership for pending input or exposes idle before the
  next acceptance queues its run. Native input acknowledgment, result boundaries,
  and whole-run recovery remain authoritative in `docs/prd/chat-steer.md`.
- **One accept-body primitive, one authoritative route (todo 3167).**
  `storage.service.chat.deliver_user_message` is the single place that builds
  the user `Message` (handoff reminder folded in), appends it, saves the chat
  exactly once, clears attention, and enqueues the worker only when the chat
  wasn't already running. It is shared by every existing-chat inbound write
  site: `POST /api/chat/message`'s dispatch-shaped and non-dispatch arms, and
  both Telegram sites (routed message, DM append). The DM-append site absorbs
  the former manager-only "steer a busy root chat" special case: since the
  primitive's already-running check is role-agnostic, a busy chat on *any*
  role now steers instead of enqueueing a parallel run, not just `manager`
  (a deliberate behavior change, not just a refactor). The prior duplication
  (`/message` and `/notify` each re-implementing this body, plus three more
  copies in `telegram.py`) collapsed to one primitive; the former `/notify`'s
  existing-chat arm additionally did a redundant second DB write
  (`append_message` read+save, then a second save) that this removes. The
  primitive raises domain errors only, never `HTTPException`; HTTP-shaped
  target resolution (404/400/409) stays in the controller.
- **A request is dispatch-shaped iff it carries any of `trace_id` /
  `from_role` / `from_chat_id` / `role` / `skill` / `force_new` (or legacy topic aliases).** Only
  dispatch-shaped requests to `POST /api/chat/message` get the
  `[trace:… to_chat:…]` prefix, root-role rejection, role/skill stamping on
  a fresh chat, and may create a chat without an explicit `chat_id`.
  Non-dispatch requests (web send, `y chat -i`) require `chat_id` and behave
  exactly as the pre-unification `/message` route always did. The CLI
  sends supplied canonical `role` / `from_role` and transition aliases `topic` /
  `from_topic` for version skew. The API prefers explicit canonical fields.
  Sender identity follows story 27a; role-free sessions omit `from:`.
  Target resolution follows stories 28 and 29. Only manager creation releases
  prior effective manager roles and archives their manager topic mirrors.
- **CLI-local closed-choice validation, confined to the `-m` dispatch path
  (todo 3597 / A4, A5).** `--tier` is `click.Choice(['tier0', 'tier1',
  'tier2', 'tier3'])`, exact spelling, case-sensitive; an invalid value fails
  with Click usage exit 2 before any HTTP or image-staging call, independent
  of whether `--bot` is also given. This only catches "wrote it wrong":
  the backend's own empty-pool fallback to `tier2` for an unmatched tier is
  unchanged, and choosing which tier to use is out of scope (a B-class,
  judgment-shaped classifier per `pages/audit-3595-closed-choice-decisions.md`).
  An explicit `--skill` is checked against the immediate child directories
  containing a `SKILL.md` under the combined view
  `/Users/roy/luohy15/.agents-view/skills`, the kernel
  `/Users/roy/luohy15/.agents/skills`, and the user zone
  `/Users/roy/luohy15/.agents-user/skills`, resolved
  fresh on every invocation (not frozen at CLI import), before image staging
  or any network call; an unknown/empty name or an unreadable inventory root
  raises `click.BadParameter` naming the option, the resolved roots, and (when
  available) the installed names. This repo carries no server-side or
  Python skill-discovery helper, so the CLI owns a small local directory
  scan rather than calling into one. It is a caller-local preflight, not
  proof that the receiving process can actually load the skill: an omitted
  `--skill`, role-inferred skill selection, project/plugin skills, and an
  unsynchronized remote installation remain unverified. The worker's
  model-visible skill root is separate and canonical (todo 4836): a fresh skill
  preamble names the absolute `<view>/skills/<name>/SKILL.md` under the combined
  view root (`_agents_view_root()`, default `/Users/roy/luohy15/.agents-view`,
  overridable with `Y_AGENTS_VIEW` or `AGENTS_VIEW`, never `~`), and dsh's
  `DSH_AGENTS_HOME` is set to that same view root so its native skill discovery
  and the preamble agree on Linux and Mac nodes. `Y_AGENTS_ROOT` remains the
  kernel reference root.
- **Trace/role dispatch env precedence, confined to the `-m` dispatch path
  (todo 3597 / A1).** `--trace-id`, `--from-role`, and the pre-existing
  `--from-chat-id` all resolve as nonempty explicit flag > nonempty
  environment value (`$Y_TRACE_ID` / `$Y_ROLE` / `$Y_CHAT_ID`) > terminal
  default (absent / `manager` only outside an agent session / absent). Resolution happens
  inside `_fire_and_forget` at invocation time, not as a static Click option
  default, so a value exported between two `y chat` calls in the same
  process is honored on the next call; an empty string is treated as unset,
  matching the pre-existing `--from-chat-id` behavior. `-i`, `-p`, and the
  browse/runtime subcommands are unaffected: they never read this trio.
  `--chat-id` (the destination) is never inferred from `$Y_CHAT_ID`; only
  the caller-identity field (`--from-chat-id`) reads it.
- **Same-phase worker reuse is bounded and fail-open (todo 4159).**
  The creation branch enforces story 29a by delivering into the match.
  SQL narrows by owner, trace, and null role, newest first. At most 20 rows and
  1M transcript JSON characters are hydrated, with early exit on the first
  matching phase and exact work_dir. No worktree registration is required.
  Every body SELECT enforces its remaining character budget and actual returned
  length is accounted before parsing. A PostgreSQL-local one-second timeout
  applies per statement, not end to end. Budget exhaustion or lookup failure
  allows creation. These are work budgets, never retirement or age inference.
  The lookup and delivery are not a transactional uniqueness guarantee for
  simultaneous dispatches. The response has no `resumed` field.
- **`POST /api/chat/notify` was removed outright, not kept as an alias**: Roy
  confirmed every CLI install upgrades in lockstep with the API deploy (no
  out-of-band PyPI consumer to protect), so the CLI's `_fire_and_forget` was
  repointed at `/api/chat/message` (field renamed `message` → `prompt` to
  match) in the same change that deleted the route, rather than staging a
  deprecation window.
- **Root-role callback rejection** is enforced at the API on the resolved
  target chat's role, with the `--new` escape hatch only for starting a fresh
  root session. The root role set is currently the single hard-coded name
  `manager`.
- **Trace metadata rides in-band**: a dispatch-shaped `/api/chat/message`
  request prefixes the message with
  `[trace:<id> from:<role> to:<role> from_chat:<id> to_chat:<id>]`
  (omitting absent parts) rather than using a side channel, so any backend
  sees the routing context as plain text. The same context is exported to the
  subprocess as environment variables.
- **Status is derived, not stored independently**: `running` →
  `interrupted` → `idle`, computed from the chat flags at save time and
  denormalized to an indexed column for list filtering. Title (first user
  message, truncated) and search text (concatenated user + assistant text)
  are likewise denormalized at save time. Search also matches an exact chat
  id alongside case-insensitive title/text substrings. Title and search text
  are matched with `lower(...) LIKE '%term%'` down pg_bigm GIN expression
  indexes from manual migration 4688, because pg_bigm indexes every 2+
  character run, including CJK. The pg_trgm indexes from migration 3810 are
  dropped by migration 4688 (`4688_drop_chat_trgm.sql`): nothing served off
  them once a 2-character pattern kept no trigram, and they cost ~193 MB plus
  one GIN insert per save. One-character patterns remain a scan.
- **Completion predicate** (shared by the SSE done event and CLI `--wait`):
  not running, not interrupted, and the last message is an assistant message
  without tool calls. Interruption is a separate terminal signal carrying its
  own done status.
- **Interrupt is a flag, not a signal**: stop sets `interrupted` on the chat
  row; the running worker's poll loop observes it and tears down. Any surface
  can set it.
- **Backend dispatch in the worker**: Perplexity and OpenAI-style backends run
  inline (message-list in, reply out, no VM). Agentic CLI backends are
  `claude_code`, `codex`, `pi`, and `agy` (todo 4357; todo 4460). All launch as a detached tmux
  subprocess on the chat's node over SSH, are registered in a process table
  (DynamoDB) for monitoring, and are tailed by a monitor loop that appends each
  streamed event as a chat message. Each resumes its own native session.
  An unset backend defaults to claude_code; any other backend is rejected with
  a clear launch error rather than falling through, so a chat still carrying a
  removed backend's session id can never launch `claude -p -r` against an
  unresumable handle.
- **Global instructions and kernel version on launch (todo 4851).** Codex
  starts from `$CODEX_HOME/AGENTS.md` with `--ignore-user-config` kept: the
  app-server harness's staged private home links `AGENTS.md` to the combined
  view's `AGENTS.md` (`<view>/AGENTS.md`), and the exec fallback, when the chat
  has no explicit `CODEX_HOME` and is not exam-isolated, stages a private
  `/tmp/cc-<chat_id>.codex-home` whose `sessions` links
  `$HOME/.codex/sessions` and whose `AGENTS.md` links `<view>/AGENTS.md`,
  exports `CODEX_HOME` for the launch, and removes the private home on wrapper
  exit. An explicit `CODEX_HOME` (benchmark/exam isolation) keeps its existing
  staging and receives no injection; a failed `AGENTS.md` link or exec staging
  logs a warning and the launch continues. The dsh, claude_code and codex
  launch specs carry the worker's kernel root, and the shared detached launch
  reads the node's `VERSION` and `CHANGELOG.md` over SFTP once before staging,
  validates them with the publisher's `read_version` / `validate_changelog`,
  and prepends `[y-agent] Kernel version: <version>` to the fresh or resumed
  prompt ahead of the language directive and skill preamble; Codex app-server's
  `after_initial` `turn/start` reuses that same prompt. A missing, malformed or
  mismatched pair omits the line after a warning instead of injecting a wrong
  value. The version is never a repository or `AGENTS.md` constant; pi and agy
  launches are unchanged.
- **A dead stdout reader ends the turn instead of hanging** (todo 4451): the
  Claude Code launch wrapper pipes the CLI through a `grep` that drops
  thinking-token lines into `/tmp/cc-<chat>.stdout`. If that reader exits while
  the CLI is still running (for example `/tmp` fills up), the wrapper kills the
  stdin tail so the CLI sees EOF, exits with the reserved code 200, and the run
  reaches a terminal error naming the stdout reader instead of idling to the
  one-hour hard timeout. A full run dir is also diagnosed as what it is: when
  the exit record is absent or empty (the write itself failed) or carries the
  reserved code, a `No space left on device` line in that attempt's stderr
  makes the terminal error name `/tmp` disk exhaustion and the unwritable exit
  record; the "tmux session vanished" wording is used only without that
  evidence (todo 4487).
- **Run-dir growth is bounded and checked before a launch** (todo 4487): every
  detached launch first sweeps harness-owned attempt data under the node's run
  dir. A chat's `cc-*` group is deleted as a whole, oldest first, until the
  total is back under 1 GiB; a group is skipped while its `cc-<chat>` tmux
  session is live on either socket or while any member is younger than 60
  minutes, and a chat's staged `y-mcp-*` directories travel with its group
  (unmapped ones only after 24 hours). The sweep never fails a launch. A
  socket tmux confirms has no server counts as empty, but any other tmux
  failure makes the live set unknown and deletes nothing. Eligibility is
  lock-authoritative: launch staging and every destructive path (terminal
  cleanup, GC, reaper) take one advisory lock per chat, and nothing measured
  before the lock authorizes a deletion. GC orders candidates from a coarse
  snapshot only, then re-lists, re-stats and re-probes the chat under its lock;
  the reaper probes that chat's session only after locking; terminal cleanup
  reads mtime and identity only after locking. A busy lock keeps the group for
  a later pass. Launch staging has no unlocked path and touches no shared
  path before ownership is confirmed: the stale-session teardown, attempt-log
  reset, floor-refusal record, and staging all happen only inside the lock. An
  unconfirmed lock acquisition fails the launch with a terminal error naming
  the chat, leaving an existing same-chat session and its attempt files intact. Only bytes actually removed count
  toward the budget, so an undeletable group does not stop later
  reclaimable ones. After
  the sweep, a launch needs 500 MB free, or 700 MB for the codex app-server
  harness that stages a ~96 MB home; below the floor it refuses with a
  terminal, result-shaped error naming the free MB and the floor instead of
  starting a turn that cannot write its logs (if even that record cannot be
  written, the refusal is raised through the launch error path instead). A
  turn that ends (completed, errored, interrupted, or hard-timed-out) removes
  its staged images, codex home and MCP directories that predate its terminal
  state and runs under the same per-chat lock, so a next turn's staging is
  kept. Every removal of a staged Codex home first copies its rollout back to
  `$HOME/.codex/sessions` (the app-server EXIT trap is a no-op in todo 4476),
  and a failed copy keeps the home, so a hard timeout, the reaper or the
  budget GC never deletes the only resumable rollout. A launch that finds such
  a retained home salvages its rollouts into the resume source before
  recreating the home, and a failed salvage aborts staging with the home
  intact. The orphan reaper removes
  the codex home of a
  wrapper it kills when no live session of that chat remains.
- **Session continuity**: the backend's native session id lives in the chat's
  `external_id`; a follow-up resumes it only when the chat's stored work dir
  matches the resolved cwd, otherwise a fresh session starts. Work-dir
  conflicts on send are rejected, not silently rebased. The column rule applies
  to all three agentic backends. A refused handle is cleared only on that backend's
  own positive evidence (todo 2930 for Claude Code, todo 4326 for Codex).
  - **The `external_id` column is authoritative.** `chat` persists the field
    both in its `json_content` blob and as a promoted column; the column is
    what the runtime reads, and NULL there means "no resumable session" rather
    than "look in the blob". So clearing a session handle in SQL works, and no
    tool may re-derive the column from the blob's copy.
  - **A refused `claude_code` handle is dropped, on the CLI's own evidence only.**
    When a resumed Claude Code turn is refused,
    the handle is cleared so the next turn starts fresh
    instead of retrying it forever, and the turn reports the refusal by name
    instead of a bare "exited with an error". The evidence is the CLI's own
    `No conversation found with session ID` message, read from the run's final
    `result` event (its structured `errors` list — the shape a refusal actually
    produces: an error result event, not the absence of one) or, if a run left no
    result event at all, from that run's stderr. Only those two, and only the
    structured field — never text the model itself authored, which can quote the
    message. No other failure clears the handle: a launcher that never started
    the CLI, an external kill, or a CLI-level startup failure all keep it,
    because those are not evidence about the session and are correlated across
    chats. Missing or reworded evidence keeps the handle too, costing one wedged
    turn rather than risking a live session. A refused turn also never *writes* a
    handle, whatever the column currently holds: the refusal names the id it
    rejected, so persisting it would resurrect a dead handle into a column
    cleared out of band (by migration SQL) while the turn was in flight.
  - **Pi session and completion contract** (todo 4357). A pi launch never
    resumes a foreign backend's handle; a work-dir mismatch starts fresh.
    Missing/refused pi sessions fail without automatic fresh-session retry.
    Pi 1.5.2 runs `--mode rpc --approve` behind a `tail -f` stdin pipe
    (todo 4476), inheriting node settings/extensions. Setup writes `get_state`,
    `set_steering_mode all` and the launch `prompt`; a steer appends a `steer`
    command instead of ending the turn. The session id comes from the
    `get_state` response (RPC mode has no session header).
    A provider requires base URL, model, and key; the per-launch atomic
    models.json merge changes only `y-<bot>`, uses `anthropic-messages` with
    `authHeader: true`, and references `$Y_PI_API_KEY` (never a key on argv).
    Known model context windows are included; otherwise pi's default applies.
    `agent_end` may precede automatic retries/compaction and never completes a
    live run. `agent_settled` is terminal: it retires the run's open inputs and
    tears down the long-lived RPC session. An `agent_end` with `willRetry: false`
    is also accepted at clean EOF with exit 0 and a dead process. An assistant
    error remains an error unless a later successful retry replaces it.
    Startup failures use the shared bounded/redacted stderr diagnostic.
    Pi's final assistant `usage` is normalized at closeout (`pi_request` with
    `timestamp + durationMs`) so the resume gate can measure a resumed chat;
    reasoning-effort mapping remains out of scope. Pi persists no context
    window, so the handoff reminder and context badge stay unavailable.
  - **A Codex launch never resumes another backend's handle** (todo 4326).
    Continuation routing is todo 4328: a stored bot that now resolves to
    another backend fails the launch, and the stored `external_id` stays.
    If a Codex command is still assembled for a chat whose stored backend is
    not Codex, that launch raises the same mismatch and does not pass the id
    to `codex exec resume`. A Codex thread resumes only when the work dir
    still matches; otherwise the turn starts fresh.
  - **A refused Codex thread is retried once, on the CLI's own evidence only**
    (todo 4326). The only authorizing signal is the current attempt's stderr
    line `Error: thread/resume: thread/resume failed: no rollout found for
    thread id <attempted id> (code -32600)`, with exit code 1 and no usable
    stdout. A generic exit 1, an auth failure, a bad model, a missing binary
    or work dir, a timeout, SIGTERM/SIGKILL, or text the assistant wrote do
    not qualify. The Codex app-server harness feeds the same gate: its
    `thread/resume` `-32600` "no rollout found for thread id <id>" is mapped
    to that stderr shape before the decision, so the evidence rule does not
    depend on which harness produced the launch.
    The retry reuses the same pending input, skill preamble,
    node, cwd, provider, model, effort and trace. The transcript is kept, and
    one assistant note says native continuity was lost. Only that same refused
    id is cleared, and only for the current run; a newer id is left alone. A
    second refusal, a lost claim, an interrupt, or a stale run does not launch
    another retry and does not repeat terminal hooks.
  - **Codex startup failures name the cause** (todo 4326). When a turn ends
    with no result event, the user-visible error includes the exit status
    and a bounded 4 KB excerpt of that attempt's stderr. A `turn.failed`
    event keeps its own message. Control sequences
    are stripped and credential-shaped values are redacted. Missing or
    unreadable stderr still reports the exit status. Each launch clears that
    attempt's stdout, stderr and exit files before preflight, so a previous
    run cannot supply the excerpt or the refusal signal.
  - **Codex retry notices are progress, not failure** (todo 4420). A top-level
    `error` event, including `Reconnecting...`, is a transient notice. The same
    turn's later `turn.completed` clears it: the turn stays `completed`, and the
    notice is not appended as an assistant message. `turn.failed` stays fatal
    even if a completion event is also present. An `error` with no later
    `turn.completed` still fails the turn. A failed turn keeps one bounded
    diagnostic prefixed `Codex turn failed:` (or the existing `Codex exited...`
    startup text) so it cannot be read as model output. A steer still ends the
    turn as completed when the only prior protocol event was a transient notice.
- **Identity immutability**: backend, skill, trace id, and routine id
  are write-once at the repository layer; later saves keep the existing value
  and log a warning on attempted mutation. Role is assigned only at insertion
  and cleared by manager release. Saves and acceptance never assign its column;
  reads derive the effective role using the transition mapping. Bot name and tier are deliberately
  not in that set (todo 2930): they record which bot a run used, and a
  same-backend bot change accepted by the worker must be persisted, so the
  repository takes the new value and only refuses to let an unset one clear
  a persisted one. Root (manager) chats deliberately never persist a trace id
  (a root participates in many traces; per-message metadata carries trace
  context instead).
- **Chat identity allocation is collision-free and insert-only** (todo 3131):
  a `chat_id` is a 6-hex public id. Generated creation goes through one shared
  allocate-and-insert boundary (`chat_service.insert_generated_chat` /
  `_insert_generated_chat_sync`, used by `create_chat` when no id is supplied
  and by every other create site) that retries the full mint+insert on
  `ChatIdCollision` up to five attempts, so a DB unique-constraint race is
  recoverable rather than user-visible. Creation never upserts: `insert_chat`
  / `add_chat` insert a new row and raise `ChatIdCollision` on the pre-check
  or on the `UNIQUE (user_id, chat_id)` constraint, so a new dispatch can never
  silently overwrite an existing conversation or its running VM session.
  Caller-supplied ids are single-attempt only and surface as HTTP 409 on
  `POST /api/chat`. Re-dispatching an existing chat under a different
  trace/role/skill is legitimate; the worker logs a loud mismatch warning
  with both values and keeps the persisted identity (write-once). Historical
  overwrite damage is unrecoverable for lost messages; identity-column repair
  is a maintainer-only SQL step, never automatic.
- **Lambda time limit**: the worker releases its monitoring lease before the
  deadline and re-enqueues itself; the next invocation resumes tailing from
  the stored offset. This is core lifecycle; steer-specific handoff behavior
  (consumed-message continuity) is in the chat-steer PRD.
- **CLI `--wait` is client-side polling** of the snapshot endpoint (2s
  cadence) applying the shared completion predicate; the server has no
  blocking-wait API. Timeout and interrupt both exit nonzero, printing the
  chat id (timeout) or partial reply (interrupt) so callers can degrade to
  fire-and-forget semantics. Wait polls pass `tool_content_limit=4096`; only
  the interrupted branch resolves a truncated last tool message through
  `/api/chat/messages/content` before printing (todo 3515).
- **Composer file attachments** (todo 4642): every composer entry (picker,
  drop, paste) accepts any file, with no type gate anywhere. Images
  `jpeg/png/gif/webp` keep the native `image_uploads` path; every other file,
  HEIC and PDF included, takes the existing `/api/upload` staging path, so no
  bytes ride the chat request and no base64 file transport exists.
  `POST /api/chat/attachments/authorize` admits one file: it checks chat
  ownership, the chat's execution node, and composes
  `dest_dir = <Y_AGENT_ATTACHMENTS_DIR>/chat/<batch_id>`; the browser never
  names a VM path. The browser then posts straight to S3 under the same
  presigned POST, exact-length/checksum conditions and version rules as the
  File module (200,000,000 B per file, ten files per message); polling and
  retry stay on `/api/upload/active` and `/api/upload/{id}/retry`.
  A send carries `attachment_upload_ids` (at most ten, each at most 36
  characters), on create and on every send arm. The server resolves one
  owner-scoped `upload_job` lookup into `Message.files` paths and requires
  `status == "saved"`, which proves placement on the node: an unknown id is a
  400 and a still-transferring one a 409, never a silent drop. The worker
  renders one `[attached file] name (mime) at path` line per file on both
  launch and steer. Nothing is extracted or inlined: the file already sits on
  the node, so the agent reads it with its own tools when it matters, at the
  cost of one prompt line per file. A node without file placement
  (`supports_files`, the same direct-VM boundary as `supports_images`) returns
  a 422 naming the node from the authorize route and from the send, before any
  byte or row exists. Chips show name, size and state (uploading percentage /
  waiting / failed with retry); Send waits for every chip to be saved, drafts
  and chips survive a failure, and a file-only message is allowed.
- **Composer Return key** (todo 3860): module `ChatInput` (new chat,
  follow-up, and steer) and host `ChatFallbackView` share one heuristic,
  duplicated per bundle because the module does not import host product
  code. On a newline-policy device, Enter is not prevented and is not
  submitted, so the textarea keeps the browser's own newline. IME
  confirmation (`isComposing`, the composition session, and legacy keyCode
  229, including Safari's composition-end-before-keydown order) never
  sends. `enterKeyHint="enter"` is set on both chat textareas. The module's
  document-level Enter shortcut uses that same policy, ignores
  `defaultPrevented`, and does not intercept a focused button, link,
  select, or contenteditable. Each composer has one text-labeled Send
  control at the far right of the input row, including on a phone, so the
  module toolbar under the field cannot push it off screen. Send is one
  line tall (`h-5 max-h-5`), so an empty field stays a single line, and
  `self-center` keeps it centered once the field grows. Submit
  paths share an empty/busy guard plus a synchronous in-flight ref taken
  before image conversion; a rejected send unlocks and keeps attachments.
  Chat running state is not that guard. Plan:
  `pages/plan-3860-tablet-chat-return.md`.
  The composer textarea is the visible editable element at every viewport width (todo 4038).
  The composer inserts pasted plain text from the paste event itself, like the
  CodeMirror editor, instead of relying on the browser's native paste (todo
  4050). Module search and filter fields use the shared `SearchInput`
  (`shared/ui/search-input.tsx`), which owns that same paste path.
- **Web streaming**: detail view loads the snapshot, then opens SSE only when
  the chat is running; the SSE stream re-polls the chat row and emits new
  messages by index, ending with a done event from the completion predicate.
  SSE checks ownership before opening the stream and on every refresh.
  Stop and mark-read also require ownership; missing and foreign chat ids
  return the same 404. Stop persists changes with the owner's id as well.
  On done the client re-fetches the snapshot as ground truth. Host
  fallback/share views omit `tool_content_limit` and keep the legacy full
  payload. The chat module may opt in at 8192 on both URLs and load full
  tool output via the content route (todo 3515; module half is a later
  delivery).
- **Visibility-triggered chat images** (todo 3612): host-owned
  `ChatImageScope` / `ChatImage` / `ChatMessageImages` (`@y/host` contract
  v15) gate attachment fetches and markdown `src` on IntersectionObserver
  against the actual overflow element (`rootMargin: "0px"`, threshold 0,
  positive intersection width and height). Resource identity is source kind
  plus exact path/URL within one conversation/share scope. Preview admits
  only the selected target; PNG export uses an explicit export scope and
  waits on pending image markers plus `img` load/error, bounded like the
  existing capture wait. Host fallback, public share, and public trace
  snapshots share the same leaves. The chat module consumes them; that half
  is a separate candidate.
- **Opt-in tool-result truncation** (todo 3515): `tool_content_limit`,
  `content_length`, and the slice are all Python `str` code points (on
  measured tool output, 1.00 to 1.14 bytes per character). Identity is
  `tool_call_id`, never list index: `Chat.from_dict` re-sorts by
  `unix_timestamp` on every read. Duplicate ids stay untruncated so the 409
  content-route branch cannot hide full output. Host share
  (`/api/chat/share`) is unchanged and still returns full messages.
- **Snapshot timing and duplicate-args drop** (todo 3818): the snapshot sets
  `Server-Timing: db;dur, build;dur, app;dur` (plus `cold;desc="first"` on a
  process's first snapshot). When `tool_content_limit` is present, snapshot and
  SSE omit a role=tool message's `arguments` if the same-chat assistant
  `tool_calls` entry with that id carries equal parsed arguments; orphans,
  mismatches, parse failures and duplicate ids keep them. Absent limit stays
  byte-identical to before.
- **Sharing** copies the chat (optionally truncated to a message path) under
  a public share id owned by the default user, deduplicated by origin chat and
  message; password protection stores only a hash and rate-limits attempts.
  Public reads require a share copy with `origin_chat_id` set; an ordinary
  default-user chat returns 404 even when its id is known.
- **Post-turn hooks** (Telegram reply delivery, unread marking, plan-to-todo
  extraction, trace registration) run in the worker after completion, keyed
  off the same chat record.
- **Handoff reminder is prepended at write time, in-band** (plan-2951, folded
  into `deliver_user_message` by todo 3167): every existing-chat inbound write
  site (`/api/chat/message`'s dispatch and non-dispatch arms, Telegram routed
  message, Telegram DM append/steer) prepends the handoff reminder to the
  persisted message content itself rather than at prompt-assembly time,
  so steer (which forwards `msg.content` verbatim into the live stdin pipe)
  and Lambda-handoff turn relaunches (which reread already-persisted
  messages) both see it for free with no separate recomputation path. At
  most one reminder is appended per pending batch: before appending, the
  helper scans backwards from the end of `chat.messages` to the first
  non-user message, and skips if the marker is already present in that
  trailing run, so several steer messages arriving in one over-threshold
  window don't each get their own copy.
- **Handoff threshold is `min(50% of context window, 200k tokens)`, not a flat
  ratio** (todo 2951 revision, supersedes the original 20%-ratio decision): a
  flat percentage fired 5x earlier in absolute terms on a 200k-window bot than
  on a 1M-window (fable-class) bot. The absolute cap makes the trigger mean
  the same token budget everywhere: a 200k-window bot fires at 50% usage
  (100k tokens), a 1M-window bot fires at 20% usage (200k tokens). The
  reminder wording states the session's actual usage percentage and token
  count rather than a fixed threshold percentage, since the effective
  percentage now varies by window size.
- **The threshold is clamped below the resume gate** (todo 4648 P1, in both
  `maybe_append_handoff_reminder` and `build_target_reuse_check`): the limit is
  `min(0.5 * window, 200k, gate - headroom)`, with headroom = min(20k, 20% of
  the gate). Without it, a 1M-window chat whose gate is 100k could never see
  the 200k reminder before the gate started refusing its messages. The clamp
  is ordering only: the gate's own refusal threshold is unchanged and never
  reads the reminder threshold. When the gate is known the reminder also names
  it.

### Context handoff visibility and reuse advice (todo 4211)

- The advisory threshold is the same `min(50% window, 200k, gate - headroom)`
  value as the reminder (todo 4648 P1).
  Prefer prompt tokens (input + cache read + cache creation), not generated
  output or cumulative spend, when `context_usage_source` is `main_request` or
  `codex_request`. `codex_request` is observed Codex rollout final-request
  occupancy; `codex_turn` and every other explicit source stay silent. Only
  legacy rows without provenance retain the `used_tokens()` fallback. The
  separate resume-limit gate covers every agentic backend and uses its own
  threshold.
- Persisted dispatch shape is `[trace:...]\n[context-handoff-reminder] ...\n\n<task>`.
  Plain sends prepend the same reminder without a trace line. Pending-batch
  deduplication remains; English correction strips both new leading reminders
  and historical trailing ones. No sender/reuse notice is persisted in the body.
- The web transcript shows that shape as a tip, not as user prose (todo 4673).
  The message presenter splits a leading `[context-handoff-reminder]` block
  (marker line, blank line, then the body) and a `[context-handoff-turn]` line
  off the bubble and renders one collapsed "context handed off" tip whose
  expanded detail is the stored marker line. Detection is display-only and
  purely string-based, so it also covers historical rows, while the stored
  message, `y chat get`, the channel mirror and the assembled model request stay
  byte-identical; a message that does not match that shape renders unchanged.
- Existing-chat dispatches check the prospective target before accepting the
  message. A non-coordinator target needs `from_chat_id`; a `leader`/`manager`
  target is checked only when the sender is a human or manager dispatch
  (`from_role == manager`, or no caller chat), never for a worker callback,
  because only those senders can restart the coordinator (todo 4648 P2).
  The response
  includes nullable `handoff_state` and `handoff_warning`; fresh chats,
  coordinator callbacks and ordinary human sends to non-coordinator chats have
  neither. Both explicit chat-id and
  same-phase reuse share this check. This is a pre-accept snapshot, not a locked
  guarantee about a concurrently changing target.
- For an idle target, `over` / `under` require a known positive target window,
  valid `main_request` or `codex_request` counters and an aware observation time
  no older than its last user message. Codex closeout stores the winning rollout
  line's `timestamp`, so `codex_request` participates here; `pi_request` has no
  persisted window and stays `unknown`. Missing/invalid/future observation or
  absent usage/window is
  `unknown`; an older observation is `stale`. A running target has the same
  states prefixed `running_`; running and closeout cannot be distinguished here,
  and a retained `closeout_receipt` is never a state signal. Only `over` and
  `running_over` warn. Warnings label usage `last settled at <time>`, never live.
- The CLI prints the returned warning to stderr; stdout stays the chat id and
  exit status stays zero on successful acceptance. Reuse is not prevented. The
  parent must not duplicate the accepted assignment; finish at a safe boundary,
  preserve durable state and use `--new` for subsequent work. No threshold,
  forced restart, rejection or tool allowlist change is part of this advice.
- **One gateway notice per user-facing chat at 85% of the gate** (todo 4648 P4):
  the first accepted message at 85% of a `leader`/`manager` chat's resume limit,
  or of any chat receiving a human send, DMs the owner the used share of the
  limit (percentage and tokens) plus the `y chat --new` command from
  `resume_gate.build_handoff`, while a handoff can still be made. The notice
  states the crossing, not an imminent refusal: at 85-99% the gate still
  accepts, and only a settled chat at or above the limit turns read-only.
  A human send surfaces that refusal in its own channel; an agent callback only
  sees the 409. `chat.handoff_notified_at` (JSON only) is claimed under the chat
  row lock, so concurrent sends cannot duplicate it; a notice that no channel
  delivers releases the claim for the next accepted send. The WeChat inbound
  accept runs inside its own transaction, so that path runs the same notice
  after the commit (`wechat.notice_handoff_crossing`). Leaf worker chats
  that only receive callbacks are excluded, since their parent agent resolves
  the handoff. The notice text follows the owner's language preference.
- **One machine handoff turn inside the gate headroom** (todo 4648 P3): a
  normally completed turn that settles inside `gate - headroom` (the same
  headroom as the reminder clamp, `min(20k, 20% of the gate)`, not the earlier
  advisory reminder threshold) enqueues exactly one machine dispatch back into
  that chat. The dispatch is marked `[context-handoff-turn]` and instructs the
  session to start no new work, record durable state, and hand off: a
  `leader` chat releases its claim (when it holds it) and spawns one successor
  on the trace, any other chat ends with its normal terminal callback. It is
  accepted through the ordinary message path, so the reminder and the 85%
  notice ride along once, and it carries the chat's `work_dir` so the backend
  resumes the same session instead of starting a fresh one in the node's
  default directory. `chat.handoff_dispatch_at` (JSON only) is claimed
  under the chat row lock before the append, so a retried closeout or a later
  turn cannot duplicate the dispatch; a dispatch that cannot be appended
  releases the claim. A `leader` dispatch also requires that chat to hold the
  todo claim, so a superseded leader chat never spawns a second successor. The
  trigger has no upper bound: a chat that overshot the gate in one turn is
  still inside the acceptance warm window right after its closeout, so the
  appended dispatch launches; if the gate does refuse it, the accept raises
  `ChatReadOnly` and the marker is released. It never fires for a `manager` or
  untraced chat, for an interrupted or errored turn, or while another chat on
  the same trace is still running: that chat's callback is pending and the
  handoff must follow it.
- The worker passes stored `chat.context_window` as `Y_CONTEXT_WINDOW` to the
  launch. The standalone advisory PreToolUse hook in y-history prefers that
  value, then `CLAUDE_CODE_MAX_CONTEXT_TOKENS`, otherwise stays silent. Fresh
  sessions use the CLI assumption until a measured window is saved at closeout.
  It reads at most the transcript's last 256 KiB, skips sidechain entries, uses
  the latest valid main assistant prompt counters, and emits `additionalContext`
  at most once per session per ten minutes. Missing/malformed input or usage,
  unreadable files and no window exit zero silently. It never blocks a tool,
  dispatches a message, contacts a database or restarts a session.
- Hook source and its additive `PreToolUse` matcher `*` settings patch are
  prepared inert. Registration is a separate post-review step preserving existing
  Bash hooks. Rollback removes only this added hook entry, not other hooks.
- **Header node/bot pickers are removed, not hidden** (todo 4656, scope
  revised after review): the user decided the two selectors are unnecessary, so
  the host desktop header meta line carries only the trace id and the workdir.
  There is no execution-node picker and no bot switch on it, and no node/bot
  selection state behind them: the host always uses the default node (the one
  `defaultWorkDir` comes from) and sends with no explicit bot, so the backend
  default bot applies. File, git, terminal, search and note
  contexts publish both halves on the default node as well. The workdir stays
  one line, `min-w-0 truncate` with the full path in its tooltip, while the
  trace id is `shrink-0`, so a narrow top bar drops the workdir text instead of
  collapsing the row. Node selection and bot switching remain available through
  the CLI (`y chat --on` / `y chat --bot`), and the chat module header still
  shows the open chat's stored node/bot. Because the live chat module still
  falls back to the removed picker's stored key for `vm_name`, the host clears
  that key once on mount (beside the legacy `selectedTraceId` cleanup), so a
  browser that once chose another node cannot keep sending it invisibly; no
  equivalent cleanup is needed for the bot, which the module reads from the
  published intent only.

## Testing Decisions

- Test external behavior at the seams, not the internals: the dispatch-shaped
  `/api/chat/message` resolution matrix (chat id vs role+trace vs new,
  `--new`, role mismatch, root-role rejection, work-dir mismatch) via
  API-level tests with a stubbed queue — prior art exists as an API test
  suite for the former `/notify` route (todo 3167 repoints it at the unified
  handler).
- Composer file attachments (todo 4642) are asserted without a database: the
  destination helper refuses a non-canonical batch id and composes
  `<attachments root>/chat/<batch>`, both request models accept ten ids and
  reject eleven or a 37-character id, the worker renders exactly one path line
  per file, and `_message_dict(files=...)` carries the resolved paths. Owner
  scoping and the saved-state 400/409 plus the node 422 are deployed-route
  behavior; the lookup stays one owner-scoped statement. Manual A1-A6 cover
  the browser flow. No local database-connected test.
- The completion predicate deserves table-driven tests (message tail shapes ×
  running/interrupted flags) since three consumers depend on it agreeing.
- CLI `--wait` behavior (reply ready, interrupted, timeout: what is printed,
  exit code) tested against a faked snapshot endpoint; the 2s cadence is an
  implementation detail, the terminal outcomes are the contract. Wait also
  asserts `tool_content_limit=4096` on the snapshot poll and that an
  interrupted truncated last tool message is resolved through the content
  route; HTTP 404/409/5xx and transport errors keep the truncated preview,
  print a stderr notice, and still exit 1 with no traceback (todo 3515).
- Tool-content truncation (todo 3515) is API-layer, table-driven against
  fixtures: absent parameter is byte-identical; `abc` / `-1` are 422;
  uniquely addressable long tool strings gain `content_truncated` /
  `content_length` (character units, including Unicode); missing
  `tool_call_id` and duplicate ids stay full; the content route is
  owner-scoped (404 / 409 / 401); SSE frames with the same limit match the
  snapshot fields for the same id. A privacy-safe synthetic payload
  benchmark records before/after size; production after-deploy measurement
  is a later authorized step.
- Worker runner tests stub the SSH/tmux launchers and assert the observable
  contract: prompt assembly from trailing user messages, resume vs fresh
  decision, env propagation, failure path (running cleared + error message
  appended) — prior art exists as pytest suites in the agent package (stream
  converters, steer drain, poll loop).
- Repository-level tests for status derivation, title/search-text
  extraction, identity-field immutability, and the opposite rule for the
  routing fields (a new bot name / tier is written, an unset one never
  clears the stored value).
- Attention/unread transitions (todo 3137) are repository-level, table-driven
  against an in-memory SQLite chat table: `needs_attention -> completion`
  stays `needs_attention` (unread stays false), `unread -> open` becomes
  `none`, `needs_attention -> open` stays `needs_attention`, and
  `needs_attention -> user reply` becomes `none`; plus a no-timestamp-bump
  assertion for every attention-only write. List ordering (todo 3141) is a
  separate repository-level recency test: `needs_attention`, `unread`, and
  neutral rows still sort newest-first regardless of flags (including
  `limit=1`), equal `updated_at_unix` ties break on internal `id` DESC, and
  paginated pages together return each chat_id exactly once. Owner scoping
  across the three setters has its own repository-level fixture: two rows
  sharing one `chat_id` under different `user_id`s, asserting a mutation on
  one owner's row never touches the other's (the review-round-1 blocking
  finding). The `POST /api/chat/attention` producer endpoint gets its own
  owner-scoped API test (default id via CLI `Y_CHAT_ID`, explicit id,
  `--clear`, missing id, unknown chat, cross-owner rejection, and that the
  authenticated `user_id` is the one threaded into the mutation call).
- Steer delivery mechanics are tested under the chat-steer PRD; here only the
  dispatch-side contract (running chat → append without enqueue) is asserted.
- Composer Return and Send (todo 3860) are host Vitest/jsdom tests that
  mount the real module `ChatInput` and host fallback composer against one
  navigator/matchMedia fixture matrix: tablet and phone identity (including
  a mouse-equipped iPad and iPad desktop-site mode) newline, desktop and
  fine/hover touch-laptop Enter send, absent globals stay desktop, media
  queries are re-read, IME and keyCode 229 never send, the module document
  shortcut cannot steal a focused control, one Send button submits new /
  follow-up / steer once, and empty, busy, and same-tick activations cannot
  double-post. No browser-driven verification. Real-device acceptance stays
  manual.
- Visibility-triggered chat images (todo 3612) are host Vitest/jsdom tests
  with a mocked IntersectionObserver, `authFetch`, and `URL.createObjectURL`:
  zero request/source before positive overlap, exact root and zero margin,
  edge-only exclusion, initially intersecting load, per-slot admission, one
  load after repeated enter/exit, equal-array retention, source replacement,
  duplicate coalescing, isolated failure, abort/late-completion cleanup,
  anonymous-local and unsupported-S3 no-fetch, hidden snapshot no-load, chat
  switch isolation, unpinned scroll on completion, preview no-neighbor
  prefetch, and bounded export pending-image wait. No browser-driven
  verification.

## Out of Scope

- **MCP connector configuration, OAuth/credential custody, tool approval and
  launch-boundary availability**: owned by [mcp-connectors](mcp-connectors.md).
  This PRD retains the general chat execution and conversation lifecycle.
- **Mid-turn message delivery mechanics** (claim/unclaim, native input ledger,
  result-boundary teardown, serialized continuation): owned by the chat-steer PRD.
  This PRD owns only the dispatch-side rule that a running chat gets an append
  with no new task.
- **Bot and tier selection policy** (which bot a dispatch resolves to, tier
  routing, skill-to-tier defaults): owned by the bot-routing
  PRD. This PRD treats the resolved bot config as an input.
- **Spend/usage accounting**: owned by the bot-usage PRD. The per-chat
  context-usage badge (session token counts) is in scope here; the historical
  spend time series is not.
- **Telegram surface specifics** (forum role binding, webhook routing,
  markdown conversion, image reference delivery): adjacent subsystem; this
  PRD covers only that a completed turn delivers the reply to the chat's
  bound role.
- **Module migration**: chat browsing and the whole message renderer are the
  `chat` module's `panel` / `detail` / `shell` surfaces; the chat runtime (table,
  worker, Telegram, conversational routes) stays host. See
  `docs/prd/module-system.md` ("Chat: a control-plane module over the runtime
  kernel").
- **Trace waterfall visualization and public trace shares**: the trace
  subsystem consumes chat records but has its own views and share flow.
- **Recovery of a stalled session-tree branch** (persisted parent→child
  dispatch edges, missing/misrouted callback detection, scheduled recovery and
  escalation, callback quarantine): owned by the session-tree-recovery PRD. This
  PRD keeps the notify contract itself — target resolution order, root-role
  callback rejection, in-band trace metadata, identity immutability — and that
  feature adds edge creation plus two accept-time validation rules at the same
  boundary without changing resolution.
- **Context monitor auto-restart** (fresh-chat rollover at context/turn
  thresholds): a policy layered on top of chats, worth its own PRD if it
  changes. Distinct from the context-handoff reminder above: the reminder is
  an earlier, softer nag appended to in-band message content once usage
  exceeds `min(50% of context window, 200k tokens, gate - headroom)`; it does
  not restart or roll over a chat by itself, and there is no automatic
  summary/rollover today. The P3 handoff turn is likewise not a rollover: it
  is one normal agent turn in the same chat, and acting on it (recording
  state, releasing a claim, dispatching a successor) stays the session's
  decision. A settled chat over its resume limit turns
  read-only; a session or its manager continues in a new chat from durable
  state.
- **Handoff reminder wording and per-role handoff mechanics**: the handoff
  reminder text is role-agnostic in code (`build_handoff_reminder`, no branching on
  chat.role / chat.skill) and defers classification (callback vs.
  self-restart) to the session itself, per the AGENTS.md "Context handoff"
  playbook owned by the `hr` skill (todo 2976). This PRD owns only the
  mechanism: when the reminder fires, where it is appended, and idempotency.
- **Chat import** (`y chat import`, `import-claude`) and the legacy pandoc
  HTML export: maintenance utilities, not part of the core contract.

## Closed system roles and transition compatibility

`chat.role` is nullable and closed to `manager` and `leader`. Effective role ignores archived topics, otherwise prefers the SQL role, then
maps legacy topic. Save/accept/start never backfill the SQL role. Inserts mirror
roles into topic for old-host compatibility; manager replacement clears role
and archives manager topics so a released session cannot be resurrected.
The same rule applies to `routine.target_role` and `chat_wakeup.from_role`.
Manager is a singleton per account, delivers automatic replies to Telegram,
and keeps its existing manager bootstrap. Leader defaults to the leader skill.
A role-free chat loads only an explicit skill. Inline chats have no role.

Deprecated API/CLI topic inputs remain until separately authorized removal.
One shared legacy mapping translates manager to manager, leader/dev to leader,
and all other topics to no role. Legacy dispatch topics also default the skill
when no canonical role or explicit skill is supplied. Worker queue ingress,
DynamoDB process recovery, and durable wakeup delivery use this mapping for
pre-deploy records. Workers export `Y_ROLE` and the transition mirror `Y_TOPIC=<role>`.

Prefix keys remain `[trace: from: to: from_chat: to_chat:]`; values of `from:`
and `to:` are roles and absent roles are omitted. Backend host contract v28
adds the role field and list filter. Browser SDK v31 color helpers retain their
names. Legacy non-role topics remain historical metadata. Role topics support old/new
coexistence until separately authorized removal. No drain timer or backfill run
is needed for correctness. Rollback modules first, then web, then host.
