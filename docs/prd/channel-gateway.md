---
title: IM channel gateway
type: prd
project: y-agent
feature: channel-gateway
status: active
---

# IM channel gateway

## Motivation

A bound channel is not necessarily reachable. Users need to check both facts for Telegram and WeChat, and see their notification preference and fallback order, without sending a message. Unbinding is destructive for WeChat and needs confirmation.

## Decisions

- The Gateway panel and `y gateway channels status` show Telegram first and WeChat second, with the same health and peer in panel and CLI, plus the notification preference and fallback order. A bound Telegram peer without a configured bot is unavailable, not unbound.
- Any admitted user can distinguish their own pending confirmation, an active peer with a stale bridge, a healthy binding, and a revoked peer. Account and peer ids, heartbeat and poll ages, last delivery error and outbox counts describe only that user's peer and never include message text, credentials, or another user's account or peer. An unadmitted caller sees WeChat as unsupported.
- Bind guidance directs users to the Telegram bot's private `/bind` command, the maintainer's WeChat login flow, or the caller's own WeChat bind flow. The panel never mints tokens or starts QR sessions.
- Unbind requires confirmation and explains the loss. Unbinding Telegram clears only the owner's DM binding; repeating it is harmless. WeChat unbind cancels the caller's live open or awaiting-code session and, when they have an active peer, revokes that peer and clears its contexts and queued messages; other peers stay. Repeating unbind when nothing is live is harmless. Rebinding uses the original flow.
- The host owns credentials, authorization, state and mutations. WeChat inventory and unbind are caller-scoped: an admitted user sees and removes only their own peer and live binding session. Unknown channels are rejected without mutation. The gateway module owns the panel and its thin routes.
- Availability and preference come from the [notification gateway](notify-gateway.md). Deploy the host contract before publishing the Gateway module; disable or roll back the module before lowering the host below it.

## Out of Scope

- Changing [Telegram delivery](telegram-delivery.md), [WeChat login or delivery](wechat-channel.md), notification settings, or IM history.
- Cross-user inventory, send-as, or revocation.
