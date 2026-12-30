---
title: Session Tree Recovery
type: prd
project: y-agent
feature: session-tree-recovery
status: active
---

# Session Tree Recovery

## Motivation

Work in y-agent runs as a tree of agent sessions: a parent dispatches a subtask and then stops at a natural boundary, because the coordination model forbids polling a child. The tree only keeps moving when the child eventually sends a callback into the parent's chat, an in-band message sent by a model over a best-effort HTTP call with no durable record that the handoff happened. A single lost callback silently freezes a branch: the child finished without calling back, called back but the call failed, called back to the wrong place (stale trace/parent or refused root topic), or its run failed outright. Because nothing persisted the parent-child edge, none of these are distinguishable from "still working"; the only detector is Roy noticing hours later, and manual re-dispatch risks duplicating side effects.

## Decisions

### Durable handoff record and classification

- Every dispatch carrying a parent (`from_chat`) creates a durable **dispatch edge** naming its public id, trace, parent chat, child chat, the message that produced it, and handoff state, whether it created a new child chat, resumed an existing chat, or appended to a running child. Dispatches with no parent (web human send, routine firing, root-role conversation) create no edge.
- An edge expects a callback by default; an explicit fire-and-forget dispatch declares that and is created closed by design. A callback closes its edge structurally from request routing fields (from the child chat to the recorded parent chat under the same trace), never by parsing prose; root chats deliberately hold no trace id.
- A pure side-effect-free classifier evaluates each open edge into exactly one state from evidence already held: `running` (child live), `awaiting_user` (child completed flagged needs-attention), `awaiting_children` (child idle with its own open outbound edges), `completed_without_callback` (idle, unflagged, no open outbound edges, no error, grace window elapsed), `failed` (launch failure, backend error, hard timeout, vanished session), and `stalled` (chat flagged running with no live process/lease behind it). The first three are suppressors, leaving live or parked work alone; recovery for a stalled edge first marks the chat idle. A dropped duplicate launch input is an execution error, not live work; the single automatic resume-on-5xx retry is untouched and recovery adds no second retry layer.
- Grace window between child going idle and declaration: a proposed sweep every 5 minutes and declaration after 10 minutes idle (see open decisions).

### Recovery and escalation

- A scheduled server-side sweeper (an admin action on its own schedule, never a session watching another session) evaluates open edges. For a provably done-but-unclosed edge it synthesizes at most one callback into the exact recorded parent chat id (never by topic resolution), through the same notify path, carrying the standard trace metadata prefix and stating it was recovery-generated, naming the child chat and observed outcome, and instructing the parent to verify state before acting.
- Recovery never re-runs or re-dispatches a child's task, never changes a todo's status, and never writes progress on the child's behalf; recovery moves information only, and only Roy or a parent session decides whether work runs again. Attempts/timestamps are persisted so the ladder survives restarts.
- The escalation ladder stops at two rungs: one synthesized callback, then one explicit gateway notification to Roy naming the edge, trace, and both chats, then no further automatic action. An edge whose parent chat is deleted or undeliverable escalates directly to Roy instead of failing silently. Delivery is idempotent structurally through the attempt counter and state. Repeated or concurrent sweeps are harmless. Every classification/action is logged with the edge id.

### Accept-time validation, quarantine, and delivery reliability

- Two narrow accept-time rejection rules, checked only when both sides carry the relevant persisted value: trace conflict (request trace differs from the sender chat's persisted trace) and wrong parent (target chat is neither the sender's recorded parent nor a chat sharing its trace). A rejected callback is never delivered and never silently dropped: it is preserved as a quarantine record with full message, sender, intended target, declared trace, and reason. The existing root-role callback rejection keeps its error and additionally quarantines. An operator can list quarantined callbacks and deliver one to an explicitly named chat or discard it; nothing in quarantine is ever auto-delivered. All reads/writes are owner-scoped.
- CLI callback delivery retries up to 3 attempts with exponential backoff on network errors and 5xx only; 4xx fails immediately. Each attempt carries a client idempotency key recorded on the appended message, so retry cannot double-append. There is no client-side spool: an ultimately undeliverable callback exits nonzero with an actionable message and degrades into the same missing-callback path the sweeper handles.
- The operator surface is the built-in `y trace` CLI group (edges list with filters and parent/child/topic/state/age/attempts, force recover, dismiss resolved-by-hand, quarantine list/deliver/discard), so recovery keeps working when no module is loadable.

### Open decisions for Roy

- Confirm the proposed sweep cadence (5 min) and grace window (10 min) against real trace timings before freezing constants.
- Whether an escalated edge should also flip the parent chat's needs-attention flag in addition to the gateway notification.
- Whether the trace waterfall should render edge state (the CLI is the committed operator surface; a visual badge needs a UI decision).

## Out of Scope

- Re-running a child's task; extending the existing single resume-on-5xx retry.
- Mid-turn message delivery mechanics (owned by [chat-steer](chat-steer.md)).
- Dispatch target resolution, root-role rejection semantics, chat identity immutability, and the notify request contract (owned by [chat-core](chat-core.md)); this feature adds edge creation and two validation rules at that boundary only.
- Bot and tier selection for recovered/re-dispatched tasks (owned by [bot-routing](bot-routing.md)).
- Context-handoff policy; a handing-off session's callback is an ordinary callback here.
- Trace waterfall visualization and public trace shares; cross-user or multi-tenant recovery.
- Automatic todo status transitions or todo progress writes.
