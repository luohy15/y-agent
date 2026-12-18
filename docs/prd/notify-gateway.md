---
title: Notification gateway
type: prd
project: y-agent
feature: notify-gateway
status: active
---

# Notification Gateway

## Motivation

Proactive notifications were hardcoded to Telegram: routine skills, todo awaiting and SLA digests, reminders, routine-failure alerts, death notices, and homepage access notices each called the Telegram API directly. WeChat could already queue text, but nothing selected it, and turning Telegram off would mean editing every caller. Roy wants one switch: try WeChat for the trial, keep Telegram as the fallback, and revert by changing config.

## Decisions

- A host-owned gateway chooses the channel at send time from owner preferences: `notify_channel` (`wechat` or `telegram`; unset prefers an available bound WeChat account over Telegram, defaulting to WeChat) and `notify_fallback` (`off`/`on`; default `off`). The authenticated CLI/HTTP surface covers send, status, config, stats, and delivery log; admin, worker, and storage callers use the service directly with an explicit `message_type` on every send. There is no separate notify command.
- Telegram availability needs a bot token and bound user. WeChat availability needs an active account and active peer for that user. With `notify_fallback=on`, the bridge heartbeat must also be fresh (younger than 300 seconds) so a stalled bridge can fall back immediately; with `off` (default), a brief heartbeat gap still queues as pending. When fallback is off and the WeChat context window is closed (spent quota, aged-out token, or no token), the message still queues as blocked-on-context (7-day redelivery TTL, 100-row per-peer cap) and the send records `deferred` without falling back to Telegram. Only explicit fallback `on` skips the WeChat row and reports the unqueued window reason so the gateway tries the other bound channel without duplicate fan-out.
- Cross-channel fallback is opt-in and never silent. With fallback off, the order never crosses over to Telegram when WeChat is preferred (explicitly or by the unset WeChat-first default), and automatic manager image pushes to Telegram are suppressed. With fallback on, fallback is limited to a channel that was unavailable, failed, or returned an unqueued deferred window; whenever the delivered channel is not the preferred one, the result carries `fallback_from` and a warning is logged with the reason. Only when no channel delivers or queues does the send fail (HTTP 503). No send reaches both channels. Every successful send logs the delivered channel and preference. WeChat notifications are text-only. The explicit Telegram send path remains the manual escape hatch for text, images, and diagnostics.
- Every gateway send attempt is persisted fail-safe to a delivery ledger with owner, recipient, channel, preferred channel, message type, content hash, a 120-character tenant-encrypted preview, length, chunk count, status, provider code, failure reason, retry count, and timestamps. No credentials or bot tokens are ever stored. Telegram records structured error codes and retries synchronously; WeChat chunk rows link by delivery id and aggregate onto the ledger only when every chunk is sent. Stats aggregate per day, channel, message type, and failure reason in the requested/deployment timezone, including WeChat coverage and Telegram leak counts; the log is owner-scoped.
- Optional `reply_chat` must exist for the same owner (missing/foreign is 404 with nothing sent) and prefixes the delivered text once with `/<chat_id> ` on whichever channel sends, including fallback. The same prefix on a later inbound message routes that reply back to the chat. Telegram and WeChat share one inbound parser for `/<chat_id>` and `/<todo_id>`; a todo prefix resolves to that todo's existing trace chat, never creates one, and leaves the resulting turn's delivery unchanged. Both channels share one quote formatter (sender-headed blockquote for quoted assistant/user, capped at 500 characters, media/unavailable placeholders) before the turn is created. An inbound voice note on either channel rides one shared gateway voice service: the API downloads, decodes to 16 kHz mono PCM16, and transcribes through the published voice module as the sending peer's own user, so the transcript becomes the message body and the take lands in that user's Voice archive. Any rejection is one explicit notice on the originating channel, never a silent drop.
- For manager turns, the worker mirrors user text from web or CLI through the gateway before execution; neither channel echoes its own input. WeChat-origin turns reply only through the WeChat outbox regardless of preference; all other manager replies (including Telegram-origin) use the gateway. Automatic manager image pushes to Telegram run only when fallback semantics allow Telegram (preferred Telegram, fallback on, or unset preference with no bound WeChat account) and Telegram is bound.

## Out of Scope

- Outbound WeChat images, attachments, and files (inbound WeChat images/files/voice use the shared inbound path).
- Changing inbound routing or moving image delivery off Telegram.
- Deleting the explicit Telegram send command/endpoint.
- A deployment-wide or bot-level channel default.
- Bridge recovery beyond the existing bounded outbox retry.
- Editing routine skills that still call the explicit Telegram send path (they live in the config checkout and move only after the host surface deploys).
