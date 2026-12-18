---
title: Telegram Delivery
type: prd
project: y-agent
feature: telegram-delivery
status: active
---

# Telegram Delivery

## Motivation

Telegram is the mobile surface for y-agent: the owner dispatches and reads session results from the phone without opening the web app. Delivery was split across a direct message to the owner's Telegram id and a per-topic forum group where each named session got its own bound thread and automatic replies, photos, and pre-run mirrors. The forum group added an inbound attack surface, a second binding table unrelated to the session-topic registry, and a delivery policy that silently dropped a failed non-manager reply instead of ever reaching a human or parent session. Roy uses Telegram DM for dispatch and the web app for detail; the per-topic mirror never became the primary way he read a non-manager outcome.

## Decisions

- Only manager turns are eligible for automatic delivery of final replies, pre-run mirrors, and image attachments. A non-manager named session or anonymous chat gets no automatic Telegram push; its outcome lives in web persistence, unread state, and existing parent-callback/todo-inbox mechanics. This narrows transport eligibility, not session addressing: `chat.role` as a named dispatch address, topic/trace lookup, root-role singleton behavior, and manager-callback rejection remain owned by [chat-core](chat-core.md).
- Terminal delivery (error/timeout) for a non-manager or anonymous chat routes to a valid same-owner/same-trace parent session, otherwise to the guarded stalled-claim inbox path; a won stalled claim still escalates to the owner's DM. Trace-level alerts, reminders, routine-failure alerts, and the liveness watchdog are not per-topic replies and are unaffected by the manager-only gate. Their transport is the [notify gateway](notify-gateway.md) (preferred channel then other); manager text also uses the gateway except WeChat-origin replies use only the WeChat outbox. Neither Telegram nor WeChat input gets a pre-run mirror; image attachments remain Telegram-only.
- Inbound Telegram is private-chat-only: updates whose chat type is not private are rejected silently before photo download, command, or chat write. Private `/bind`, `/unbind`, `/start`, and `/clear` (which unconditionally restarts the manager session) are preserved, along with explicit `/<chat_id>` and `/<todo_id>` routing, images, and append-or-steer. The two route prefixes share the gateway inbound parser; a todo prefix resolves to the todo's handle chat or latest trace chat and never creates a chat, and a missing, foreign, closed, or shared-read-only target gets one short reply and opens no turn. A reply or selected quote is attached only after the prefix is removed, via the shared quote formatter (sender header, 500-character cap with truncation, media placeholders) separated by a blank line.
- A private-chat document is downloaded and stored under the attachments asset dir (local write then SSH-push fallback). The path is not an image block but a message file, and both the launch prompt and a mid-turn steer append one line per file naming name, mime, and path. Cap is 20 MB (pre-checked and re-checked on bytes); any file type is accepted. Oversize, blocked, failed, or jump-node-routed transfers get a clear reply instead of a silent drop. Web rendering of message files belongs to chat-core.
- A private-chat voice note rides the shared gateway voice service: resolve route first, stream download under a 4 MB cap, decode OGG/Opus to 16 kHz mono PCM16, upload to the published voice module as the bound user, and deliver the transcript composed with any caption and quote into that user's Voice archive. Declared duration caps at 2 minutes and decoded PCM at 3,999,956 bytes; unsupported codec, oversize, over-duration, unknown node, disabled module, download failure, or empty transcript gets one explicit reply and opens no turn. Audio/music uploads are rejected with the unsupported-format notice. A jump node and an agy chat accept voice because only text reaches the chat.
- The forum-topic binding table, its code registration, forum-topic discovery, thread lookup, and General-topic fallback are removed. The explicit send command/endpoint addresses only the owner's DM; `--topic` is retired. Explicit image send posts upload bytes or SSH-fetches image paths straight to Telegram without persisting a copy, and an undeliverable photo is a hard failure rather than best-effort drop.

## Out of Scope

- `chat.role` addressing, DTO round-trip, topic/trace resolution, root-role singleton, trace prefixes, and manager-callback rejection (owned by [chat-core](chat-core.md)).
- Rerouting non-manager replies to the manager DM, attribution headers, or a web-link formatter for DM-mixed content (Roy rejected this expansion).
- Session-tree-recovery's dispatch edges and sweeper (owned by [session-tree-recovery](session-tree-recovery.md)).
- Dropping the physical forum-topic table, existing group history, thread bindings, or bot group membership; that is a maintainer-only follow-up, so the table stays until backed up and dropped by hand.
- Migrating external routine-skill callers off topic flags (those live outside this repository).
- Web chat file-upload UI (owned by chat-core).
- Inbound video, video notes, and stickers (ignored); audio/music gets an explicit notice; outbound documents stay unsupported.
- Making a photo routed to a jump node readable; this delivery only rejects documents there.
