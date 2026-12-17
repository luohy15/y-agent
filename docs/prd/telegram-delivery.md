---
title: Telegram Delivery
type: prd
project: y-agent
feature: telegram-delivery
status: active
---

# Telegram Delivery

## Problem Statement

Telegram is the mobile surface for y-agent: the owner dispatches and reads
session results from their phone without opening the web app. Before this
feature, Telegram delivery was split across two mechanisms — a DM to the
owner's `user.telegram_id`, and a per-topic forum group where each named
session (`chat.role`) got its own bound thread and its own automatic replies,
photos, and pre-run mirrors. The forum group added an inbound attack surface
(group messages reachable the same code paths as private ones), a second
binding table (`tg_topic`) with no relationship to the session-topic registry,
and a delivery policy that silently dropped a failed non-manager reply instead
of ever reaching a human or a parent session. Roy uses Telegram DM for
dispatch and the web app for detail; the forum group's per-topic mirror never
became the primary way Roy read a non-manager session's outcome.

## Solution

Only manager turns (`chat.role == "manager"`) are eligible for automatic
delivery of final replies, pre-run mirrors, and image attachments. A non-manager named session or an
anonymous chat gets no automatic Telegram push — its outcome lives in web
persistence, unread state, and existing parent-callback / todo-inbox
mechanics, not a Telegram message. This is a narrowing of transport
*eligibility*, not a change to session addressing: `chat.role` as a named
dispatch address (`y chat --topic dev`), DTO round-trip, topic/trace lookup,
root-role singleton behavior, and manager-callback rejection are a completely
separate concern (owned by [chat-core](chat-core.md)) and are untouched here.

Terminal delivery (error/timeout) for a non-manager or anonymous chat routes
to a valid same-owner/same-trace parent session when one exists
(`death_delivery.deliver_death`), otherwise to the existing guarded
stalled-claim inbox path; a won stalled claim still escalates to the owner's
DM. These trace-level alerts, plus the reminder delivery and routine-failure
alerts in `admin/handler.py` and the liveness watchdog
(`worker/steps/check_trace_liveness.py`), are **not** per-topic session
replies and are unaffected by the manager-only gate. Their transport is the
[gateway](notify-gateway.md): the preferred channel, then the other. Manager
text also uses the gateway, except that WeChat-origin replies use only the
WeChat outbox. Neither Telegram nor WeChat input gets a pre-run mirror.
Image attachments remain Telegram-only.

Inbound Telegram is now private-chat-only: the webhook rejects (silently, no
reply into the retired group) any update whose `chat.type != "private"` before
any photo download, command, or chat write. Private `/bind`, `/unbind`,
`/start`, `/clear` (which now unconditionally restarts the manager session —
there is no non-manager forum branch left), explicit `/<chat_id>` and
`/<todo_id>` routing, images, and append-or-steer delivery are all preserved.
The `/<chat_id>` and `/<todo_id>` matches are the shared gateway inbound
parser (`storage.service.reply_route`); `/<todo_id>` resolves through
`storage.service.inbound_route` to the todo's handle chat, otherwise its
latest trace chat, and never creates a chat. A missing, foreign, closed, or
shared-read-only todo gets one short reply and opens no turn. A reply or
quote is still attached only after the prefix is taken off.
A private reply or selected quote is prepended to the user's own text as a
shared Markdown blockquote (`storage.service.inbound_quote`, selected
`quote.text`, else the direct reply target's `text`, else its `caption`)
before it is stored and handed to the model. The quote carries a sender header
(`[Quoted assistant]` for the bot, `[Quoted you]` for the user), is capped at
500 characters with `… [truncated]`, and a non-text target shows a placeholder
(`[image]`, `[file: <name>]`, `[voice]`, `[video]`, `[attachment]`) so a reply
is never silently dropped. A blank line separates the quote from the typed
text. WeChat uses the same formatter.

A private-chat document (one file per update; albums arrive as separate
updates) is downloaded and stored under
`/Users/roy/luohy15/assets/attachments` (`Y_AGENT_ATTACHMENTS_DIR`): local write,
then the same SSH-push fallback as images. The stored path is not an image
block. `Message.files` carries it, and both the launch prompt and a mid-turn
steer append one line per file: `[attached file] <name> (<mime>) at <path>`.
The cap is 20 MB (pre-checked from `file_size`, re-checked on the downloaded
bytes). Any file type is accepted: the shared inbound document helpers no
longer filter executable or installer suffixes, so WeChat inbound files behave
the same way. Oversize, blocked, and failed transfers get a clear Telegram
reply instead of a silent drop. A file whose route (`/<chat_id>` or
`/<todo_id>`) lands on a jump node is rejected the same way, because that node
cannot read the EC2 asset path. Web rendering of `Message.files` is owned by
[chat-core](chat-core.md).

A private-chat voice note rides the shared gateway voice service
(`api.util.gateway_voice`), the same path WeChat uses. The webhook resolves the
route first, then streams the `getFile` download under a 4 MB cap, decodes the
OGG/Opus to 16 kHz mono PCM16, and uploads it to the published `voice` module
as the bound user before delivering `polished_text or raw_text` as the message
body, composed with any caption and quote. Takes land in that user's Voice
archive. The declared duration is capped at 2 minutes and the decoded PCM at
3,999,956 bytes; an unsupported codec, oversize or over-duration note, unknown
node, disabled module, download failure or empty transcript gets one explicit
Telegram reply and opens no turn. `message["audio"]` (a music/audio upload) is
rejected with the same unsupported-format notice instead of being silently
dropped. A jump node and an `agy` chat accept voice because only text reaches
the chat.

The `tg_topic` binding table, its repository/service/entity/DTO/API
registration, forum-topic auto-discovery, thread lookup, and General-topic
fallback are removed from the codebase. `y telegram send --topic` (and the
`SendMessageRequest.topic` request field) is retired: the CLI and the
`/api/telegram/send` endpoint only ever address the owner's DM now.

Explicit `y telegram send --image` (`POST /api/telegram/send`) posts upload
bytes straight to Telegram and SSH-fetches `images` paths via
`send_telegram_photo_reference`. It does not persist a copy under
`assets/images/`, and an undeliverable photo is a hard 502 rather than a
best-effort drop.

## User Stories

1. As a user, I want a completed manager-session turn to be pushed to my
   configured channel (or WeChat for a WeChat DM), without watching the screen.
2. As a user, I want a non-manager named session's completion to stay web-only
   (no Telegram push), so that my DM isn't a mixed stream of every dispatched
   sub-session.
3. As a user, I want a failed or timed-out non-manager session to notify a
   valid parent session, or fall back to the existing stalled-todo inbox and
   DM escalation, so that a silent failure never simply disappears.
4. As a user, I want explicit routine alerts (daily-scan, weekly-review,
   org-review, openrouter-credit-check, news-ingest-monitor) to keep arriving
   through the [gateway](notify-gateway.md) regardless of the
   manager-only session gate, since they are explicit alerts, not session
   replies. Telegram delivers them when it is the preferred or fallback channel.
5. As a user, I want a message sent into the (retired) Telegram group to be
   silently ignored, so that no stray input reaches bind/unbind/chat-write
   code paths.
6. As an operator, I want `chat.role` as a named dispatch address to be
   completely unaffected by this change, so that `y chat --topic dev` and
   trace/topic lookup keep working exactly as before.
7. As a user, I want a Telegram reply or a selected quote to arrive as a `> `
   blockquote ahead of my own message, so that the assistant sees which earlier
   message I am referring to and whether it was mine or the bot's. A reply
   target with no text or caption becomes a media placeholder instead of a
   silent drop.
8. As a user, I want a non-image file I send in a private chat to be saved and
   named in the agent's prompt (filename, type, stored path), and I want an
   oversize, blocked, failed, or jump-node file to get a clear reply instead of
   silence.

## Out of Scope

- `chat.role` as a named session-dispatch address, DTO round-trip,
  topic/trace resolution, root-role singleton, trace prefixes, and manager
  callback rejection — owned by [chat-core](chat-core.md).
- Rerouting non-manager sessions' replies to the manager DM, attribution
  headers, or a web-link formatter for DM-mixed content. Roy explicitly
  rejected this expansion (see `pages/plan-3460-telegram-group-removal.md`).
- Session-tree-recovery's persisted dispatch edges and sweeper — a separate,
  not-yet-implemented proposal; this feature does not assume it exists.
- Retiring the physical `tg_topic` table, existing group history, thread
  bindings, or bot group membership. That is a maintainer-only follow-up
  (todo 3468 sub-task 7): the table stays in place, unmapped by the ORM, until
  the maintainer backs it up and drops it by hand.
- Updating `docs/prd/chat-core.md`, `docs/prd/README.md`,
  `docs/prd/bot-usage.md`, and `docs/prd/english-vocabulary.md` wording. Those
  files carry unrelated uncommitted work owned by other traces at the time of
  this delivery and were left untouched; a follow-up should reconcile
  chat-core's "bound Telegram topic" wording (chat-core.md around user story
  50 and its Telegram-adjacent-subsystem note) to say manager-only DM once
  that file is clear to edit.
- Migrating the external routine-skill callers
  (`/Users/roy/luohy15/.agents-user/skills/{daily-scan,weekly-review,org-review,
  openrouter-credit-check,news-ingest-monitor}/`) off `--topic` /
  `notify_topic` — those live outside this repository and are delivered as
  todo 3468 sub-task 6 by a separate session.
- Web chat file-upload UI. File-chip rendering of `Message.files` belongs to
  [chat-core](chat-core.md).
- Inbound video, video notes, and stickers (still ignored); inbound music or
  audio uploads get an explicit unsupported-format notice. Outbound document
  sending (`y telegram send` stays images and text).
- Making a photo that was routed to a jump node readable. That gap already
  existed; this delivery only rejects documents on that node.
