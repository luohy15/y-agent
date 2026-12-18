---
title: dsh Launch Patch and Plugins
type: prd
project: y-agent
feature: dsh-agent-patch
status: active
---

# dsh Launch Patch and Plugins, Owned by the `agent` Module

## Motivation

A dsh turn starts with a launch patch naming provider, model and reasoning effort, plus module-owned Cordis plugins inserted into that patch (prompt section, live steer, OpenRouter cache-counter normalization with session affinity, reported-cost spooling and adaptive thinking, and Baseten bearer auth). All of it lived inside the deployed y-agent tree. The cheapest possible change, one sentence of prompt prose or a line in a plugin, cost a full worker redeploy with everything else a redeploy touches, even though the bytes are declarative resources and nothing in them is host logic.

## Decisions

### Module ownership and host authority

- The declaration bytes live in the `agent` module and publish applies at the **next launch**: the next turn of a running chat (closeout relaunch), a steer-fallback relaunch, or a new chat. A turn in flight is never re-patched; dsh reads the patch once at process start and cannot hot-reload a provider. The worker caches one bundle per owner for 60 seconds (configurable) so one turn's relaunches render one bundle and the following turn picks up a publish.
- The host keeps the whole mechanism: when and where the patch is written, argv, spawn anchor, stage path, spool directory, route rows (`provider`, `model`, `reasoningEffort`, `thinking`, the model catalog row and route/model defaults), per-launch wired plugin config values, and every safety rule. A template line naming a route id or launch directive is rejected, not merged; route rows are always host-generated from the launch's own model, effort and route, so a published bundle cannot repoint a turn at another provider or model.
- Tool scope: because dsh has no config-level allow/deny contract, the host disables whole base-profile plugin rows on every launch and narrows bash/fs rows so the model surface is `bash edit glob grep read read_image skill write`. Subagent/workflow/job/workdir/goal/todo/web rows are disabled. A published bundle can change prose and plugins but never the tool surface; the bundle-less base patch carries the same rows.
- The host also disables session-title generation on every launch (dsh would otherwise spend an extra first-prompt LLM call generating a title y-agent never reads), and on the OpenRouter route disables the DeepSeek session-log plugin that uploads a duplicate session copy the route ignores; the official route keeps the vendor default because its receiver owns replay semantics. A bundle cannot re-enable these rows.
- Plugin policy fails closed on bare npm imports, dynamic imports, `require`, process spawn, and a second default export. Each plugin declares capabilities from a closed set; anything else refuses the bundle. An invalid bundle skips its invalid template prose and keeps each plugin that passes its own check; the host never fails the launch on a missing or invalid bundle.

### No built-in bundle; host-owned plugins

- The host carries no copy of the bundle. When the module is absent, disabled, unreachable, or its active version is not published to this caller's scope, the worker logs `dsh_overrides_unavailable` and launches the host-generated base patch: authoritative route and tool-scope rows, no banner or system-prompt section, and only the host-owned plugins.
- The OpenRouter normalization plugin is the conditional fallback: an OpenRouter-routed turn fails on null cache-usage fields before any text arrives, so when the bundle is unavailable or its OpenRouter plugin is missing/invalid, the host substitutes its own copy and logs the same warning. That plugin supplies the session id header and appends each billed request's reported cost to a per-chat spool; closeout records the turn's real cost (cost basis `real`, apportioned across step rows). Its thinking/effort config is host-rendered. There is no fallback for prompt, steer, or bearer plugins: without the module they are absent (a mid-turn message ends the turn and closeout relaunches it; a Baseten launch sends only `x-api-key` and fails with 401).
- The cross-model replay repair plugin is unconditional and host-owned: dsh keeps a thinking block's signature only for the same model, so a bot model change emits a block without the key and the provider rejects the request. Every launch inserts the host copy on both routes and in the base patch; a bundle declaring the same plugin id is replaced outright. It also repairs an inbound stream that drops the final `}` closing a tool call, injecting one synthetic delta only when the stream is otherwise a valid tool_use JSON object, and forwards every other stream byte-identically. Repair-and-execute is the chosen behavior.
- The bearer auth plugin is bundle-only with no host copy: dsh's official-route auth sends `x-api-key` only, while Baseten's endpoint requires `Authorization: Bearer` (measured 2026-12-11). The plugin adds the bearer header only to requests that already carry `x-api-key` and no authorization, on both routes, changing no route row or other header. Without the bundle a Baseten launch fails with 401.

### Thinking, effort, routing passes, and images

- Every dsh turn thinks adaptively at the requested effort. `y chat --effort low|medium|high|xhigh|max` is admitted for dsh bots; no explicit effort means `high`. dsh's DeepSeek route schema accepts only off|low|high|max and rejects an enabled thinking block without a budget, so the route row stays thinking-disabled and the exact level rides host-rendered plugin config (`adaptive` + effort) rewritten onto outbound requests; a missing or invalid config leaves the body untouched, keeping host/plugin version mixes safe. The official `api.deepseek.com` route keeps the native shape, mapping medium to high and xhigh to max. Stream-side thinking becomes reasoning content on the next committed message rather than a blank assistant bubble.
- Provider routing, service tier, and generation parameters are OpenRouter preset data, never bot-table data: the preset is pinned from the model string, so one model string carries the same routing on every backend and API skin. The launch patch and request body carry no provider object and no `service_tier`; pins and tiers must not be reintroduced as launch inputs because a request-level provider replaces the preset wholesale. The former per-bot OpenRouter config column was removed from the entity, DTO and repository; the physical column was dropped by hand after a release without reads or writes (every production row was empty).
- Image input: headless dsh builds one text user message and has no image attachment, so images reach the model through dsh's own `read_image` tool. y-agent makes each image readable on the node and appends a host-owned prompt block naming each path and requiring `read_image` before answering. On OpenRouter the host emits the model catalog row with the exact request model string and text/image modalities on every launch (not only image turns, because resumed sessions replay image blocks); a turn with images whose model is not image-capable fails the launch with one error naming the model. Image input is not a routing/creation input. A mid-turn steer with images ends the running turn and relaunches it.
- The provider bounds one request to 16 file references counted per retained `read_image` occurrence, so the OpenRouter model row carries an explicit 16-image bound and a trim quantum of 1; dsh requires both keys, and an overflow becomes one durable offload decision replacing the oldest occurrences with placeholders that still name the saved path, then retries. The official route carries no pair. The row renders per launch, so a running turn keeps old rows.
- Dev-trace context snapshot: a dsh turn has no in-turn clock and no model window. Adding the window to the catalog row is refused on purpose because it would arm dsh's base compaction inside the turn and fight y-agent's resume gate and handoff model. The host renders context window and started time into the prompt plugin config only when the chat's trace has a dev-skill chat and the model has a catalog window; the leader's launches are covered too. Used tokens and elapsed time are quantized downward (10k tokens, 5 minutes) and sent as one replace-in-place context contribution rather than a system section, preserving the prefix cache. Missing meter/session yields empty text. Non-dev traces stay byte-identical and either deployment order stays inert.

### Scope, contract and deployment

- The launch-time read follows the active version's dispatch scope: the maintainer reads their own active row; another owner reads the maintainer's row only when the active version declared `authenticated` and the caller passes admission. A version left at the `maintainer` default stays private. The bundle is the maintainer's bytes, never owner data, and is read from the shared bucket (hash-verified, overrides only) without importing or executing module code. The module's management route keeps its maintainer gate; the launch read follows dispatch scope.
- The `agent` module requires backend contract v43 (`dsh_patch_render` and `dsh_patch_validate`, pure and not owner-bound); v44 adds the optional image-input launch parameter, additive so the module keeps its v43 floor. `y agent overrides list|check` validates locally before publish.
- Deployment order: deploy the v43 host (worker plus agent layer) first; it no longer carries a built-in bundle, only the two host-owned plugins. Then publish the `agent` module. A v43 host without the published module launches every dsh turn on the base patch plus host-owned plugins; a Baseten-routed launch needs a bundle declaring bearer auth.
- The module is the single source of truth for the declaration bytes; publish pins the canonical module source root, so module work must land there first.

## Out of Scope

- Hot-reloading the patch or plugins mid-turn; dsh cannot.
- Moving the steer frame protocol or the spool lifecycle into the module.
- Per-namespace or per-user prompt variants.
- Publishing from a worktree.
- Reintroducing provider pins, tiers, or a per-bot OpenRouter configuration column as launch inputs.
- Moving the cross-model replay repair or the OpenRouter fallback out of the host.
