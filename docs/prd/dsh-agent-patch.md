---
prd: dsh-agent-patch
todo: 4598
status: implemented
---

# dsh launch patch and plugins, owned by the `agent` module

## Problem

A `dsh` turn starts with a `--patch` file: a YAML launch patch naming the
provider, model and reasoning effort, plus three Cordis plugin sources that
y-agent inserts into that same patch (prompt section, live steer, OpenRouter
cache-counter normalization). All of it used to live inside the deployed
`y-agent` tree — the patch as a Python string builder, the plugins as `.mjs`
files beside the backend.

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
  │  worker: maintainer-gated, owner-scoped, 60s per-owner cache
  ▼
worker _dsh_overrides_bundle         → validate, else built-in fallback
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
| the route rows: `provider`, `model`, `reasoningEffort`, `thinking`, the `llm-deepseek` and `agent-default-model` blocks | the launch template text, its banner comment and optional system-prompt section, `{name}` slot values |
| when and where the patch is written, argv, the spawn anchor, the stage path, the spool directory | the plugin sources and their declared capabilities |
| validating every bundle before it is staged; the fallback | prose that travels as `config.text` |

A template line naming a route id or directive is rejected
(`route_override_not_allowed`, `launch_directive_not_allowed`), not merged.
Route rows are always produced by the host from the launch's own model,
effort and route, so a published bundle cannot repoint a turn at another
provider or model.

Plugin policy (`dsh_overrides.check_plugin`) fails closed on a bare npm import
(the node has no package root there, so dsh would fail the install), a dynamic
import, `require`, a process spawn, and a second default export. Each plugin
declares capabilities from a closed set (`fs:read`, `fs:write`, `fs:spool`,
`net:fetch`, `none`); anything else refuses the bundle.

### Built-in fallback

The host ships its own copy of the same bytes at
`agent/src/agent/dsh_defaults/`, byte-identical to the module's `overrides/` as
of todo 4598. The worker falls back to it — logging `dsh_overrides_invalid` or
a debug line — when the module is absent, disabled, unreachable, or returns an
invalid bundle. A launch never fails on defaults alone, so the two repositories
can be deployed in either order, and the built-in copy is a rollback floor, not
a second source of truth.

## Maintainer-bound limitation

The launch-time read is **maintainer-bound**. The worker cannot use the
API-hosted `GET /api/module/agent/overrides` document: its Lambda carries only
the storage and agent layers, and the sync `published_module_json` call cannot
run on the dispatch event loop. `agent.dsh_module_bundle` therefore reads the
active version's immutable `api.zip` straight from the shared bucket: it
resolves the owner's `agent` module row, verifies `api_sha256`, lifts only
`overrides/*`, and never imports or executes module code. It applies the same
maintainer gate, so only the configured maintainer's launches can ever render
module bytes.

- The deployment sets `Y_AGENT_MODULE_MAINTAINER_USER_ID` (public string
  `user_id`, resolved to the internal id at call time).
- Any other owner — including on a node where that variable is unset — gets the
  built-in defaults. That is the plan's D8 fallback and the ordinary path, not
  an error: the transport returns `None` and the worker launches on defaults.
- The module's `GET /api/module/agent/overrides` route is still a v23
  `published_module_json` surface, maintainer-bound there as well. Module
  `dispatch: authenticated` makes the *route* reachable by any admitted
  caller, but the host JSON capability adds the maintainer gate on top, so
  `authenticated` alone does not let a non-maintainer launch render module
  bytes. Whether a non-maintainer owner should eventually receive module bytes
  is an open product question, recorded here rather than decided.

In practice this is single-operator software: the maintainer is the account
that publishes, so the limitation costs nothing today and is written down so a
future multi-user deployment is not surprised.

## Contract

The `agent` module requires **backend contract v43**, which adds the pure
`dsh_patch_render(manifest, params)` and `dsh_patch_validate(manifest)`
capabilities (no `user_id`, no request owner, no session — the bundle is not
owner data). `y agent overrides list|check` validates locally, so a candidate
can be checked from a worktree before it is published.

## Deployment order

1. Deploy the v43 host (worker + agent layer) with `dsh_defaults/` included.
2. Land and publish the `agent` module (`y module publish agent`).

Either order is safe: a module published first is ignored by a pre-v43 host,
and a v43 host without the module renders its built-in defaults.

## Acceptance (todo 4598)

- The module's published override document (the active version's `api.zip`
  `overrides/*`, equal to the module API's `GET /overrides` payload) is
  accepted by the worker's bundle path (not silently defaulted) and renders
  **byte-identical** to the built-in defaults for every route combination.
- A non-maintainer owner falls back cleanly to the built-in defaults without
  raising.
- An invalid bundle (route override, bare-npm plugin import, garbage
  transport) falls back rather than failing the launch.
- The built-in `dsh_defaults/` copy ships inside the agent layer.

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
