---
title: Module System
type: prd
project: y-agent
feature: module-system
status: active
---

# Module System

## Motivation

A domain feature in y-agent had no unit: its derived logic, API routes, CLI commands, scheduled work and UI lived as a spray of files across five packages sharing only a name prefix. The sharp edge was deploy latency. The VM's CLI is an editable checkout and the UI is publishable as data, but the API Lambda needed a full `sam build && sam deploy` (minutes per iteration) for a change scoped to one domain. Todo 3018 showed the split: a new response field appeared in `y finance investment-returns` immediately but not in the finance artifact until the whole backend redeployed. Schema was already out of band (hand-written SQL), yet the ORM model and repositories over it were deploy-gated. All-or-nothing deploys also gave no per-domain version history and no rollback narrower than the entire backend.

## Decisions

### Ownership and fast loop

- A module is a user-owned, versioned unit that contains one domain's data model, API routes, CLI commands, business logic and UI in one directory, published as data and loaded at runtime without deploying the app.
- A module owns its ORM entities, repositories, schema knowledge and migration SQL. The host contributes only shared infrastructure: one database session with transaction management, the resolved authenticated user, VM command execution, auth, dependencies and worker runtimes. The Python kernel a module imports is small and stable.
- One table has exactly one owner. Module tables may reference host kernel tables (for example the owning user); a module may not read or foreign-key another module's tables; host code may not read module tables. Shared data moves to a `common` module, vendored into each consumer bundle at publish time rather than resolved at runtime. Anything a module needs from another domain's behavior goes through that module's published HTTP routes or CLI.
- CLI always reads local source and is deliberately unversioned; scheduled jobs inherit this asymmetry. API and UI halves publish as one immutable version with a single active pointer; backend and frontend activate and roll back together so skew is structurally impossible. Rollback and activate are pointer moves and never touch data. Delete removes the module and its versions but leaves source and tables alone; disable removes exposure while keeping history.
- `y ui` is absorbed into `y module` as a hard cut with no alias; a UI-only artifact is a module with only a UI part. The browser loader, hash verification, error boundaries, externals and `@y/host` surface carry over.
- Loading is lazy per module route and cached by bundle content hash, so an unchanged rebuild or a rollback to an already-loaded version is free; a cold first load is accepted. The API process prewarms only the maintainer's active chat module, fail-open, stopping after 1.5s of warmup. CLI registration is lazy per slug, so discovery adds nothing to every `y` invocation and one bad module breaks only its own command group.
- Failure isolation is a requirement: fetch failure, hash mismatch, import error and host-version incompatibility return distinct errors; a bad module affects only its own routes and cannot crash a cold start. Recovery is rollback, never restoring repo code or auto-rollback.
- A module has no worker half. Its scheduled work is one of its own CLI commands triggered by a host routine row on the owner's VM; worker-Lambda module execution was rejected. Routine rows are host data created by hand and survive publish, rollback and delete.

### Trust, exposure and authentication

- Because module Python runs in-process under the shared API database and AWS role, the boundary is authorship and integrity, not containment. Publishing is restricted to one explicitly configured trusted maintainer account (resolved by public user id), fails closed when unset, and other accounts are refused at publish. Content hash is verified before import and versions are an immutable audit trail. If multi-author or multi-tenant backend modules are ever needed, the answer is separate database roles per module, not tighter Python.
- Per-version exposure widens the caller, never the owner. `dispatch_scope` is immutable per version, defaults to `maintainer`, and may be published as `authenticated` for general-account modules; the host still resolves and loads the maintainer's active version and binds the caller for data scoping.
- Base set for admitted non-maintainers: `chat`, `module`, `todo`, `note`, `file`, `tag`, `bot`, `voice`. Their active versions use `authenticated` dispatch; other modules including `calendar`, `reminder`, `dev`, `im` stay maintainer-only. The maintainer sees the full catalog. The bot balances endpoint currently exposes the maintainer's balances to any admitted caller, accepted only for the current two accounts; restrict it before admitting anyone else.
- Module routes require authentication; the public-route allowlist stays host-owned and publishing can never widen the public surface. There is no anonymous module delivery or anonymous backend dispatch; the retired `ui_public` field is inert (todo 3739).
- `ui_surfaces` records host-slot claims (`panel`, `detail`, `shell`, default `panel`), not an export manifest. Only `shell` is resolved before bundle fetch and at most one module claims it (lowest slug tie-break); `panel` and `detail` are still introspected, and a detail-only bundle is allowed. The browser contract is versioned separately and additively; a module declares a minimum host version and refuses to mount on an older host.
- Activity-bar presence is a personal navigation choice, not a module property: pins are opt-in since todo 3869, owned per user by the host; `module` is always on the rail, unpinned modules stay openable, and the legacy hidden-list row is left unread for rollback.
- Opening a module from the Modules list reuses a workspace tab or sidebar per catalog state; disabled or unpublished modules fall back to version history. Link and todo detail records open as per-record workspace tabs (todos 4774 / 4816) over the file/link preview-pin mechanism; the aggregate link tab is the list. RSS is merged into `link` and disabled, not deleted, so the old version stays rollback-reachable (todo 4797). Link download tasks are host-owned additive tables with manual migration (todos 4807 / 4830).

### Data, migration and contracts

- Migrations are hand-applied by the owner. There is no migration runner and no DDL at publish or activation time; loading a bundle never touches schema. Publish-time preflight refuses a publish when module models reference tables or columns the live database lacks, with no revision table. There is deliberately no runtime schema check.
- Destructive migration is a discipline: migrations stay expand-only while any older version is rollback-reachable. Rollback restores code, never data; delete leaves tables in place.
- The backend and browser contract versions are independent. Every later addition to the host surface is a version bump; the authoritative capability list per version is in code. A host below a module's declared floor refuses that bundle with an explicit message. Additive host capabilities are a few named, owner-bound functions, never a generic table or SQL accessor. Deploy the host before publishing a module that requires a newer floor, and roll the module back before lowering the host below it.
- The composer reference picker (todo 5011) adds a host reference surface: `GET /api/reference/types` lists the ten host taggable entity types plus enabled module `tag_carriers`, `GET /api/reference/search?entity_type&q&limit` returns `{items: [{id, title}], total}` (at most 6 items), `GET /api/reference/exists?entity_type&id` returns `{exists}` (for notes it accepts a note id, a live note `content_key`, or an existing file under a filesystem-backed note root or a live note directory), and `GET /api/reference/note-path?note_id` resolves a note id or `content_key` path to its `content_key` for note navigation. Module carrier types are searched over the published-module route `POST /tag-carriers/<type>/search` with body `{query, limit}` and response `{items: [{id, title}]}`; any module failure degrades to an empty result. Existence verification reuses the existing `POST /tag-carriers/<type>/resolve` route. The backend contract version is 60 for this module route contract; the chat module and carrier modules that implement search declare `min_backend_version: 60`, so the host is deployed first. The browser contract is 47 for the shared entity-reference rendering (`remarkEntityReferences`, entity href parsing, and `onOpenEntity` / `verifyEntity` capabilities on the chat presenter and turn list).
- The host CSS class contract (`.y-check`, `.y-field`, reading-column and TOC-gutter classes, theme tokens) is append-only: names must not be renamed while older module versions are rollback-reachable.
- Documentation ownership: y-agent documents the host (architecture, module-system contract and precedents, host-retained tables/routes/render leaves, contract versions it ships); the standalone y-module repository documents each module instance and its rollback hazards. Active versions and bundle hashes are queryable and never restated in prose; known-bad version ranges remain in each module README. Public docs are a user surface, not an authority, and never link into the private y-module repository.

### Module kinds and precedents

- Finance is the reference full-stack module: it owns tables, ORM, repositories, derived logic, API routes, CLI and UI; built-ins were deleted with no fallback. The domain-versus-infrastructure boundary keeps auth, sessions, VM execution and dependencies in the host.
- Bot is the deliberate host-kernel-table exception: state read on worker hot paths (`bot_config` and routing state) stays host-owned because modules have no worker half; the module is a control plane over a narrow versioned capability and owns management surfaces.
- Chat is a control-plane module over the runtime kernel: the host keeps the chat table, worker, Telegram path and conversational routes, plus the shared message/turn presenter and megabyte render leaves. The module owns centre-shell orchestration. `y chat` stays a hybrid group: dispatch, stop, attach and import stay built-in so a bad module edit cannot break recovery; browse falls through to the module CLI.
- File is a control-plane module over VM infrastructure with no module tables; the host keeps credentials, execution, owner enforcement and the note rename guard. Note and Tag are control-plane/presentation modules over shared host state; Monitor is a presentation/query module over host-owned API telemetry with host capture, maintenance and bounded retention. Disabling any of them removes only the presentation/control plane, not the host state.
- Retry-later contract (todo 3794): a route too slow for one request answers within about 1s and lets the client fetch the real result; the two accepted shapes are a 503 not-ready with `Retry-After` or a 200 stale body the client refreshes on purpose. The client stops at a 120s cap and falls back to 2s when the header or body is missing. This is not a host async-invoke capability, and no host keeps fetching after the response.
- Tenant skill set: all nodes use the fixed base `/Users/roy/luohy15`. The maintainer publishes one self-contained kernel tree to `.agents/`; the runtime user owns `.agents-user/` (node-local, outside publish); `.agents-view/` is the composed view with user-zone instructions first, then the overlay marker, then the kernel verbatim, user rules winning on conflict. Kernel skill names are reserved and a user-name collision is an error. Namespace selection is retired (todos 4836 / 4858); there is no per-node selection. Upgrades are user-requested and maintainer-executed, never automatic; install swaps only the kernel tree, preserves the user zone, refuses a same-version tree with a different digest, and is a no-op for an identical tree. The tenant node's local version surface validates the installed kernel against its manifest and the composed zones; the kernel version line comes from the node's `VERSION` runtime read, never from repo docs or code.

## Out of Scope

- Module Python in the worker Lambda; a module's scheduled work is a CLI command.
- Automatic migration runners, DDL at publish or activation, runtime schema checks, down-migrations or data rollback.
- Schedules declared in the module manifest; routine rows are created by hand.
- A runtime module dependency graph; `common` is vendored at build time.
- Cross-module table access, `common` holding cross-schema queries, or mechanical enforcement (no per-module database role or import hook).
- Adding Python dependencies without a deploy; publishing or versioning the CLI half.
- Sandboxed execution of untrusted third-party modules, sharing modules between users, a marketplace.
- Unauthenticated module routes or anonymous dispatch; automatic rollback on failure.
- Changing the browser runtime contract's ownership (loader, hash verification and error boundaries stay with [ui-dynamic-artifacts](ui-dynamic-artifacts.md)).
- A compatibility shim for old finance URLs or `y ui`.
