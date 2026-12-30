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

- No automatic Telegram delivery: a manager or any other session turn sends no final reply, pre-run mirror, or image attachment automatically. All user-visible Telegram output goes only through an explicit gateway send (or the explicit Telegram send route); a non-manager outcome lives in web persistence and existing parent-callback/todo-inbox mechanics. Session addressing is unchanged: `chat.role` as a named dispatch address, topic/trace lookup, root-role singleton behavior, and manager-callback rejection remain owned by [chat-core](chat-core.md).
- Terminal delivery (error/timeout) for a non-manager chat routes to a valid same-owner/same-trace parent session (agent-to-agent dispatch, not through the gateway), otherwise to the guarded stalled-claim inbox path; no automatic DM or user-visible notice is sent, and any user-visible error notice requires an explicit gateway send. Trace-level alerts, reminders, routine-failure alerts, and the liveness watchdog are not per-topic replies; their transport is the [notify gateway](notify-gateway.md) and each is an explicit system call. Neither Telegram nor WeChat input gets a pre-run mirror; image attachments are sent only by an explicit gateway send.
- Inbound Telegram is private-chat-only: updates whose chat type is not private are rejected silently before photo download, command, or chat write. Private `/bind`, `/unbind`, `/start`, and `/clear` (which unconditionally restarts the manager session) are preserved, along with explicit `/<chat_id>`, `/<todo_id>` and `/<tag>` slash routing and the parallel typed `chat:<chat_id> `, `todo:<todo_id> ` and `tag:<tag> ` routing, images, and append-or-steer. The route prefixes share the gateway inbound parser; a todo prefix resolves to the todo's handle chat or latest trace chat and never creates a chat, and a missing, foreign, closed, or shared-read-only target gets one short reply and opens no turn. Outbound `gateway.send` replies with `reply_chat` carry the non-slash `chat:<chat_id> ` prefix, which copies back as an inbound route. A reply or selected quote is attached only after the prefix is removed, via the shared quote formatter (sender header, 500-character cap with truncation, media placeholders) separated by a blank line.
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
