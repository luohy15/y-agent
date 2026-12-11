---
title: Notification gateway
type: prd
project: y-agent
feature: notify-gateway
status: active
---

# Notification gateway

## Problem Statement

Proactive notifications are hardcoded to Telegram. Routine skills, todo awaiting
and SLA digests, reminders, routine-failure alerts, death notices, and the
homepage access notice each call the Telegram Bot API directly. WeChat can
already queue text, but nothing selects it, and turning Telegram off would
mean editing every caller. Roy wants one switch: try WeChat for the trial, keep
Telegram as the fallback, and revert by changing config.

## Solution

A host-owned gateway chooses the channel at send time. `storage.service.gateway`
reads the owner preferences `notify_channel` (`wechat` or `telegram`; when
unset, prefers an available bound WeChat account over Telegram, defaulting to
`wechat`) and `notify_fallback` (`off` or `on`; default `off`).
`POST /api/gateway/send`, `GET /api/gateway/status`, `PUT /api/gateway/config`,
`GET /api/gateway/stats`, and `GET /api/gateway/deliveries` are the
authenticated HTTP surface. `y gateway send|config|status|stats|log` is the CLI.
There is no `y notify` command for this surface.
Admin, worker, and storage callers use the service directly because they are
not request-scoped module clients, and every host caller tags its send with an
explicit `message_type`.

Availability:

- Telegram: bot token and `user.telegram_id`.
- WeChat: a `wechat_account` owned by that user, status `active`, and an active
  `wechat_peer` for that user. When `notify_fallback` is `on`, the bridge
  heartbeat must also be younger than 300 seconds so a stalled bridge can fall
  back immediately. When `notify_fallback` is `off` (the default), a brief
  bridge heartbeat gap still queues as `pending` in `wechat_outbox` until the
  bridge recovers. `notify_user` does not require the maintainer gate used by
  manual `y wechat send`. It returns `queued`, `deferred`, or `unavailable`.
  When `notify_fallback` is `off` and the WeChat `context_token` window is
  closed (spent quota, aged-out token, or no token yet), `notify_user` still
  queues the message into `wechat_outbox` as `blocked_on_context` (gateway rows
  keep a 7-day redelivery TTL, bounded by the 100-row per-peer cap) and returns
  `deferred` with `queued=True`; the gateway records `status="deferred"` and does not fall
  back to Telegram. Only when `notify_fallback` is explicitly `on` does a
  closed WeChat window skip writing a WeChat row and return
  `deferred:wechat_window(quota|token_expired|no_context)` so the gateway moves
  on to the other bound channel without duplicate fan-out. The WeChat PRD's
  outbound accounting owns those limits.

Cross-channel fallback is opt-in (`notify_fallback=on`) and never silent. With
the default `notify_fallback=off`, `resolve_order` never crosses over to
Telegram when WeChat is preferred (explicitly or via the unset WeChat-first
default), and automatic manager image pushes to Telegram are suppressed as well
(`gateway.allows_auto_telegram`). When `notify_fallback=on`, fallback is
limited to a channel that was unavailable, actually failed, or returned an
unqueued deferred WeChat window. Whenever the channel that delivers is not the
preferred one, the result carries `fallback_from` naming the preferred channel
and a warning is logged with the reason (`unavailable` when the preference was
skipped as unavailable, `failed` when it was attempted and returned failure,
`deferred` when WeChat could not deliver a proactive text). Only when no
channel delivers or queues does the send fail (HTTP 503), carrying `no_channel`,
the transport error, or the unqueued `deferred:wechat_window(...)` reason.
Every successful send logs one info line naming the delivered channel and the
preference. There is no duplicate fan-out. WeChat notifications are text-only.
`y telegram send` and `POST /api/telegram/send` stay the explicit Telegram
escape hatch for manual text, images, and diagnostics.

Every gateway send attempt is persisted fail-safe to `gateway_delivery`
(`delivery_id`, `user_id`, `recipient`, `channel`, `preferred_channel`,
`message_type`, `content_sha256`, 120-character `content_preview` registered in
`storage/crypto/fields.py` `SPECS` for tenant encryption, `content_length`,
`chunk_count`, `status` in `queued|deferred|sent|failed|expired`,
`provider_code`, `failure_reason`, `retry_count`, `sent_at_unix`,
`delivered_at_unix`, `enc_version`). Never store credentials or bot tokens in
any column. Telegram deliveries record structured HTTP/API error codes and
retry counts synchronously. WeChat deliveries link their chunked
`wechat_outbox` rows via `wechat_outbox.delivery_id`; `claim`, `ack`, inbound
revival, and eviction aggregate all chunks of a `delivery_id` back onto
`gateway_delivery` (marking `sent` with `delivered_at_unix` only when every
chunk is `sent`, and reflecting `deferred`/`failed`/`expired` with provider
code and reason otherwise). `GET /api/gateway/stats` and `y gateway stats`
aggregate per-day, per-channel, per-`message_type`, and per-`failure_reason`
counts in the deployment or requested timezone, reporting
`wechat_coverage_rate = wechat_sent / total` alongside `wechat_queued`,
`wechat_deferred`, and `telegram_leak_count`. `GET /api/gateway/deliveries` and
`y gateway log` list owner-scoped delivery records.

`send` accepts an optional `reply_chat`. The chat must already exist for that
owner; a missing or foreign id returns `chat_not_found` and sends nothing
(HTTP 404). A hit prefixes the delivered text once with `/<chat_id> `, on
whichever channel actually sends, including a fallback. The same prefix on a
later inbound message routes that reply back to the chat. Telegram and WeChat
share one inbound parser for `/<chat_id>` and `/<todo_id>`
(`storage.service.reply_route` plus `storage.service.inbound_route`); a todo
prefix resolves to that todo's existing trace chat, never creates a chat, and
leaves the resulting turn's delivery unchanged. The two channels also share one
inbound quote formatter (`storage.service.inbound_quote`): a reply or selected
quote becomes a sender-headed blockquote (`[Quoted assistant]` /
`[Quoted you]`) capped at 500 characters, with media and unavailable-content
placeholders, before the turn is created. An inbound voice note on either
channel rides one shared gateway voice service (`api.util.gateway_voice`): the
API downloads the channel's audio, decodes it to 16 kHz mono PCM16, and
transcribes it through the published `voice` module as the sending peer's own
user, so the transcript becomes the message body and the take lands in that
user's Voice archive. Any rejection is one explicit notice on the originating
channel, never a silent drop. `y gateway send --reply-chat <id>` passes it.

For manager turns, the worker mirrors user text from web or CLI through the
gateway before execution. Neither channel echoes its own input. WeChat-origin
turns reply only through the WeChat outbox (`enqueue_reply`), regardless of
the preference. All other manager replies use the gateway, including replies
to Telegram input. Automatic manager image pushes to Telegram run only when
`gateway.allows_auto_telegram` is true (i.e. `notify_channel=telegram`,
`notify_fallback=on`, or unset preference with no bound WeChat account) and
Telegram is bound.

Apply `migration/4711_gateway_delivery.sql` (additive: `gateway_delivery` table
and indexes, plus `wechat_outbox.delivery_id` and its partial index) before
deploying. Preference commands are `y gateway config --channel wechat|telegram|default`
and `y gateway config --fallback off|on|default`.

## User Stories

1. As Roy, I want every proactive notification to go through one gateway, so a
   channel change does not require another code edit.
2. As Roy, I want the trial preference to be WeChat, so reminders and routine
   alerts arrive in WeChat while the bridge is healthy.
3. As Roy, I want Telegram to send the same text when WeChat is unavailable,
   its proactive window is closed, or the WeChat attempt fails, so a stale
   bridge or an aged-out token does not drop the notice.
4. As Roy, I want to revert to Telegram, or back to the default, with one
   config command.
5. As Roy, I want `y gateway status` to show the preference and which channels
   can deliver, without sending a message.
6. As Roy, I want a WeChat notification to be readable plain text, and one that
   cannot go out now to arrive over the other channel instead of after my next
   message.
7. As Roy, I want manager text on my configured channel without receiving a
   second copy of a reply to my WeChat DM.
8. As Roy, I want a gateway prompt that asks for a reply to name its chat, so
   answering `/<chat_id> ...` on WeChat or Telegram comes back to that chat
   and not the manager thread.

## Out of Scope

- Outbound WeChat images, attachments, and files; inbound WeChat images, files
  and voice use the shared inbound gateway path.
- Changing inbound routing or moving image delivery off Telegram.
- Deleting `y telegram send` or `POST /api/telegram/send`.
- A deployment-wide or bot-level channel default.
- Bridge recovery beyond the existing bounded outbox retry.
- Editing routine skills that still call `y telegram send`. Those callers live
  in the config checkout and move only after this host surface is deployed.

## Acceptance criteria

- Unset `notify_channel` prefers an available bound WeChat account over
  Telegram (so single-channel users suffer no regression). `notify_fallback`
  defaults to `off`: `resolve_order` never spills to Telegram unless
  `notify_fallback=on` is explicitly set.
- When `notify_fallback=off` and WeChat is active, a brief bridge heartbeat gap
  queues as `pending` and a closed WeChat window queues as `blocked_on_context`
  (7-day gateway redelivery TTL, 100-row cap) instead of spilling to Telegram;
  automatic manager image pushes to Telegram are also suppressed.
- When `notify_fallback=on`, a WeChat failure, unavailable bridge, or closed
  WeChat window (no WeChat row written) tries Telegram in the same send,
  reporting `channel=telegram` and `fallback_from=wechat` with a warning log;
  no send reaches both channels.
- Every gateway send attempt is persisted fail-safe to `gateway_delivery` with
  `message_type`, `content_sha256`, 120-char tenant-encrypted `content_preview`,
  structured Telegram error codes/retries, and async WeChat chunk aggregation
  via `wechat_outbox.delivery_id`. No credentials or tokens are ever stored.
- Host callers for todo awaiting, SLA digest, todo share, context handoff,
  access notices, reminders, routine failures, manager mirror/reply, and
  manager death notices use the gateway with explicit `message_type` tags.
- `GET /api/gateway/stats` / `y gateway stats` accurately report per-day and
  per-channel `wechat_coverage_rate` and `telegram_leak_count`, and
  `GET /api/gateway/deliveries` / `y gateway log` list owner-scoped delivery
  history.
- `y gateway send --reply-chat <id> [--type <type>]` and `POST /api/gateway/send`
  with `reply_chat` deliver text starting with `/<id> `; unknown ids return 404
  without attempting delivery.
