---
prd: dsh-agent-patch
todo: 4598
status: implemented
---

# dsh launch patch and plugins, owned by the `agent` module

## Problem

A `dsh` turn starts with a `--patch` file: a YAML launch patch naming the
provider, model and reasoning effort, plus four module-owned Cordis plugin
sources that y-agent inserts into that same patch (prompt section, live steer,
OpenRouter cache-counter normalization with session affinity, reported-cost
spooling and the adaptive-thinking rewrite, and the Baseten Bearer auth of todo
4727). All of it used to live inside the deployed `y-agent` tree — the patch
as a Python string builder, the plugins as `.mjs` files beside the backend. A
fifth plugin, the cross-model replay repair (todo 4599), is host-owned from
the start and never comes from the bundle.

That made the cheapest possible change — one sentence of prompt prose, or a
line in a plugin — cost a full worker redeploy, with everything else a redeploy
touches. The bytes are declarative resources; nothing in them is host logic.

## Mechanism

The bytes move to the **`agent` module** (`code/y-module/agent`, todo 4598 S5).
The **host keeps the whole mechanism**: when the patch is written, where it is
written, which route rows are authoritative, and every safety rule.

```
code/y-module/agent/overrides/{launch.yml, plugins/*.mjs, manifest.json}
  │  y module publish agent          → immutable module_version (api.zip)
  ▼
shared bucket: <api_storage_key>     → sha256-verified, overrides/* only
  │  worker: dispatch-scope-gated, owner-scoped, 60s per-owner cache
  ▼
worker _dsh_overrides_bundle         → validate; no bundle → base + OR plugin
  ▼
agent.dsh_overrides.render(bundle)   → route rows authoritative, template text
  ▼
node: --patch file + staged .mjs     → next dsh launch
```

### Publish → next launch, no redeploy

A publish applies at the **next launch**: the next turn of a running chat (each
turn's closeout relaunch), a steer-fallback relaunch, or a new chat. A turn in
flight is never re-patched; dsh reads `--patch` once at process start and
cannot hot-reload a provider. That boundary is deliberate, not a gap.

The worker caches one bundle per owner for 60 seconds
(`DSH_OVERRIDES_TTL_SECONDS`), so a single turn's relaunches render one bundle
and the following turn picks up a publish.

### Host authority (what a module may not change)

| Host-owned | Module-owned |
| --- | --- |
| the route rows: `provider`, `model`, `reasoningEffort`, `thinking`, the `llm-deepseek.models` catalog row (`id`, `inputModalities`, todo 4590), the `llm-deepseek` and `agent-default-model` blocks | the launch template text, its banner comment and optional system-prompt section, `{name}` slot values |
| when and where the patch is written, argv, the spawn anchor, the stage path, the spool directory, each wired plugin's config values (steer spool dir, prompt section text, OpenRouter `session_id` / `cost_file` / `thinking` / `effort`) | the plugin sources and their declared capabilities |
| the tool-scope rows that narrow dsh to the y-agent tool allowlist (todo 4600) | (none: a template row is rejected) |
| the launch-disabled rows (`session-title-llm`, todo 4618) | (none: a template row is rejected) |
| the OpenRouter-only reconfigured row (`session-log-deepseek` `enabled: false`, todo 4623) | (none: a template row is rejected) |
| validating every bundle before it is staged; the bundle-less base patch and the host-owned plugins | prose that travels as `config.text` |

A template line naming a route id or directive is rejected
(`route_override_not_allowed`, `launch_directive_not_allowed`), not merged.
Route rows are always produced by the host from the launch's own model,
effort and route, so a published bundle cannot repoint a turn at another
provider or model.

### Tool scope (todo 4600)

dsh 0.2.2-rc.5 has no config-level allow/deny contract, so
`dsh_overrides.render` disables whole base-profile plugin rows on **every**
launch: `TOOL_SCOPE_DISABLED_ROWS` (16 subagent / workflow / job / workdir /
goal / todo / web rows) and `TOOL_SCOPE_NARROWED_ROWS` (`tool-bash`
`enableRunInBackground: false`, `tool-fs` `applyPatch: false` with its
`readImage` default untouched, so `read_image` stays). The model surface is
`bash edit glob grep read read_image skill write`. A template row is refused by
`parse_launch_yaml`, and the bundle-less base patch carries the same rows, so a
published bundle can change prose and plugins but never the tool surface.

Beyond the tool scope, `LAUNCH_DISABLED_ROWS` disables `session-title-llm`
(`@deepseek-ai/dsh-session-title-first-prompt-llm`) on every launch (todo
4618). dsh would otherwise spend an extra first-prompt LLM call (a ~55 KB body
with adaptive thinking) generating a session title y-agent never reads. These
rows are host-emitted like the tool scope, so a bundle cannot re-enable the
call.

On the OpenRouter route `OPENROUTER_CONFIGURED_ROWS` also turns off
`session-log-deepseek` (`@deepseek-ai/dsh-session-log-deepseek`, `config:
enabled: false`, todo 4623). That plugin uploads a lossless copy of the session
as the top-level `dsh_session_log` field (48.5 KB of an 80.5 KB first-turn
body); OpenRouter ignores the field, so there it only adds upload bytes and a
second copy in the AI Gateway's stored request logs. y-agent never reads it,
and resume replays the local session file under `DSH_HOME`, so disabling it
loses nothing. The official route keeps the vendor default: there the field
reaches a receiver that owns its retry/replay semantics. The row is
host-generated like the others, so a bundle cannot re-enable the upload.

Plugin policy (`dsh_overrides.check_plugin`) fails closed on a bare npm import
(the node has no package root there, so dsh would fail the install), a dynamic
import, `require`, a process spawn, and a second default export. Each plugin
declares capabilities from a closed set (`fs:read`, `fs:write`, `fs:spool`,
`net:fetch`, `none`); anything else refuses the bundle.

### No built-in bundle; two host-owned plugins

The host carries **no** copy of the bundle (todo 4598 no-defaults decision,
superseding plan D8's former built-in bundle copy). When the module is absent,
disabled, unreachable, or its active version is not published to this caller's
scope, the worker logs `dsh_overrides_unavailable` and the launch renders the
host-generated **base patch**: the authoritative route rows and tool-scope rows,
no banner, no system-prompt section, and only the host-owned plugins below.

**The OpenRouter normalization plugin is the conditional fallback.** An
OpenRouter-routed dsh turn fails on the provider's null
`cache_read_input_tokens` / `cache_creation_input_tokens` before any text
arrives, so when the module bundle is unavailable, or its
`dsh-openrouter-usage` plugin is missing or invalid, the host substitutes its
own copy of those bytes into the patch (staged as
`cc-<chat_id>-openrouter.mjs`) and logs the same `dsh_overrides_unavailable`
warning. The same plugin also supplies what the dsh adapter omits (todo 4597):
it adds `x-session-id` to every Messages request on that route, and appends
each billed request's reported `cost` to a per-chat spool
(`/tmp/cc-<chat_id>-openrouter-cost.jsonl`). Both values are host-rendered
config (`session_id`, `cost_file`), never bundle text; `dsh_openrouter.install`
truncates the spool at every launch, and closeout reads it to record the turn's
real cost in `model_request_usage` (`cost_basis='real'`, apportioned across the
turn's step rows). The same plugin carries the thinking rewrite described
below; its `thinking` / `effort` config is host-rendered there too. There is no
fallback for the prompt, steer or bearer plugins:
without the module, the prompt and steer plugins are simply absent (a mid-turn
message ends the turn and closeout relaunches it, the pre-plugin behavior), and
a Baseten launch keeps sending only `x-api-key` and fails with 401. The host
does not fail the launch on a missing bundle.

**The cross-model replay repair is unconditional and host-owned** (todo 4599).
dsh 0.2.2-rc.5 keeps a thinking block's `signature` only when the stored
message's model equals the request's model; on a bot model change it emits the
block without the key and the provider rejects the whole Messages request with
`Invalid Anthropic Messages API request`. Every launch therefore inserts
`dsh-replay-repair` from the host bytes beside
`agent/src/agent/dsh_fallback/replay_repair_plugin.mjs` (staged as
`cc-<chat_id>-replay.mjs`), on both routes and in the bundle-less base patch. A
bundle that declares the same plugin id is replaced outright rather than
trusted: the repair is launch safety, not prose. The plugin only drops
assistant thinking blocks whose `signature` is not a string; a same-model
replay is fully signed and its request bytes are returned unchanged.

The same plugin also repairs the inbound stream (todo 4646). The provider or its
gateway occasionally drops the final 2-char `input_json_delta` that closes a
tool call's arguments (`"}`), and dsh's translator JSON-parses every tool call at
`message_stop` unless the stop reason is `max-tokens`, so that stream ends the
turn with `MALFORMED_RESPONSE: ... tool input is invalid JSON`. The plugin
buffers the `content_block_*` frames of each `tool_use` block and reads
`message_delta.stop_reason`; only when the stop reason is `tool_use` and
appending exactly `"}` or `}` yields a JSON object does it inject one synthetic
`input_json_delta` before that block's `content_block_stop`, with a stderr
diagnostic, and it returns a new `Response` without `content-encoding` /
`content-length`. Every other stream (a valid tool call, a text answer,
`max_tokens`, an unterminated or aborted stream) is forwarded byte-identically,
so a genuinely truncated tool payload keeps the bounded one-turn failure.
Repair-and-execute is the chosen behavior: a `tool_use` stop asserts normal
completion, and in the lost-closure case the command text is complete.

**The bearer auth plugin is bundle-only, with no host copy** (todo 4727). dsh
0.2.2-rc.5's `deepseek-official` route authenticates through
`@deepseek-ai/dsh-llm-deepseek-api-key`, whose `resolveAuth` sends only
`x-api-key`, while Baseten's Anthropic-compatible endpoint
(`https://inference.baseten.co`) reads only `Authorization: Bearer`: measured
against Baseten on 2026-12-11, `x-api-key` alone is 401, Bearer alone and the
two headers together are 200. The module's `dsh-bearer-auth` plugin
(`net:fetch`) wraps the turn's fetch and, for a request that already carries
`x-api-key` and no `authorization`, adds the token from the process's own
`DEEPSEEK_API_KEY`; every other request passes through untouched, so the
OpenRouter Messages mount (which accepts a Bearer header natively) and the CC
relay (whose extractor reads `x-api-key` first) keep their behavior. It is
inserted on both routes, stages as `cc-<chat_id>-bearer.mjs`, changes no route
row, base URL or existing header, and logs nothing. Being request-shaped rather
than launch safety, it has no host fallback: without the module bundle a
Baseten launch still fails with 401.

An available but **invalid** bundle keeps the renderer's long-standing
behavior: the invalid template prose is skipped and every plugin that passes
its own check is kept, so one bad plugin does not discard the others; a
missing or invalid OpenRouter plugin is additionally covered by the host copy,
and the replay repair survives because the host inserted it before rendering.

The bundle lives only in `code/y-module/agent/overrides/`; a change there is
one `y module publish agent` and applies at the next launch. This makes the
module the single source of truth, so an unpublished or unreachable module
means a base patch with the OpenRouter fallback rather than a silently stale
host copy.

## Thinking and effort (todo 4616)

Every dsh turn thinks adaptively at the requested effort. `y chat --effort
low|medium|high|xhigh|max` is admitted for the dsh bots; no explicit effort
means `high` (claude_code's default, and dsh's own default effort).

dsh's `llm-deepseek` route schema accepts only `off|low|high|max`, and an
enabled thinking block without `budget_tokens` is rejected, so the route row
cannot carry the policy. The launch patch therefore keeps the OpenRouter route
row at `thinking: disabled` / `reasoningEffort: off`, and the exact level rides
the `dsh-openrouter-usage` plugin config as host-rendered
`thinking: "adaptive"` + `effort: "<level>"`. On each Messages POST to an
OpenRouter mount, the plugin rewrites the outbound body to
`thinking: {type: adaptive}` with `output_config.effort` set; without that
config, or with a level outside the five values, the body is untouched. That
keeps any host/plugin version mix safe: a plugin that predates the config
ignores it (no thinking), and a host that predates the config renders none.

The official `api.deepseek.com` route keeps dsh's native shape and its own
three-value effort enum, so `medium` maps to `high` and `xhigh` to `max` there.
The bots in service route through OpenRouter, so this only affects future
configs.

On the stream side, dsh's `thinking` event becomes reasoning content on the
next committed message (the answer text or the tool call it precedes) rather
than an empty assistant message, so the web chat shows no blank bubbles.

## Provider routing and service tier (todo 4752)

The DeepSeek Messages adapter sends neither a `provider` object nor a
top-level `service_tier`, so a dsh bot could not pin its endpoint pool or ask
for priority capacity. Both now ride the same host-rendered plugin config as
the thinking policy, from a bot's explicit `openrouter_config` row (the free
JSON column, no migration):

```json
{"provider": {"only": ["baseten/fast", "together/fast"]}, "service_tier": "priority"}
```

Writes are strict and reads are lenient. `storage/dto/bot.py`
`normalize_openrouter_config` is the one funnel (`bot_config.add_config`), and
it rejects an unknown top-level key, an unknown `provider` key, a slug list
outside 1-16 entries, a slug that is not
`^[a-z0-9][a-z0-9._-]*(/[a-z0-9][a-z0-9._-]*)*$` (≤64 chars), a `sort` outside
`price|throughput|latency`, a non-boolean `allow_fallbacks` /
`require_parameters`, and a `service_tier` outside
`default|flex|priority|fast|ultrafast`. The allowed `provider` keys are
`order` / `only` / `ignore` / `allow_fallbacks` / `sort` /
`require_parameters`. The bot write path already turns `ValueError` into a
422, so a bad value never reaches storage. A malformed stored row reads as "no
config" (`provider_prefs` / `service_tier_pref` return none, the worker logs
one line), never as a launch failure.

Only an explicit row injects anything. The readers deliberately ignore
`effective_openrouter_config`'s throughput default, so no existing OpenRouter
bot starts sending `provider.sort`, and an unconfigured launch's patch and
request bytes stay unchanged.

Injection points: the worker's `_build_dsh_params` resolves the prefs, the
tier and the request model (`dsh_openrouter_routing`) on the OpenRouter route
only, and passes them to `start_detached_dsh_ssh` →
`dsh_overrides.render(..., provider_prefs=, service_tier=)`, which renders
them into the `dsh-openrouter-usage` config as JSON text (`provider_prefs`) and
a bare string (`service_tier`). The plugin parses and re-sanitizes both, then
writes `payload.provider` and `payload.service_tier` on each Messages POST.
Each field is validated on its own, an invalid one is skipped, and with
nothing valid the original init is returned, so a host/plugin version mix
degrades to no injection. The `dsh_patch_render` contract keeps its v44
parameter set; these are launch facts the worker resolves, not module inputs.

`only` / `order` and a `service_tier` conflict with the `:nitro` variant (it
sorts by throughput and admits priority endpoints), so such a pin drops the
suffix from the launch's request model. A lone `provider.sort` leaves the
model string alone. The same rule applies to the pi provider definition.

Rollback is clearing the bot's `openrouter_config` (or just the field being
turned off): with no explicit row the patch and request body return to their
pre-change bytes.

## Image input (todo 4590)

Headless dsh builds exactly one `{type:"text"}` user message and has no image
flag or stdin attachment, so an attached image reaches the model through dsh's
own `read_image` tool rather than a native content block. y-agent makes each
image readable on the node (a host-local or `s3://` source is staged under
`/tmp/cc-<chat_id>-images/`; a path that already exists there, such as an EC2
asset path, is passed through unchanged), and `_dsh_build_exec` appends a
**host-owned** prompt block that names each resulting path and requires
`read_image` before answering.

The DeepSeek Messages adapter refuses an image for an uncatalogued model
(`IMAGE_UNSUPPORTED_MODEL`), so on the OpenRouter route the host also emits
`llm-deepseek.models: [{id: <exact request model string, preset included>,
inputModalities: [text(, image)]}]`. It rides **every** launch, not only image
turns: a resumed session replays its image blocks through the adapter. The
official route keeps dsh's built-in catalog and `/models` discovery, so it
emits no row.

The modality list comes from `model_context_window.input_modalities`, filled by
the daily OpenRouter catalog sync from `architecture.input_modalities` (NULL
reads as text-only). `dsh_overrides.render(..., image_input=...)` and the
backend contract v44 `image_input` launch parameter carry it; the host resolver
is `model_context.get_image_capable`. On the OpenRouter route a turn with images
whose model is not image-capable fails the launch with one error naming the
model instead of letting `read_image` fail inside the turn. Image input is not
a routing or creation input: there is no capability-aware bot selection and no
manager special case. A mid-turn steer with images still ends the running turn
and relaunches it (no plugin image support).

The provider also bounds one request to 16 file references, while dsh counts
one reference per **retained `read_image` occurrence** in the session history,
not per unique file: one wire image block per retained result, with the upload
deduped by attachment id. Past the 16th occurrence the provider rejected the
whole turn with a 400 (`Too many file references`), so the OpenRouter
`llm-deepseek` row carries the bound explicitly (todo 4654):

```yaml
    maxImagesPerRequest: 16
    imageOffloadCountQuantum: 1
```

Both keys are required. With only the bound, dsh's `resolveAdapterOptions`
refuses the launch (`imageOffloadCountQuantum must not exceed
maxImagesPerRequest`); a quantum of 1 trims only the excess. When dsh's
`requiredImageOffload` reports an overflow, the `compaction-image-offload`
plugin (mounted in `@deepseek-ai/dsh-base`, not disabled by the tool scope)
turns it into one durable `image/offload` decision, replaces the oldest image
occurrences with placeholder text that still names the saved path, and retries,
so a dropped screenshot stays re-readable. The official `api.deepseek.com` row
does not carry the pair: no dsh bot uses that route, and whether its limit lives
in the gateway or upstream DeepSeek is unverified. The row renders per launch,
so a running turn keeps the old rows and the next launch picks the fix up.

## Dev-trace context snapshot (todo 4677)

A dsh turn has no in-turn clock and no model window: `dsh-time-context` is not
mounted on the headless profile, and the window would normally come from the
adapter's model info. The host's `llm-deepseek.models` row carries
`id`/`inputModalities` only, and adding `contextWindow` there is refused on
purpose: it would arm the base `compaction-basic` row, whose
`floor(min(0.8·W, W − O − 65536))` budget would compact history inside the turn
and fight y-agent's resume gate and handoff model. The window therefore stays a
host-rendered launch fact, never catalog data.

The host renders `context_window` and `started_at` into the `y-agent-prompt`
plugin's config only when the chat's trace has a `skill=dev` chat and the
resolved model has a catalog window. The gate is trace-level, so the leader's
own launches are covered as well once a design / plan / impl / review phase
chat exists; it does not consult `dev_worktree.todo_id` (a plan or design
phase has no worktree). With the key present, the plugin registers one
`systemPrompt.context` contribution whose provider text is rebuilt at each
assembly:

- used tokens from dsh's own `tokenMeter.contextPressure(session)` (input plus
  cache read plus cache write: the last provider-reported request size, more
  accurate than the closeout-time badge approximation);
- `Date.now() - started_at` for this turn's elapsed time, anchored at the
  launch input's timestamp and falling back to the plugin's load time.

Both numbers are quantized downward (10k tokens, 5 minutes), so the durable
runtime-context snapshot is re-sent a handful of times per turn rather than
every step, and each re-send replaces the earlier snapshot instead of
appending a second fact. A missing meter, an unavailable session or no
provider settlement yet yields empty text: no contribution, no injected
message, no assembly failure. Using a context contribution rather than a
section is what keeps the Anthropic prefix cache intact: a section change
rewrites `system[0]` on every step.

Neither key appears on any other launch, so a non-dev trace's patch stays
byte-identical, and either deployment order stays inert: the plugin without
`context_window` registers nothing, and the host without a published module
renders only its base patch.

## Scope of the launch-time read

The launch-time read follows the active version's `dispatch_scope` (todo 4638),
the same per-version exposure the module HTTP dispatcher honors. The worker
cannot use the API-hosted `GET /api/module/agent/overrides` document: its
Lambda carries only the storage and agent layers, and the sync
`published_module_json` call cannot run on the dispatch event loop.
`agent.dsh_module_bundle` therefore reads the active version's immutable
`api.zip` straight from the shared bucket: it resolves the maintainer's
`agent` module row, verifies `api_sha256`, lifts only `overrides/*`, and never
imports or executes module code.

- The deployment sets `Y_AGENT_MODULE_MAINTAINER_USER_ID` (public string
  `user_id`, resolved to the internal id at call time).
- The maintainer reads their own active row. Any other owner reads the
  maintainer's row only when that active version declared
  `dispatch_scope: authenticated`, and only when the caller passes the
  deployment's admission check. The dispatcher works the same way: it resolves
  one owner's version and widens only the caller.
- A version left at the `maintainer` default stays private. Any other owner
  gets no bundle and launches the host-generated base patch plus the OpenRouter
  fallback. That is the no-defaults path, not an error: the transport returns
  `None`, the worker logs `dsh_overrides_unavailable`, and the turn still runs.
- The module's `GET /api/module/agent/overrides` route is still a v23
  `published_module_json` surface, maintainer-bound there. The worker path does
  not go through it, so the two audiences are decided separately: the route
  keeps its maintainer gate, and the launch read follows `dispatch_scope`.
- The bundle is the maintainer's bytes, never owner data: `dispatch_scope`
  widens who may render them, not whose rows are read. A republish that states
  `dispatch: authenticated` widens that one module's launch overrides to every
  admitted account, and a rollback restores the scope the older version was
  published with.

This is single-operator software today, so the maintainer is normally the only
account that publishes; the scope column is what lets a second admitted
account's dsh launches render the same bundle without a maintainer-only special
case.

## Contract

The `agent` module requires **backend contract v43**, which adds the pure
`dsh_patch_render(manifest, params)` and `dsh_patch_validate(manifest)`
capabilities (no `user_id`, no request owner, no session — the bundle is not
owner data). `y agent overrides list|check` validates locally, so a candidate
can be checked from a worktree before it is published. Contract v44 (todo 4590)
adds the optional `image_input` launch parameter; it is additive, so the module
keeps its v43 floor.

## Deployment order

1. Deploy the v43 host (worker + agent layer). It no longer carries the former
   built-in bundle; only the two host-owned plugins remain at
   `agent/src/agent/dsh_fallback/openrouter_usage_plugin.mjs` and
   `agent/src/agent/dsh_fallback/replay_repair_plugin.mjs`.
2. Land and publish the `agent` module (`y module publish agent`).

A v43 host without the published module launches every dsh turn on the
host-generated base patch plus the host-owned plugins, so publish the module
before the first dsh turn is expected to carry the prompt and steer plugins.
A Baseten-routed launch additionally needs a bundle that declares
`dsh-bearer-auth`, since that plugin has no host copy.

## Acceptance (todo 4598)

- The module's published override document (the active version's `api.zip`
  `overrides/*`, equal to the module API's `GET /overrides` payload) is
  accepted by the worker's bundle path (not silently defaulted) and renders
  **byte-identical** to the pre-change module render for every route
  combination.
- A version published with the default `maintainer` scope or an unreachable
  module launches on the host base patch plus the host-owned plugins (the
  replay repair always, the OpenRouter normalization on that route), logs
  `dsh_overrides_unavailable`, and does not raise. Todo 4638 widened this:
  an `authenticated`-scoped active version now reaches an admitted
  non-maintainer owner from the maintainer's row.
- A module bundle whose `dsh-openrouter-usage` plugin is missing or invalid
  still renders the host copy of that plugin, and a bundle that declares
  `dsh-replay-repair` has it replaced by the host copy (todo 4599).
- An invalid bundle (route override, bare-npm plugin import, garbage
  transport) skips its prose and keeps each valid plugin rather than failing
  the launch.
- The agent layer no longer ships the former built-in bundle copy; the
  OpenRouter fallback bytes equal the module's `a94dca1` plugin. (Todo 4597
  changed both copies together: the fallback stays byte-identical to the
  module's `dsh_openrouter_plugin.mjs` and now also carries the
  `x-session-id` header and the cost spool.)

## Out of scope

- Hot-reloading the patch or plugins mid-turn; dsh cannot.
- Moving the steer frame protocol or the spool lifecycle into the module.
- Per-namespace or per-user prompt variants.
- Publishing from a worktree: `y module publish` pins the canonical source
  root (todo 3073), so module work must land there first.

## References

- `code/y-module/agent/README.md` and `overrides/README.md` — module side.
- `docs/prd/module-system.md` — module contract.
- `agent/src/agent/dsh_overrides.py` — validator and renderer.
- `worker/src/worker/runner.py` (`load_dsh_overrides`) — the launch-time load.
