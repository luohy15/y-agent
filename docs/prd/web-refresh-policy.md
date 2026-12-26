---
title: Web Refresh / Revalidation Policy
type: prd
project: y-agent
feature: web-refresh-policy
status: active
---

# Web Refresh / Revalidation Policy

## Motivation

The authenticated web app is a multi-panel SPA whose centre tabs stay mounted while hidden and whose host chrome and modules share one SWR cache. Nobody owned automatic revalidation: a surface the user cannot see kept polling, revalidating on focus and reconnect, and retrying failed reads, wasting quota and waking VMs for unread data. Sharing the cache did not share ownership; a hidden subscriber could decide focus behavior and starve a visible one. Explicit refresh also had no home: buttons appeared in different rows with different icons and spin behavior, one performed a side-effecting sync, and each new module surface either reinvented it or shipped without one. A generic host-side middleware parking every hidden surface's reads was investigated and rejected: it cannot preserve resource identity, mutation semantics, and infinite-list state without becoming a custom cache adapter, and it broke data-dependent surfaces.

## Decisions

### Automatic revalidation: surface-scoped and module-owned

- The host tells a mounted detail surface whether it is the active tab; combined with document visibility, a module gets the one fact it cannot determine alone. A module opts a specific resource in: while the owning surface is hidden, its interval polling, focus revalidation, reconnect revalidation, and automatic error retry are suppressed; on becoming visible the owner refreshes that resource once. Real keys, cached data, errors, and mutations are never substituted, and everything on the hidden surface is preserved.
- Each gated resource has exactly one subscriber in the surface (children receive the owner's response and callbacks as props), fixing first-subscriber starvation. A first read on mount and an in-flight request when hiding may still complete; this is not an exactly-once network guarantee. Sub-view granularity applies: a metadata read does not acquire a poll because its parent is open, and a live sub-view's poll stops when another sub-view shows.
- A resource shared with a separately mounted panel keeps fetching regardless of detail-tab visibility. Modules that have not adopted the policy keep their previous behavior; adoption is per resource and verifiable. Global revalidation defaults, awaiting-todo freshness, chat discovery, the live SSE message path, and module-registry discovery are untouched.

### Explicit refresh: generic host-owned tab chrome

- The centre tab's chrome carries at most one refresh control in the same position with the same icon and spinner for every refreshable tab; it is absent on tabs with nothing to refresh (static inline artifacts) and present on every module tab by default with no module opt-in. Titles are "Refresh" on a module tab and "Refresh file" on a host special tab. The host owns a minimum visible spin duration and awaits revalidation plus remount scheduling, not network work the remounted surface starts afterwards.
- Host special tabs refresh their own data directly. Every module detail tab runs one generic two-stage refresh: revalidate every SWR key the tab's subtree currently subscribes to (bound mutates, which bypass dedupe and error-state gates), then remount that tab's subtree (reaching plain-effect fetches no cache write can reach). Ordering is load-bearing: the draft guard runs before either stage because a refreshed payload can replace the editor holding the draft; cancelling starts neither stage. Once accepted, remount waits for stage 1 to settle so in-flight revalidation is not aborted.
- Refresh state is per open tab keyed by tab key and dropped when the tab closes; it is inert where the host renders no tab chrome. Reopening starts clean. Refresh preserves persisted selectors, sort, filters, navigation, and other tabs; it discards only that tab's transient state (scroll, expand/collapse, unsaved draft with confirm). An explicit refresh overrides a module's long automatic deduping interval.
- `useTabDirty(dirty)` is the draft guard (contract v18); it is a guard, not a capability gate, and refresh works on modules that never call it. Wrapping panel mounts bumps the contract to v19 so a module can declare that floor. The superseded `useTabRefresh` stays exported as a documented no-op so module versions that call it remain rollback-reachable; deleting it is a follow-up when they are not.
- Domain actions that are not view refreshes stay module-owned controls with their own wording: the Bot spend sync from the relay, the Bot limit-window retry, and the Finance ledger re-read. Per-module view-refresh buttons on centre tabs are retired. The File module keeps its own header refresh on ordinary file tabs because those tabs render no host breadcrumb row and its refresh preserves unsaved edits.
- Sidebar-panel refresh (todo 3680): the left sidebar's selected panel gets the same host control in the existing host row (trailing an "Open full view" action when present, or beside a compact label for built-in panels). It shares the contention-safe invocation/minimum-spin/duplicate-click runner with centre tabs and the demo detail slot. Its registry and nonce are keyed by panel identity plus account, separate from centre/right state, reset when the selected panel or account changes. The six host built-in panels run stage 1 only (no remount) because they hold load-bearing local state and have no draft guard; duplicate in-panel refresh buttons are retired only where this new control replaces them (the same instance in a centre tab or public trace view keeps its own). The module-panel host half ships with v19 (registry/nonce wiring plus the row control, two-stage behavior, module may opt into the draft guard); per-module duplicate-button retirement and floor declaration is separate module-repository work. A module panel with no detail surface to open still gets no host row in this slice. The activity rail gets no control.

### Lazy tab mount and hidden-effect suppression (todo 5083)

- Workspace tabs mount on first activation; a never-activated tab renders nothing and sends no request. Activated tabs stay mounted inside React 19.2 `<Activity>`: hidden tabs preserve React state, DOM, scroll position, and drafts while every effect pauses (SWR focus/interval/retry, SSE, plain-effect fetches). Returning to a tab resumes its effects, so a plain-effect surface may fetch again only after it becomes active.
- `detailContext.active` is true only for the active tab while the workspace surface itself is visible (files mode, no target gate); chat mode suspends the whole FileViewer. The host snapshots each tab registry's dirty state when the tab loses active visibility, because hidden `useTabDirty` effects unregister under `<Activity>`; close/preview-replace guards keep confirming the hidden draft until reactivation restores the live readers.
- Host panels are lazy: left sidebar and right panel mount children on first open, and closing hides them with `<Activity>` so query/sort/scroll state survives. At any viewport only one right-panel surface owns the panel mount: the desktop pane at 768px and above, the mobile drawer below 768px (including 640-767px, which no longer renders the desktop pane). The chat shell stays always mounted to keep its SSE session alive.
- Module-internal tab groups (English, Link, Timeline coverage, Media) follow the same first-activation plus `<Activity>` rule in the module repository; their release follows the host deploy.

### Contract, delivery, and rollback

- No backend contract change, API route change, or migration; the host half ships through the web bundle deploy only. Module bundler resolution does not block implementation on the host bump, but module typecheck and the stamped minimum host floor do: the local SDK re-materializes from the installed CLI after the bump reaches the canonical host checkout; force-installing a worktree CLI or hand-editing the contract is not acceptable.
- Ordering must hold: host source integrates to the canonical checkout, host web bundle deploys and reports the new contract version, then modules publish one at a time each asserting the expected stamped floor. Publishing before the host is live leaves tabs on a version-skew card; publishing with a stale floor is worse (module mounts then crashes). The loader enforces the floor client-side, so no in-module fallback exists.
- Rollback hazard is explicit: rolling the host web bundle below the contract version an active module requires disables those tabs at once. Rollback is therefore per module, and each module's active version is recorded immediately before publishing because another trace may have moved a pointer. Both draft guard and superseded no-op must stay on the demo runtime's safe export allowlist or the public demo throws once a module using them loads.

## Out of Scope

- Generic hidden suppression of module-internal resources beyond host tab/panel `<Activity>` gating; modules own their internal tab split and release separately (todo 5083). A global opt-out of focus revalidation or change to global SWR defaults.
- Module bundle or server-side response caching and payload trimming.
- Refresh controls on the activity rail itself; per-module sidebar-panel adoption (retiring duplicate in-panel buttons, adding guards, declaring v19).
- The File module's own header refresh on ordinary file tabs, and refresh controls on surfaces neither tab chrome nor sidebar panel reaches (right drawer, chat shell).
- Migrating the host's five legacy special tabs onto the registry mechanism.
- Browser-contract version ledger (owned by [module-system](module-system.md)); Bot spend/limit data meaning (owned by [bot-usage](bot-usage.md)); todo detail navigation (owned by [todo-detail-view](todo-detail-view.md)); File sidebar expansion/selection/refresh (owned by [filetree-navigation-state](filetree-navigation-state.md)).
