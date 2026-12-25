---
title: Mid-turn message delivery
type: prd
project: y-agent
feature: chat-steer
status: active
---

# Steer: Mid-Turn Message Delivery to a Running Session

## Motivation

An agent turn can run for minutes. While it runs, the user often has something to add: a correction, a scope change, extra context, or a screenshot. Without steer, a message sent mid-turn either spawns a duplicate parallel task (two workers fighting over one chat) or sits unread until the turn ends. The user should be able to keep typing into a busy chat and trust that the running agent sees the message promptly and exactly once.

## Decisions

- Append-or-steer: sending to a busy chat requires no special UI or command. The message is appended like any other and no new worker task is enqueued; the running worker picks it up. Only an idle chat gets a new worker task. All ingestion surfaces share this rule, and a busy non-root chat steers too.
- One always-visible two-row composer (input row plus a unified tool row, which stays a single line on coarse-pointer devices; see [chat-core](chat-core.md)) serves running and completed chats (todos 5011, 5072): running keeps the steer placeholder and submits as steer, completed switches the placeholder and submits as follow-up, and image and share controls appear only in the completed state. There is no dedicated "steer" button, collapsible input or separate running status strip; sending a steer never hides the composer.
- Delivery is exactly once in normal operation, completed by the session or assigned to one serialized continuation. A successful stdin write is not evidence of consumption. This is not a distributed exactly-once side-effect guarantee across arbitrary worker/VM crashes.
- Backends: Claude Code print mode accepts live stdin input; Pi RPC mode receives a steer command on its pipe and batches delivery like Claude Code; Codex steers on the app-server harness (`turn/steer`), while its exec fallback has no live channel and ends the turn so closeout resumes the same thread; `agy -p` is sequential, so steer kills the detached session and closeout relaunches the same conversation with the pending message. Explicit stop/interrupt always wins over pending steers. Images ride along in live stdin and continuations.
- Every stdin write carries a UUID mapped to ordered input ids; native lifecycle events record admission, completion, refusal, and cancellation. Discovery is not consumption: the checker claims stable message ids so one ordered writer submits each input once. Missing events never fall back to write-confirmation. Result completion and input completion are distinct; teardown requires no outstanding submitted input.
- Closeout selects all unhandled user ids from the run's explicit first input, including unanswered messages after assistant output, and answers them in order in fresh continuations, preserving text, images, and effort. Input written before an ordinary handoff is not re-delivered. Acceptance and closeout share a row lock; a durable closeout phase fences further tailing before idle is exposed.
- A steer arriving in the instant a turn ends is either delivered before teardown or answered by a fresh continuation; a steer after settle is refused and answered by the continuation. Multiple quick steers stay ordered. Trailing unanswered messages are folded into the next new turn's prompt.
- Protocol limits are explicit: cancelled folded inputs may already have caused work, and a completed exit is not proof of semantic fulfillment. No transport ledger proves exactly-once model side effects under all failures; no queue outbox or historical repair is added.
- Steer stays host-owned; the surface that sends it is the `chat` module shell (see [module-system](module-system.md)).

## Out of Scope

- Editing or retracting a steer message after it is sent.
- A dedicated steer UI affordance (compose modes, "send as steer" toggles); steer is intentionally invisible.
- Steering a chat's running turn from a different chat's context.
- Root-topic-style steer routing for non-root Telegram topics.
- Guarantees about where within the turn the agent acts on a steer; delivery is prompt, but the model decides when to attend.
- Moving the steer frame protocol or spool lifecycle into a module.
