---
title: Bot Config Detail Modal
type: prd
project: y-agent
feature: bot-config-detail-modal
status: active
---

# Bot Config Detail Modal

## Motivation

In the Bot viewer Config tab, opening a bot's full editor used to expand an inline table row. That made the table hard to scan, mixed selection state with row rendering, and did not match the repository's other dialog patterns. After the detail moved into a modal, a second problem appeared: detail-only fields sometimes rendered empty or stale. The form seeded once from incomplete list data or from a never-invalidated detail cache, so a cold open or a post-save reopen could show values that were not the bot's saved config.

## Decisions

- Config-tab detail editing opens in one modal dialog instead of an expanded table row; the table keeps one row per bot. The modal reuses the existing detail editor behavior (full config, edit/save, enable/disable, delete non-default bots, today's model usage) and supports standard close interactions.
- The modal title includes the bot name. Close button, backdrop click, and Escape dismiss it; clicking inside the panel does not. Escape is scoped locally so it never closes an unrelated create-bot form. The Config-row status-dot toggle stays an in-place action that never opens the modal.
- A successful Save revalidates the bot list and leaves the modal open. A successful Delete closes the modal. Close paths discard unsaved local edits without confirmation, matching the previous inline dismiss behavior. There is no shared modal framework and no focus trapping.
- The list endpoint stays a summary payload for the table. The per-bot config endpoint is the single authoritative source for form seeding: the editable form mounts only after the complete config detail loads, with a brief loading state in the modal body. Detail-only fields never seed from the list-row fallback.
- A successful Save or enable/disable invalidates and revalidates the per-bot config detail cache in addition to the bot list, so a reopen reflects the saved values. Background list or usage revalidation never clobbers in-progress edits.
- The load gate was preferred over an unconditional resync (which would clobber edits) and over flash-free list seeding with a guarded resync (rejected for this feature).

## Out of Scope

- Shared modal component extraction, focus trapping, and unsaved-change confirmation dialogs.
- Redesigning the New bot create form or changing bot-config API request/response shapes, validation rules, or server-side save/delete semantics.
- Expanding the list payload with detail-only fields to avoid client gating.
- Bot dispatch and tier routing policy (owned by [bot-routing](bot-routing.md)) and bot usage analytics and subscription limit windows (owned by [bot-usage](bot-usage.md)).
