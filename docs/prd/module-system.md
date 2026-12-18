---
title: Module System
type: prd
project: y-agent
feature: module-system
status: active
---

# Module System

## Problem Statement

A domain feature in y-agent is not a thing. It is a spray of files across five
packages that happen to share a name prefix: derived logic in `storage`, a
controller in `api`, a command group in `cli`, a scheduled writer in `worker`,
and a `.tsx` on the VM. Nothing in the system knows those files belong together,
so "finance" exists only as a convention in the reader's head.

That is the structural problem. The immediate one is speed, and it has a sharp
edge that is easy to miss: **three of those five surfaces are already hot, and
one is not.**

The VM's `y` is an editable install pointing straight at the working checkout,
so editing derived logic or a CLI command takes effect on the next invocation
with no deploy at all. The UI has been publishable as data since the dynamic
artifact system shipped, so a panel change is `y ui publish` and a page reload.
The API Lambda is the holdout. It is the one surface that requires
`sam build && sam deploy`, minutes per iteration, redeploying the entire
application to change one function.

Todo 3018 is the case in point. Adding a `realized_trades` array to the
investment-returns response made it visible in `y finance investment-returns`
immediately, and invisible in the finance artifact until the whole backend was
redeployed. The artifact and the CLI read the same logic; only one of them had
to wait for AWS.

So the user is paying a full-application deploy cycle for changes that are
scoped to one domain, touch no infrastructure, add no dependencies, and are
already running locally. And because the deploy is all-or-nothing, there is no
per-domain version history, no rollback narrower than the whole backend, and no
answer to "what changed in finance last week" other than reading the git log.

The data layer is where this bites hardest, and it is worth being precise about
why. Schema changes are *already* out of band: migrations are hand-written SQL in
a gitignored directory, applied with psql, never gated on a deploy. What is gated
on a deploy is the ORM model of that schema, and the repository holding the
queries. So adding one column to a finance table costs a psql run the user
controls, plus a full backend redeploy for the two files that describe the column
they just added. A domain's data model is the part of it most likely to change
alongside its logic, and it was the part furthest from the fast loop.

## Solution

A **module** is a user-owned, versioned unit that contains everything for one
domain: its data model, its API routes, its CLI commands, its business logic, and
its UI. It lives in one directory on the user's VM, publishes as data, and loads
at runtime without deploying the application.

"Everything" is meant literally, down to the database. A module owns its ORM
entities, its repositories, its knowledge of its own schema, and the migration
SQL that shapes it. The host contributes a database connection and transaction
management, and nothing else about data. A domain's tables, the models over
them, and the queries against them live in one directory with one owner, instead
of being split across a repo that deploys slowly and a module that publishes
fast.

The authoring loop is a directory and a command. Module source lives at
`code/y-module/<slug>/`, a fixed path (`/Users/roy/luohy15/code/y-module`)
independent of `Y_AGENT_HOME`. The CLI picks up the module's commands directly
from that directory, so `y finance investment-returns` reflects an edit the
instant it is saved, with no publish step at all. When the change is good,
`y module publish finance` builds the Python and the TSX, uploads both as
content-hashed bundles, records one immutable version spanning both, and moves
one pointer. The next API request loads the new code and the next page load
renders the new UI. Nothing is deployed.

On the API side, the module is loaded in-process. The host declares a single
catch-all route, `/api/module/{slug}/{path:path}`; a request to it resolves the
module's active version, fetches the bundle, verifies its sha256, imports it,
and forwards the request into a per-version sub-application built from an
ordinary FastAPI `APIRouter` that the module supplies. The module reads
PostgreSQL directly, through its own repositories over a host-provided session,
so nothing about the data path changes: no SSH hop, no proxy, no latency
regression.

Backend and frontend advance and roll back **together**. One `module_version`
row records both bundles, so publish skew, shipping a UI that expects a field
the API does not serve yet, is structurally impossible rather than a rule
someone remembers. `y module rollback finance` restores a known-good pair.

This absorbs the dynamic UI artifact system rather than sitting beside it.
`y ui` becomes `y module`; an artifact with no backend is simply a module with
only a UI part. One concept, one command, one version line.

## User Stories

### Module identity and layout

1. As a user, I want everything for one domain in one directory on my VM, so
   that "the finance code" is a place rather than a naming convention.
2. As a user, I want a module to declare which parts it has (API, CLI, UI), so
   that a UI-only module and a full-stack module are the same kind of thing with
   different parts filled in.
3. As a user, I want module source to be plain files editable with ordinary
   tools, so that agents write it with normal file tooling and the web editor
   opens it with syntax highlighting.
4. As a user, I want `y module create <slug>` to scaffold a working module, so
   that I do not have to remember the contract from scratch.
5. As a user, I want a module owned by a user, so that my personal domains are
   mine and do not appear for other users.

### The fast loop

6. As a user, I want a saved edit to a module's CLI or logic to take effect on
   the next `y` invocation with no publish, so that development stays at
   filesystem speed.
7. As a user, I want `y module publish <slug>` to build, upload, version, and
   activate in one command, so that promoting a change is a single step.
8. As a user, I want a publish to take seconds rather than a deploy cycle, so
   that the core promise of the feature holds.
9. As a user, I want a build or import error to fail the publish and leave the
   active version untouched, so that a typo can never take down a working module.
10. As a user, I want to iterate against the CLI and then publish the exact
    source I tested, so that the fast loop and the deployed artifact cannot
    diverge.

### Module-owned data

11. As a module author, I want my module to define its own ORM entities, so that a
    domain's tables are described where the domain lives rather than in a package
    that deploys on a different clock.
12. As a module author, I want my module to own its repositories and write its own
    queries, so that a new query shape is a module edit rather than a host change
    and a deploy.
13. As a module author, I want my module's entities registered in their own
    metadata rather than the host's, so that two versions of one module can be
    resident in the same process without colliding.
14. As a module author, I want the host to give me a database session with
    transaction handling, so that I get connection pooling and commit/rollback
    semantics without owning connection management.
15. As a module author, I want my migration SQL to live in my module directory, so
    that the DDL, the models over it, and the queries against it are one unit with
    one history.
16. As a user, I want migrations applied only by me, by hand, so that publishing
    code can never reshape my database as a side effect.
17. As a user, I want `y module schema-sql <slug>` to print DDL derived from the
    module's models, so that writing the migration for a new table is mechanical
    rather than transcription.
18. As a user, I want a publish to be refused when the module's models reference
    tables or columns the database does not have, so that forgetting to run the
    migration fails at publish rather than on a user's request.
19. As a user, I want a module's tables to be unaffected by host database
    initialization, so that host deploys never create, alter, or reason about
    module schema.

### API routes

20. As a module author, I want to declare routes with an ordinary FastAPI
    `APIRouter`, so that authoring a module handler is the same work as writing a
    built-in controller.
21. As a module author, I want `Query` validation, path parameters, and
    `HTTPException` to work normally, so that migrating an existing controller is
    close to a file move.
22. As a module author, I want the authenticated user resolved by the host before
    my handler runs, so that I never handle tokens.
23. As a user, I want module routes reachable at a predictable path derived from
    the slug, so that the UI knows where to call without extra configuration.
24. As a user, I want module code loaded only when one of its routes is actually
    requested, so that a module I never call costs nothing.
25. As a user, I want a loaded version cached for the life of the container, so
    that repeated requests do not refetch and re-import code.
26. As a user, I want a version switch to take effect without restarting
    anything, so that publishing is the only step.

### CLI commands

27. As a user, I want a module's commands to appear under `y <slug>`, so that a
    module-owned command is invoked exactly like a built-in one.
28. As a user, I want module commands discovered from the modules directory
    automatically, so that adding a module does not mean editing the CLI's
    command registry.
29. As a user, I want a module's code imported only when one of its commands is
    actually invoked, so that module discovery does not slow down every `y`
    invocation on the agent hot path.
30. As a user, I want a module whose CLI fails to import to break only its own
    command group, so that one bad module does not make `y` unusable.
31. As a user, I want the CLI to read local source rather than the published
    bundle, so that I can test a change before promoting it.

### Background jobs

32. As a user, I want a module's scheduled work to be one of its own CLI commands,
    so that a background job is written, run, and debugged exactly like anything
    else in the module.
33. As a user, I want a routine that runs a command directly instead of firing an
    agent session, so that a deterministic data sync costs no model call and
    produces no conversation.
34. As a user, I want a scheduled module command to run on my VM against local
    source, so that changing what a job does needs no publish.
35. As a user, I want modules to have no worker-side code, so that module Python
    runs in exactly one runtime and I never debug a bundle loaded inside a
    background Lambda.

### The host surface

36. As a module author, I want a small, explicit set of host capabilities —
    session and transaction management, the resolved authenticated user, VM
    command execution — so that the surface I depend on is one I can hold in my
    head.
37. As a module author, I want the host surface versioned with a stated stability
    obligation, so that a published module keeps working after the host
    redeploys.
38. As a user, I want a module built against a newer host surface than the running
    API to refuse to load with a clear message, so that version skew surfaces as
    an explicit error rather than a confusing runtime failure.
39. ~~As a module author, I want the browser-side contract to stay exactly as it is
    today, so that migrating an existing artifact into a module changes its
    address, not its code.~~ Superseded (todo 3042): the contract held unchanged
    through the finance, bot, calendar, todo, and module migrations, but chat
    needed a third UI slot and host-owned render leaves, so `@y/host` went v4 → v5
    and gained a `shell` surface. See *The `shell` surface and the renderer seam*.

### Cross-module boundaries

40. As a module author, I want to reference host kernel tables such as the owning
    user, so that module rows belong to a user the same way host rows do.
41. As a user, I want no module to read another module's tables, so that a module
    can change its own schema without breaking code it cannot see.
42. As a user, I want a table needed by more than one module to live in a `common`
    module, so that shared data still has exactly one owner and stays as
    hot-loadable as everything else.
43. As a module author, I want `common`'s code copied into my bundle at publish
    time, so that my version stays self-contained bytes and a rollback restores
    the shared code I was built against.
44. As a user, I want one module to reach another only through its published HTTP
    routes or CLI, so that the contract between domains is the interface rather
    than the storage layout.

### Atomic versioning and rollback

45. As a user, I want one version to span a module's API and UI, so that "the
    version of finance" is a single unambiguous thing.
46. As a user, I want backend and frontend to activate together, so that a UI can
    never go live expecting a response field the API does not serve yet.
47. As a user, I want every publish to create an immutable version, so that
    history is a real record and not overwritten state.
48. As a user, I want the active version to be a single pointer, so that what is
    live is unambiguous.
49. As a user, I want `y module rollback <slug>` to restore the previous version
    of both halves, so that recovery is one command and cannot leave a mismatched
    pair.
50. As a user, I want rollback to require no rebuild, so that it still works when
    the source is mid-edit or the build is broken.
51. As a user, I want to activate any historical version by number, so that I can
    move to a known-good build, not only the immediately previous one.
52. As a user, I want rollback to restore code without touching my database, so
    that recovery is never a data-loss decision.
53. As a user, I want `y module list` to show my modules, their parts, and their
    active version, so that I can see what is installed at a glance.
54. As a user, I want `y module versions <slug>` to show history with the active
    version marked and each version's description, so that I can correlate a
    version with the change that produced it.
55. As a user, I want to disable a module without deleting it, so that I can turn
    a domain off while keeping its history.
56. As a user, I want `y module delete <slug>` to remove the module and its
    versions while leaving my authoring source and my tables alone, so that
    deleting deployed state never destroys data or working files.

### Safety and failure isolation

57. As a user, I want a module that fails to load to return an error only on its
    own routes, so that a bad publish never takes down unrelated endpoints.
58. As a user, I want fetch failure, hash mismatch, import error, and host-version
    incompatibility to produce distinct messages, so that I can tell a storage
    problem from a code problem.
59. As a user, I want the API to verify a bundle's content hash before importing
    it, so that tampered or corrupted bytes never execute.
60. As a user, I want a module handler that raises to produce an ordinary error
    response confined to that request, so that one bad endpoint does not affect
    the rest of the module.
61. As a user, I want only my authenticated session to be able to publish, so that
    the publish path is not an open code-execution endpoint.
62. As a user, I want module routes to require authentication like every other
    non-public route, so that publishing a module cannot widen the API's public
    surface.
63. As a user, I want a module load failure never to crash a cold start, so that
    an unrelated request is never punished for a broken module.

### Unifying `y ui` into `y module`

64. As a user, I want one command for publishable units, so that I never have to
    ask whether something is a "UI artifact" or a "module".
65. As a user, I want existing UI-only artifacts to keep working as UI-only
    modules, so that the unification is a rename rather than a rewrite.
66. As a user, I want the browser loader, hash verification, error boundaries, and
    `@y/host` contract to carry over untouched, so that the unification does not
    put five shipped panels at risk.
67. As a user, I want existing artifact sources relocated into module directories,
    so that "everything for a domain in one place" is true rather than aspirational.
68. As a user, I want the rename to be a hard cut with no `y ui` alias, so that
    there is one name for one concept.

### Finance as the reference module

69. As a user, I want finance's tables, entities, repositories, derived logic, API
    routes, CLI commands, and UI to live in one module, so that the concept is
    proven end to end on the domain that motivated it.
70. As a user, I want a change like todo 3018's realized-trade list to reach the
    web UI without a backend deploy, so that the problem that started this is
    actually solved.
71. As a user, I want a new finance column to cost one hand-run migration and one
    publish, so that extending the data model is no longer a deploy.
72. As a user, I want finance to behave exactly as before after migration, so that
    the change is invisible in daily use.
73. As a user, I want the built-in finance controller, CLI group, services,
    repositories, and entities deleted rather than kept as a fallback, so that
    there is one implementation and no ambiguity about which one is live.
74. As a user, I want finance Refresh to move with the finance module while
    host-owned auth, session management, and VM execution remain stable, so that
    the domain boundary is complete without pulling infrastructure into
    publishable code.
75. As a user, I want the dead worker finance sync deleted rather than migrated, so
    that the reference module carries no code that was already unreachable.

## Implementation Decisions

### Execution model: in-process dynamic import in the API

Module Python is fetched, verified, and imported **inside the API process**. It
reads PostgreSQL directly, through its own repositories over a host-provided
session, on the same connection pool the built-in controllers use today.

Two alternatives were considered and rejected:

- **Proxy module endpoints to the VM over SSH**, running `y <slug> ... --json`
  and returning the output. Instantly hot, since the VM is an editable checkout,
  and there is precedent in the existing finance refresh path. Rejected because
  it reverts a settled decision: plan-2184 deliberately moved finance *off*
  per-request SSH onto normalized DB tables read directly from the API, and this
  would reintroduce EC2 wake latency and a hard availability dependency on the
  instance for every read.
- **Skip hot-loading and make deploys fast**, replacing `sam build && sam deploy`
  with a prebuilt-zip `update-function-code`. Roughly ten seconds instead of
  minutes, with almost no new architecture. Rejected because it addresses only
  the latency symptom: no module boundary, no per-domain version history, no
  rollback narrower than the entire backend, and a finance one-liner still
  redeploys the whole API.

The security framing is inherited from the dynamic UI artifact system but must be
stated *tightened* for backend code: because a loaded API half executes
in-process under the shared API database/AWS role, the runtime boundary is
authorship and integrity, **not** containment. In v1 that is an explicit
trusted-principal rule, not just ownership scoping: **publish is restricted to a
single, explicitly configured trusted maintainer account** (resolved by its
public `user_id`, never a synthetic "default" user created as a bootstrap row).
The API is multi-user and invite-gated, so mere authentication is deliberately
*not* the boundary for authorship — metadata ownership (one account cannot
repoint another's module) does not prevent uploaded Python from querying every
tenant's rows, reading secrets, or using the Lambda role, so any account other
than the configured maintainer is refused at publish (403), and the check fails
closed when no maintainer is configured. **Who may invoke that maintainer-authored
code is a separate, per-version question**, opened by todo 3042 and answered by
`dispatch_scope` (see *Per-version exposure*): a version published as
`authenticated` is dispatchable by any logged-in account, still resolved and
loaded as the maintainer's, still with the caller's identity bound for data
scoping. That widens the caller set, never the author set, which is why it does
not reopen the containment argument; `maintainer` stays the default, so a module
is exposed only by an explicit, immutable, per-version choice. If multi-user backend modules are ever required, in-process
execution under one DB/AWS identity cannot provide that isolation; it needs a
larger design (for example separate database roles per module). Remaining
controls within the trusted principal are content hash verification before
import and an immutable version audit trail.

Module-owned repositories widen what a loaded bundle can *reach* — a session is a
session, so a module can query any table in the database, including one holding
credentials, and could issue DDL if the role permits it. This is worth stating
plainly, and it changes nothing about the threat model: code running in-process
under the composing-repositories design could already reach the same data by
other means, and the API's database role is not per-module. The mitigations are
the ones above, plus keeping the cross-module rules a review obligation. If
modules ever accept code from other authors, this is the paragraph that must be
revisited first, and the answer would be separate database roles per module
rather than tighter Python.

### Route surface: per-version sub-app behind one catch-all

The host declares exactly one route for all modules:

```
/api/module/{slug}/{path:path}
```

The handler resolves the slug's active version, obtains the loaded module
(cached by bundle sha256), and forwards the request into a **per-version
sub-application** constructed from the `APIRouter` the module exports, with the
`/api/module/<slug>` prefix stripped.

Two alternatives were rejected:

- **A generic action-dispatch endpoint** (`{action: handler}` dict, hand-parsed
  params). Simple, but it discards `Query` validation, path parameters, and
  response typing, making module handlers materially worse to write than the
  built-in controllers they replace.
- **Mounting the module's router into the live app.** This would preserve
  `/api/finance/*` URLs, but FastAPI has no supported way to *remove* routes, so
  a version switch inside a warm container leaves stale routes behind and the
  route table becomes per-container mutable state. This is the standard failure
  mode of dynamic backend loading and is avoided entirely.

Constructing a new sub-app per version is cheap and disposable: switching
versions means building a new object and dropping the old one, which is ordinary
garbage collection rather than surgery on a running router.

**URLs move**, with no compatibility shim: `/api/finance/investment-returns`
becomes `/api/module/finance/investment-returns`. This is safe by construction
because the only consumer is the finance UI, which lives in the same atomic
version and therefore moves in lockstep. The CLI is unaffected either way, since
it imports logic directly and never calls the API.

`AuthMiddleware` runs before the catch-all, so `request.state.user_id` is
populated exactly as it is today. **Modules cannot serve unauthenticated
routes**: the public-route allowlist is host-owned, and publishing a module must
never be able to widen the API's public surface. *Which* authenticated users a
module answers is a per-version property; see the next section.

### Per-version exposure: dispatch scope, claimed surfaces, public UI

Modules began as a single-user feature: every module row is owner-scoped, and the
dispatcher answered only the maintainer account. That is right for a maintenance
console like bot management and wrong for a domain every account uses. Todo 3042
hit it head-on — 124 live users, 114 with at least one chat — where a
maintainer-only chat module would have left 113 accounts with no Chats panel and a
403 on the list route.

The resolution is to make exposure **a property of a published version**, not a
global switch. Three columns live on `module_version`, set from `module.json` at
publish time and immutable afterwards, so a rollback restores the exposure the
code was written for and a republish must re-state it:

| Column | Values | Meaning |
|---|---|---|
| `dispatch_scope` | `maintainer` (default) / `authenticated` | Who may reach `/api/module/<slug>/*` and see the module in `GET /api/module/list`. |
| `ui_surfaces` | comma list drawn from `panel` / `detail` / `shell` (default `panel`) | Which host slots this version **claims**. |
| `ui_public` | boolean (default `false`) | Retired and inert (todo 3739): no longer written, never read. The column stays to avoid a migration. |

**`dispatch_scope` widens the caller, never the owner.** The dispatcher still
resolves and loads the *maintainer's* active version — one owner, one code
pointer, one loader cache keyed on the bundle hash — and then binds the
**caller** as the request owner, so a module's data access stays scoped to
whoever made the request. A non-maintainer's `GET /api/module/list` returns only
enabled modules whose active version is `authenticated`, projected down to the
fields the browser loader needs (`version_id`, `version_no`, `ui_sha256`,
`min_host_version`, `ui_surfaces`, label, icon) — never storage keys, the API
hash, or the source digest. Two alternatives were rejected: widening the gate
globally, which would have exposed maintenance modules like bot management to
every account, and keeping the host built-ins as a non-maintainer fallback, which
means two implementations and no DRY win. The consequence worth stating: a
module's maintainer-only guarantee is no longer a global property of the system,
it is whatever its **active version** declared. Bot's stays true because every bot
version publishes the `maintainer` default; a republish that adds
`"dispatch": "authenticated"` to `module.json` widens that module and nothing else
warns, and a rollback restores the scope the older version was published with.

**`ui_surfaces` records what a version claims, not what it has.** Only `shell` is
enforced from the column: the host picks the shell claimant from module metadata
*before* fetching any bundle, because the slot has to be decided while the
conversation is mounting. `panel` and `detail` are still introspected from the
loaded bundle's exports. Browser contract v33 requires at least one of `panel`
or `detail`; a shell-only bundle is rejected. A version claiming `detail`
without `panel` opens its centre tab from a pinned rail icon, and a saved sidebar
selection for it falls back to Todo. Missing claims retain the legacy panel
behavior. Treat the column as claims on host slots, not as a manifest of exports.

### Base module set for admitted users

Base set: `chat`, `module`, `todo`, `note`, `file`, `tag`, `bot`, `voice`.

An admitted non-maintainer sees exactly these eight enabled modules in the catalog.
Their active versions use `authenticated` dispatch; data access remains scoped
to the caller except for the balance endpoint below. Other modules, including
`calendar`, `reminder`, `dev`, and `im`, remain maintainer-only. The maintainer
still sees the full catalog.

`voice` is in the base set because the shared gateway voice path (todo 4484)
transcribes an inbound WeChat or Telegram voice note as the sending peer's own
user. Every take row, chunk upload, audio read and delete is owner-scoped to
that caller; the host `voice_store` accepts any admitted owner but derives the
object prefix from the request owner, so one peer can never resolve another
peer's key. `voice_take` is a module entity and is outside the host tenant
field-encryption registry (`storage/crypto/fields.py`), so its transcript text
is not envelope-encrypted; the audio bytes still seal in `voice_store` when the
owner is encryption-active.

Bot configurations belong to the caller, but `GET /api/module/bot/balances`
uses the process environment and shows the maintainer's balances to any admitted
caller. This exposure is accepted only for the current two accounts. Restrict
the endpoint to the maintainer before admitting anyone else.

Modules is always on the activity bar. Users can open base modules from its list
without pinning them or pin them individually; no pins are seeded. Module detail
tells non-maintainers that version history is maintainer-only rather than asking
them to retry. Catalog access does not provision a bot for new chats or a default
execution node for Notes and Files; a chat-only node cannot run file commands.

To change the set, update this list and the affected slugs' `dispatch` values in
`module.json`. Push the manifests to canonical `y-module` main, publish each
changed slug with `y module publish <slug>`, then verify that an admitted
non-maintainer's `GET /api/module/list?enabled_only=true` returns exactly the
revised set. There is no separate host allowlist.

### Tenant skill set for an admitted node

All nodes, including tenant/non-`roy` runtimes, use the fixed base
`/Users/roy/luohy15`: the maintainer publishes the **kernel** to
`/Users/roy/luohy15/.agents/`; the runtime user owns the **user zone** at
`/Users/roy/luohy15/.agents-user/`; the runtime view is
`/Users/roy/luohy15/.agents-view/` and sync metadata is
`/Users/roy/luohy15/.agents-sync/`. Install and compose create missing
directories automatically. Catalog access grants no kernel edit rights;
namespace selection is retired (todos 4836 / 4858).

**Kernel tree.** The kernel is one self-contained tree: `global-instructions.md`,
`references/`, `skills/`, `bin/`, a date `VERSION` (`YYYY.MM.DD`; same-day
reissue `YYYY.MM.DD.N`), an English `CHANGELOG.md` whose first `##` heading
carries the same version, and a `KERNEL.sha256` manifest. The maintainer edits
kernel sources in y-history and publishes upgrades. `y skills check` validates
the tree (entrypoint, version/changelog match, leak scan from `--denylist`
defaulting to `/Users/roy/luohy15/.agents-user/private-denylist.txt`, reference
closure, no symlinks or cache files, skipping dot-prefixed cache entries) and
`y skills publish` builds the deterministic
archive. Publish is dry-run by default and defaults to node `mac`; `--node`,
`--host`, or `--local-target` selects the delivery, and `--run` uploads the
single kernel archive under `s3:luohy15/.agents-archive/kernel/` and installs it
on every selected target. `--namespace` and `--full-tree` are retired and fail
with a migration error. There is no per-node selection: every target receives
the same kernel tree. Install swaps only `/Users/roy/luohy15/.agents/`, creates
missing base, kernel, metadata, user, and view directories (base/user/view owned
by `SUDO_UID` on root installs, user/view mode 0700, metadata 0755, kernel
owned by the installer/root), normalizes kernel directories to `0755` regardless
of umask (`extract_verified`, the `install_archive` staging root, and
`write_tree` export/`--local-target` output; existing base/user/view directories
keep their modes, and files keep their manifest `0644`/`0755` modes), preserves
`/Users/roy/luohy15/.agents-user/`, refuses a same-version tree with a different
digest (bump `VERSION`), is a no-op for an identical tree, and prints
`old_version -> new_version` with the changed files. The former `namespace`
module, its `/api/module/namespace/*` routes and selection rules are retired;
`migration/4836_drop_namespace.sql` drops the
`namespace_scope` and `namespace_rule` tables by hand. `vm_config.namespace`
remains a nullable legacy display label only.

**User zone and composition.** The runtime user owns
`/Users/roy/luohy15/.agents-user/` (0700)
and may freely edit `global-instructions.md`, `references/`, `skills/<name>/`,
`hooks/` and other node-local files there. This zone is node-local, outside
y-history and publish; backup is the user's choice. `compose-zones` builds the
runtime view at `/Users/roy/luohy15/.agents-view/` (0700, user-owned): its
`AGENTS.md` is the
user-zone `global-instructions.md` first, then the marker
`<!-- user overlay: user rules take precedence; kernel rules follow verbatim -->`,
then the kernel entrypoint verbatim. With no user-zone entrypoint the composed
`AGENTS.md` is the kernel entrypoint byte-for-byte. User rules take precedence
on conflict. The view's `skills/` links skill directories from both zones and
skips dot-prefixed cache entries;
kernel skill names are reserved, and a user-name collision is an error, never a
way to shadow the kernel skill. `compose-zones` creates a missing base, user
zone, or view directory (including parents) while preserving existing zones and
kernel content; a missing kernel stays an error. `compose-zones` also points
`~/.claude/CLAUDE.md` at `<view>/AGENTS.md` and `~/.claude/skills` at
`<view>/skills`; when `~/.codex` exists it points `~/.codex/skills` at the view
skills. Backend-native `~/.claude` and `~/.codex` stay under the runtime user's
home and no legacy home agent links are created. `AGENTS_KERNEL`, `AGENTS_USER`,
`AGENTS_VIEW`, `AGENTS_CLAUDE`, and `AGENTS_CODEX` override the paths for
temporary drills.

**Loading.** The worker keeps `Y_AGENTS_ROOT` as the kernel reference root
(fallback `/Users/roy/luohy15/.agents`) and
resolves a separate combined view root (`_agents_view_root()`, default
`/Users/roy/luohy15/.agents-view`, overridable with `Y_AGENTS_VIEW` or
`AGENTS_VIEW`).
Fresh Codex/pi/agy skill preambles name the absolute
`<view>/skills/<name>/SKILL.md` (never `~`), and dsh sets `DSH_AGENTS_HOME` to
that same view root so its native discovery reads the composed `AGENTS.md` and
both zones' skills. Claude Code reads the `~/.claude` links. Codex reads the
same composed global instructions through `$CODEX_HOME/AGENTS.md`: the
app-server harness's staged private home links `<home>/AGENTS.md` to
`<view>/AGENTS.md`, and the exec fallback, when the chat did not set an
explicit `CODEX_HOME` and is not exam-isolated, stages a private
`/tmp/cc-<chat_id>.codex-home` whose `sessions` links `$HOME/.codex/sessions`
and whose `AGENTS.md` links `<view>/AGENTS.md`, exporting `CODEX_HOME` for the
launch and removing that private home on wrapper exit. Explicit `CODEX_HOME`
(benchmark/exam isolation) and `--ignore-user-config` are unchanged; a failed
`AGENTS.md` link or exec staging logs a warning and the launch continues. The
dsh, claude_code and codex launches also read the node's `<agents_root>/VERSION`
and `CHANGELOG.md` (SFTP, validated with the publisher's `read_version` /
`validate_changelog`) and prepend `[y-agent] Kernel version: <version>` to the
fresh or resumed launch prompt before the language directive and skill
preamble; a missing, malformed or mismatched pair logs a warning and omits the
line. The version is never stored in `AGENTS.md`, repository docs or code:
runtime always reads and validates it on the node. pi and agy are unchanged.
The CLI `--skill` preflight accepts the union of the view, kernel, and
user-zone skill directories, so personal skills are valid and unknown names
are rejected.

**Manager conversation.** Each admitted account, not just the maintainer, has
one manager role: its own root conversation, pinned in the web UI and the DM
target. It dispatches work to leaders rather than participating in their traces
or receiving callbacks as agent turns. To open a fresh manager from chat, run
`y chat --role manager -m "load manager skill" --new`. This releases the old
manager role for that account only. It uses the existing chat API and CLI; no
new permission is needed. A launch from a traced session can still inherit
`Y_TRACE_ID`; the root role is not itself a trace worker.

**Upgrade and drift.** Upgrades are user-requested and maintainer-executed,
never automatic. Dry-run `y skills publish --host <ssh-alias>` to inspect the
kernel summary. `y skills publish --run` uploads the archive to
`s3:luohy15/.agents-archive/kernel/{tree.tar.gz,sha256}` with the publisher's
local rclone (kept for history and manual recovery), then delivers the same
archive over SSH to each target. A small precheck script on the target checks
`.agents.publish-lock` and `.agents-sync/{MANIFEST.sha256,KERNEL.sha256,synced-sha256}`:
an unchanged target prints `unchanged` and exits 0, a changed target exits 3,
and any other non-zero aborts that target. On exit 3 the publisher streams the
archive bytes on stdin to `python3 -I -c <receiver> --receive <digest>`, which
verifies the byte digest and calls `install_archive`. Targets need no rclone
and no S3 credentials; `receiver_source()` and the archive format are unchanged.

`install_archive` atomically replaces only `/Users/roy/luohy15/.agents/`, creates
missing base, kernel, metadata, user, and view directories, and normalizes
kernel directories to `0755` regardless of umask while files keep their manifest
modes (`0644`, or `0755` for executables; never group/world-writable). It does
not run `compose-zones`. After an upgrade, the runtime user runs
`/Users/roy/luohy15/.agents/bin/compose-zones` and then
`/Users/roy/luohy15/.agents/bin/check-zones`. The default install runs as
the runtime user, so the kernel is owned by that user and `check-zones` passes
without extra flags. A root/sudo install is an optional variant: base/user/view
are chowned to `SUDO_UID` when present, the kernel stays root-owned, and
`install_archive` runs under the command-scoped sudoers rule for kernel
installs. At install, remove the runtime user's blanket passwordless sudo. The
root-owned modes prevent ordinary kernel edits. A tenant node has no deployment
overlay file. The user zone survives the swap unchanged.

`/Users/roy/luohy15/.agents/bin/check-zones` verifies the installed kernel against
`KERNEL.sha256` (hashes, modes, owner, no extra files), the `VERSION` and
`CHANGELOG.md` match, the composed entrypoint, view ownership/mode, both zones'
skill links and collisions, and the `~/.claude/CLAUDE.md`, `~/.claude/skills`,
and (when `~/.codex` exists) `~/.codex/skills` view links; it prints `version=`,
`source_digest=`, `changelog=`, and `clean`. When `KERNEL.sha256`,
`COMPOSITION.sha256`, and the sibling `.agents-sync/KERNEL.sha256` are all
absent and `git -C <kernel> ls-files --error-unmatch bin/check-zones` succeeds,
`check-zones` treats the kernel directory as the maintainer's y-history source
tree instead: it applies the publisher's `iter_files` / `compute_source_digest`
rules (skipping dot-prefixed entries, rejecting symlinks, caches, non-regular
files, and reserved manifest names, requiring `global-instructions.md`,
`VERSION`, and `CHANGELOG.md`), validates `VERSION` and `CHANGELOG.md`, checks
owner and no group/world-writable modes without enforcing manifest file modes
(the source tree can contain `0600` reference files), computes the same
`source_digest` as `y skills check`, and still runs the view checks; it adds
`mode=source` to the four output lines. An installed kernel missing
`KERNEL.sha256` still fails with `missing kernel manifest`. The expected kernel owner defaults
to the current effective user id when `AGENTS_KERNEL_OWNER` is unset or blank,
so a non-root install owned by the installing user checks clean; an explicit
`AGENTS_KERNEL_OWNER` still overrides, and `AGENTS_KERNEL_OWNER=0` (or running
`check-zones` as root) checks a root/sudo install from another user. Report drift
rather than trusting a modified kernel; restore it from a maintainer-published
archive. The tenant node's local version surface is `check-zones`; `y skills
check` is the maintainer-side validation command and expects the maintainer
denylist.

`--host <ssh-alias>` delivers one enabled node from the maintainer's registry.
The alias is that node's registry name and the SSH target. The current kernel
publish targets are `mac` (default), `macmini`, and `wu-4490`; each `<ssh-alias>`
names one of them in the maintainer registry. The registry row carries the SSH
target, enabled state, and inherited API key, while its legacy namespace label is
display-only and ignored for publish. The node's SSH config alias supplies the
key. Dry-run prints the target and does not upload
or SSH. `--run` uploads the archive to S3 with the publisher's local rclone,
then runs the SSH precheck and streams the archive to the receiver on stdin; the
target needs no rclone binary and no S3 credentials. `--node` is unchanged: the
default target remains `mac`. When the alias cannot be used, stage the same
kernel tree with `--run --local-target <dir>` (a direct tree write with `0755`
directories, not the archive receiver). Do not install maintainer hooks.

### Per-user activity-bar pins

Whether a module **appears in the left activity bar** is a personal navigation
choice, not a property of the module, its version, or `ui_surfaces`. It is
opt-in since todo 3869: a module is unpinned by default. The host stores a
string array of pinned slugs at `user_preference.key =
activityBarPinnedModules`, scoped to the signed-in caller by the existing
preference routes. Absence or null means nothing is pinned. There is no seeding,
so existing users start with only Modules on the rail and re-pin by hand. The
`module` slug is always on the rail and cannot be pinned or unpinned. The
legacy 3676 deny-list `activityBarHiddenModules` is neither read, written nor
deleted; the row stays in the database, so a host rollback restores the old
rail exactly. A pin only adds the module's icon to the desktop and mobile rail,
after the full catalog has been ordered, so re-pinning restores the previous
position. Unpinned modules stay in `GET /api/module/list`, stay openable
(`module.openView` ignores pins), and are neither disabled nor unmounted. A pin
never changes `activityBarOrder` or stops a shell (including Chat).

The host owns the preference. App is the only writer. It publishes the current
set on the existing `module` intent as
`activityBarVisibility: {pinnedSlugs, hiddenSlugs, loaded, saving, error}`,
preserving any other fields already latched for that slug. `hiddenSlugs` is
derived (authorized slugs minus pinned minus `module`) so a rollback-reachable
module at v15 or older still toggles correctly. The module list pins through two
host commands, `module.setActivityBarVisibility` with `{slug, visible}`
(`visible: true` pins) and `module.retryActivityBarVisibility`, via
`runHostCommand`. The host checks the payload types, ignores `module`, and
requires the slug to be in the caller's unfiltered module list, including
disabled rows the Modules panel shows. The enabled-only rail catalog is not that
list. A desired-state command cannot double-flip. The published intent keeps its
object identity until a field actually changes. Browser contract **v25 → v26**
adds no `@y/host` export; a module that reads `pinnedSlugs` stamps
`min_host_version` 26. There is no new endpoint, no `module_host` capability,
and no schema migration. Deploy the host before `y module publish module`.

Public and preview rails are `presentationOnly` and neither read nor apply the
preference. The signed-in account menu keeps a `Modules` action, on desktop and
mobile, that opens that sidebar whenever the module is mountable. A failed first
read is an error, not an empty preference, and is never written back. A failed
write restores the last confirmed set; Retry resends the same intended value.
The stored set is last-successful-write-wins. A second device sees it on load or
refocus, not by push. Slugs are not pruned when discovery omits them.

### Opening a module from the Modules list

Browser contract **v23 → v24** (todo 3816) adds no `@y/host` export. It registers
the host command `module.openView` with payload `{ slug }`. A module that calls
it sets `min_host_version: 24`. Publish that module only after this host is
deployed: an older host leaves the name unregistered, and `runHostCommand`
then does nothing.

The command is the Modules-list row action, not a router for record rows inside
other sidebars. It reads the caller's current `GET /api/module/list` (including
disabled rows when the caller is the maintainer). Until that list has loaded,
or when `slug` is missing or not in the list, it does nothing. A slug hidden
from the activity bar stays hidden and still opens. The command never enables
or publishes a module.

| Catalog row | Result |
|---|---|
| Enabled, with a UI bundle, aggregate detail (includes Chat's read-only browser, and the Modules module itself) | Open `ui:<slug>` in the existing workspace tab. A second activation reuses that tab. |
| Enabled selection-only UI (`email`, `entity`, `link`, `mcp`) | Open `ui:<slug>` and that module's sidebar, so a record can be picked. No record is invented. |
| Enabled panel-only UI (`note`, `reminder`, `routine`) | Open that module's sidebar. No centre tab. |
| Enabled Files | Open the Files sidebar. Never `ui:file`. |
| Disabled, unpublished, or no UI bundle | Open `ui:module` (version history) and latch `openView` on the `module` intent: `{ moduleId, slug, reason, explanation, nonce }`. `reason` is `disabled`, `unpublished`, or `api-only`. Other intent fields, including `activityBarVisibility`, stay. |

On a narrow viewport the mobile sidebar overlay closes when the centre tab is
the thing being opened (aggregate detail and the management fallback), and
stays open for a sidebar destination, including selection-only rows, so the
selector is on screen. The desktop sidebar is never closed by this command.

This iteration does not add a launch URL. `/ui/*` still redirects to `/`.
Workspace tabs are not deep links. Middle-click, open-in-new-tab, and browser
Back/Forward do not target a module. `openArtifactDetail(slug)` is unchanged:
it still opens `ui:<slug>` with no catalog check.

**`ui_public` is retired and inert (todo 3739).** It once gated anonymous
UI-byte delivery for the public demo routes; those routes and the publish flag
were removed, and the column is kept only to avoid a migration. There is no
anonymous module delivery and no anonymous backend dispatch.

### Link record tabs

Todo 4774 opens one workspace tab per saved link instead of the aggregate
`ui:link` detail. `link.open` accepts `{ activityId, linkId, title, url,
contentKey }`. A payload carrying a valid `linkId` routes to the same preview
opener files use, keyed `link:<link_id>`: one click takes over the italic
preview slot, a second pins it, and both the open tab and its preview state
survive reload through the workspace payload. A payload without a link id (an
older module build, or a row that only knows its activity id) keeps the legacy
path: latch the `link` intent, then open `ui:link`; that intent is set after
the tab opens, so the aggregate tab still shows the one record. No new
`@y/host` export or contract version is involved; the detail mount keeps the
existing `detailContext` channel (contract v8).

The aggregate `ui:link` tab is the link browser list, not a record view. The
host latches the default `{ kind: "link-list" }` when it opens that tab from a
record intent or no intent, so every entry point (sidebar icon, Modules row,
"open full view", the mobile bar, and a restored tab) shows the full-width
searchable, sortable list. Todo 4797 extends the intent with source / author
filters and the RSS moved notice; an existing `link-list` intent keeps those
filters on a generic open. Nothing reads or writes the legacy `selectedLink*`
localStorage keys any more: a reload no longer restores a selection on the
aggregate tab, and a restored `ui:link` tab is the list. Record tabs are the
durable per-record form. The list's sort order is server-owned:
`GET /api/link/list` accepts `order=asc|desc` (default `desc`) for the plain
library list, while a feed/source list keeps its X-thread grouping; the module
persists the choice and the host supplies the `link.panel.*` labels. It also
accepts `time` plus optional `tz` in the shared `storage.service.time_range`
grammar (todo 4822): a recognized token narrows the `timestamp` bounds by
inclusive local-day dates, `all` or an empty string is unbounded, and an
unrecognized token filters nothing while reporting `recognized: false`. `time`
is mutually exclusive with `on` / `from` / `to` (422 together), and the paged
envelope includes `time_range` only when `time` was sent; the legacy `limit` /
`offset` array shape is unchanged.

The tab label is the title the payload carried (whitespace-collapsed, capped at
64 characters with an ellipsis), else the link id. Two open tabs whose labels
render the same each get ` · <id>` appended, and the tab tooltip is
`<title> · <id>`. A title refreshes only when that link is opened again.
Label metadata is persisted inside the workspace payload (`linkTabs`, capped at
200 entries, oldest dropped first) and mirrored to `localStorage` so a reload
paints titles before the server workspace read; the URL rides along as a ctrl+P
search keyword.

The detail mount receives `{ linkId, activityId, contentKey, active, title, url }`
as `detailContext`, which a module prefers over its own latched intent. Record
tabs are dropped with the usual dead-tab fallback when the `link` module is
disabled or unpublished.

### Todo record tabs

Todo 4816 opens one workspace tab per todo detail instead of replacing `ui:todo`
with an in-place selection. `ui:todo` stays the overview (kanban, Load, table,
Shared, Public). A todo detail is a host-owned workspace record tab keyed
`todo:<id>`, whose label and tooltip are `#<id>` (no title metadata table). It
reuses the file/link record-tab preview and pin mechanism: the preview opener
(`handlePreviewFile`) takes over the italic preview slot on a single click,
opening an already-open or previewing tab only activates it, and double-clicking
the preview pins it so several detail tabs can coexist. `openTabs`, `preview` and
`active` persist through the `fileWorkspace` preference and localStorage cache,
and closing one record tab removes only that key.

`todo:<id>` is classified as a host-special workspace tab, never an ordinary
file path, so restore/serialization keep it and malformed `todo:` keys are
dropped. `FileViewer` mounts the Todo module's `detail` surface using the
existing `detailContext` channel (contract v8; no new `@y/host` export or
contract bump) with `{ todoId, active }`, plus a per-tab refresh registry and
remount nonce so each tab's `ArtifactMount`, `TraceView`, refresh and dirty
state stay isolated. The module's detail surface reads `useDetailContext`:
with a `todoId` it renders a single `TodoTraceDetail` (no navigation-away
action), and without a context it renders the overview. A record tab whose
module is disabled or unpublished drops with the usual dead-tab fallback, and
a loaded mount shows the module-unavailable message.

All authenticated entry points converge on the record tab: `todo.openTrace`,
`chat.openTrace`, `/trace/:id`, the header trace chip, and the `todo.open`
fallback when a todo has no chat. `todo.open` keeps its latest-chat-first
behavior (todo 4279) and row/card clicks are unchanged; opening a detail keeps
the former `chat.setTraceFilter` side effect through host
`setChatListTraceId`. Invalid or empty payloads open nothing. The old `ui:todo`
detail intent and consumed-nonce path retires, and a persisted legacy
`viewSelection:todo.todoId` migrates once on overview mount into a
`todo.openTrace` record tab while preserving `sharedShareId` for Shared.
Deployment order is the y-agent host first (routing, classification and
`detailContext`), then `y module publish todo` with the previous version as the
rollback target.

### Unified link list and RSS retirement

Todo 4797 merges the standalone `rss` module into `link` (browser contract
**v44 → v45**). The host adds the `link.openList` command and no new `@y/host`
export; a module that calls it sets `min_host_version: 45`.

`link.openList` accepts `{ source?, authorId?, notice?, reset? }`. `source` is
`"rss"` or null/omitted; `authorId` is a nonempty feed id or null/omitted;
`notice` is `"rss-moved"` or null/omitted; `reset` is a boolean. Any wrong
type or other value makes the whole payload invalid and the command ignores
it without opening a tab. A nonempty `authorId` forces `source: "rss"`.
`reset: true` clears source, author and notice for the All links / Clear all
default. The host latches `{ kind: "link-list", source, authorId, notice,
nonce }` on the `link` intent and then opens or activates `ui:link`. `source`
and `authorId` on that intent are authoritative for the list's source and
author filters; date, Downloaded and search stay local to the list. The
module closes the `rss-moved` notice per intent nonce.

A generic `ui:link` open (sidebar icon/rail, Modules row, "open full view",
mobile bar) preserves an existing `link-list` intent's source and author; from
a `link` record intent or no intent it latches the default all-links list. A
record open (`link.open`) still latches its detail intent after opening the
tab, so a record intent is never preserved as a list filter. `link.openList`
latches before opening the tab so the generic opener leaves the new intent
untouched.

Legacy RSS routes redirect instead of 404: `rss.open` and `rss_feed` tag
navigation call the same list latch with `source: "rss"`, a real feed id as
`authorId` (null for `__all_rss__` or null) and `notice: "rss-moved"`; a
restored `ui:rss` workspace tab is renamed to `ui:link` with source RSS and the
moved notice; saved `artifact:rss` sidebar keys and `APP_TO_PANEL.rss` map to
`artifact:link`; a stored `rss` activity-bar pin migrates to `link` (the hook
writes the normalized pin list back once). `module.openView` no longer lists
`rss` among selection surfaces. The `rss` module itself is disabled (not
deleted) after the merged `link` version is published, so v15 stays
rollback-reachable. `GET /api/link/content?link_id=<id>` now also returns
`source` and `source_feed_id`, so a record tab can show the feed author chip.
The host i18n catalog carries the `link.panel.*` strings for the merged feed
panel, unified filters and moved notice.

### Link download tasks

Todo 4807 adds a host-owned download task view to `ui:link`. The additive table
`link_download_task` (migration/4807_link_download_task.sql, applied manually
before deploy) keeps the current task row per unit: one link-level row or one
query-URL activity-level row, unique on `(user_id, link_id,
COALESCE(activity_id, ''))`. A row stores status
(`queued|downloading|done|failed|canceled`), `attempts`, the normalized
`error_code` plus a raw `error_message` capped at 300 characters, timestamps,
and (todo 4830) a nullable JSON `options` column
(`migration/4830_link_download_options.sql`) for interactive `page`, `lang`,
`captions` and `refresh` request parameters. `options` is request state, not a
durable fact; pipeline/RSS rows leave it NULL and use batch defaults. Retry
reuses the row and increments `attempts`. `link.download_status` and
`link_activity.download_status` stay the only source for list icons and the
dashboard; workers keep both in sync.

`GET /api/link/download/tasks?status=&page=&page_size=` returns the paginated
envelope `{total, page, page_size, total_pages, items, counts}` scoped to the
logged-in user; `items` are ordered newest first and each item carries title,
URL, source/feed, content key, timestamps, attempts and failure fields. `status`
accepts `all`, `active` (`queued` + `downloading`), `queued`, `downloading`,
`failed`, `done` or `canceled`. `POST /api/link/download/tasks/{task_id}/cancel`
marks queued or downloading tasks canceled and restores the link status (`done`
when content exists, else NULL; an RSS auto-download link becomes `canceled` so
it is not re-picked). `POST /api/link/download/tasks/{task_id}/retry` re-queues a
failed or canceled row, resets `crawl_fail_count`, and nudges the batch worker.
`POST /api/link/download/tasks/clear` deletes only terminal (`done`, `canceled`)
rows without touching link status. `GET /api/link/download/tasks/{task_id}`
reads one owner-scoped task and adds derived `s3_uri`/`path` for S3 content.
`POST /api/link/download` stays compatible, resets `crawl_fail_count`, creates
or reuses the queued task and returns `task_id`. `POST /api/link/fetch`
(todo 4830) validates interactive options, reuses existing YouTube/content
results, creates or reuses the link/activity and queued task with `options`, and
nudges the batch worker; `y link fetch` submits it and polls the single-task
GET until terminal, keeping its JSON/human output and cancellation semantics.
`--markdown-stdin` stays a direct `/api/link/content-meta` write.

The batch worker runs source fetchers in-process in Worker Lambda (page, WeChat,
YouTube, Bilibili, and X through the owner's `grok-x` `xai_x` bot; no SSH/EC2
path and no Zhihu-specific branch), writes content through the shared
`storage.service.link_content` service (key construction, tenant sealing, 5 MB
cap, overwrite guard), checks cancellation before each attempt and before
terminal writes, persists normalized error codes
(`timeout|http|auth|blocked|parse|too_large|source_api|network|interrupted|unknown`
from `storage.service.link_download.normalize_download_error`), and at the start
of each run fails `downloading` tasks past the 900-second lease as
`failed/interrupted`. Per-item timeouts stay 120 seconds (270-second minimum for
Bilibili) with two attempts; a ~700-second wall-clock budget stops starting new
items and self-invokes a continuation. Bilibili cookies use the owner-shared
`link_cookie_state` / `link_cookie_request` tables
(`migration/4830_link_cookie_store.sql`): the Mac LaunchAgent polls
`GET /api/link/cookies/pending` and posts
`POST /api/link/cookies/requests/{request_id}/result`, replacing `ssh mac`.
`y link fetch --json` includes `error_code`. The host i18n catalog carries
`link.downloads.*` (including every error-code label) and
`link.list.tabDownloads`.

### The host surface: a kernel, not a data layer

The host keeps only what is genuinely shared infrastructure. Everything that
describes or interprets a domain belongs to the module, **including its data
model**.

| Layer | Owner | Rationale |
|---|---|---|
| Derived / business logic | **Module** | The code that changes weekly. The point of the feature. |
| API route handlers | **Module** | Follows the logic it wraps. |
| CLI commands and renderers | **Module** | Same. |
| ORM entities and table definitions | **Module** | A table's shape is domain knowledge. Splitting the model from the queries over it puts one table's definition on two clocks. Narrow exceptions: `bot_config` / `bot_route_state` stay host tables because worker runtime code reads them; `api_latency_event` / `api_latency_rollup` stay host tables because authoritative capture and maintenance run outside module requests. See *Bot as the second full-stack module* and *Monitor: a presentation module over API telemetry kernel state*. |
| Repositories and queries | **Module** | A new query shape must not require a host change and a deploy; that ceiling was the main cost of the earlier boundary. |
| Migration SQL | **Module** | Lives beside the models it changes, applied by hand by the owner. |
| Database connection, session, transaction management | **Host** | Pooling and commit/rollback semantics are infrastructure, and one engine per process is not negotiable. |
| Auth and resolved authenticated user | **Host** | Publishing a module must never be able to widen or weaken authentication. |
| VM command execution | **Host** | Credentials, SSH, and EC2 lifecycle are infrastructure. |
| Python dependencies | **Host** | A module may import only what the API already ships. Adding a dependency is a normal deploy. Direct mirror of the UI externals contract. |
| Worker tasks and Lambda runtimes | **Host** | Modules have no worker part at all; see *Background jobs*. |
| Tables shared by more than one module | **`common` module** | Shared data still has one owner, and stays hot-loadable rather than frozen into the deploy cycle. |

The kernel a module imports is therefore small and stable: a database session
with transaction handling, the resolved user, and
`run_vm_command(user_id, vm_name, argv, timeout=...)`. Modules do not receive
`Tool`, VM credentials, Paramiko objects, worker internals, or raw engine
handles.

**The resolved user has two halves, and both are host-resolved.** The API half
reads `request.state.user_id`, set by the host's auth middleware. The CLI half
has no request, so the kernel also exposes `cli_user_id()`, which resolves the
same identity the rest of `y` uses. Without it a module's CLI would have to
import a host service to know who it is acting for, which the rules below
forbid; with it, "who am I acting for" has exactly one host-owned answer on
both sides.

**A module marks the kernel tables it references but does not own.** D4 allows
`user_id -> user.id`, and SQLAlchemy cannot resolve that foreign key unless the
`user` table is present in the module's own `MetaData` — `sorted_tables` and
`CreateTable` both raise without it. So the module declares a reference stub and
tags it with the kernel's `EXTERNAL_TABLE_INFO_KEY` marker. Host tooling that
walks module metadata (publish preflight, `y module schema-sql`) filters those
stubs out through one host-owned helper: a module never has its kernel-table
stub preflighted as if it owned it, and `schema-sql` never emits DDL that would
recreate a host table. The marker is the smallest explicit representation of the
difference between *referencing* a table and *owning* one; without it, ownership
would have to be inferred from a hardcoded list of host table names.

**A module writing its own SQL is now the design, not a leak.** The earlier
boundary kept repositories host-side to stop modules depending on column layout;
that reasoning inverts once the module owns the columns. A module depending on
its own schema is not coupling, it is ownership. What remains forbidden is
depending on *someone else's* schema, which the cross-module rules below make
explicit.

**Write endpoints are allowed.** There is no read-only restriction; the trust
model is identical to UI artifacts. Finance proves this with its refresh route:
the module owns the route, its orchestration, and the writes it performs.

**Module entities declare their own `DeclarativeBase`.** This is forced rather
than stylistic. Bundles are imported under version-unique package names so two
versions of one module can be resident in one warm container, and a shared
`MetaData` would raise `Table 'finance_holding' is already defined` at the moment
of a version switch. Separate metadata also removes module tables from the host's
`init_tables()` import list, which is the point: host database initialization,
including the daily `init_db` schedule, neither creates nor reasons about module
schema.

The Python host surface carries **its own contract version**, independent of the
`@y/host` browser contract, because the two evolve for unrelated reasons. A
module records a backend contract floor at publish time; a module requiring a
newer host than the running API refuses to load with an explicit message.

Backend contract **v1** was: `session()`, `run_vm_command()`, `cli_user_id()`,
and `EXTERNAL_TABLE_INFO_KEY`, plus the named pure-function allowlist
(`storage.service.time_range`, `storage.util` timestamp helpers). The last two
arrived with the finance migration rather than the first sketch of the surface,
and shipped as v1 rather than a v2 bump only because v1 had never shipped at the
time finance was written: no host carrying `BACKEND_CONTRACT_VERSION` had been
deployed and no backend module version had been published against it, so no
published module could observe the difference.

That argument is now retired. Todo 3028 (bot module consolidation) is the surface's
first genuine addition: a narrow bot-config store —
`bot_config_list` / `bot_config_get` / `bot_config_upsert` / `bot_config_delete` /
`bot_config_set_enabled` / `bot_config_rename` — operating on host-owned
`BotConfig` values only (no repositories, no raw sessions, no entities, no
generic host-table access), request-owner-scoped exactly like
`run_vm_command()`. That addition bumped `BACKEND_CONTRACT_VERSION` from 1 to 2;
the bot module declares `min_backend_version: 2` while finance continues to
declare 1 because it never needed the new surface.

Todo 3042 added the second, in the same shape: `chat_list` / `chat_get` /
`chat_create_share`, request-owner-bound and returning plain dictionaries rather
than entities, sessions, or repositories. That bumped
`BACKEND_CONTRACT_VERSION` from 2 to **3**, and the chat module declares
`min_backend_version: 3`. `chat_mark_read` was deliberately left out: the host
service behind it takes no `user_id`, so exposing it would have been an unscoped
write, and its route has no caller in web or CLI. The pattern is now the
established one for a control-plane module over host-owned runtime state — a
short list of named, owner-bound functions, added as a version bump, never a
generic table accessor.

Backend **v41** (todo 4431) adds `await chat_message_bounds(user_id, chat_ids,
limit=200)`. It checks the request owner and rejects more than `limit` IDs
(`1 <= limit <= 200`). One PostgreSQL 16+ read returns only owned matches,
keyed by chat ID, with `enc_version`, `first_message_at` and `last_message_at`.
Bounds refer to the first and last array elements, not sorted timestamp extrema.
Encrypted or unreadable transcripts have null bounds; a missing or malformed
endpoint timestamp is null. No chat bodies are returned. Deploy v41 before
publishing a benchmark module that requires it; no migration.

Backend **v42** (todo 4489) adds `await chat_voice_take_links(user_id,
take_ids)`. It checks the request owner and rejects more than 100 take IDs or
an empty string. The result is keyed by take id with `chat_id`, `chat_title`,
`message_id` and `message_unix_timestamp` (milliseconds); a take with no
inbound message is absent. No message body is returned. The rows come from the
host-owned `chat_voice_message` index, written by `accept_or_start_chat` in the
same transaction as the message append and by `_insert_chat_sync` for a new
chat's initial messages (a first message, or an inbound voice on a chat created
in that call), one row per take, so a chat scan or decrypt is never needed. Apply `migration/4489_chat_voice_message.sql` before deploying v42;
the Voice module requires v42 and is published after, and rolls back before the
host drops below v42.

Backend **v48** (todo 4792) adds redundant note-todo relation handling. One
storage rule treats a relation as redundant when its normalized `content_key`
lives under another relation's key on the same todo (`covered_by_dir`) or
duplicates another relation's normalized key (`duplicate_key`, keeping the
smallest `note_id`). The rule is purely lexical and case-sensitive; trailing
slashes and `.` segments are normalized, and absolute or `..`-escaping keys
never cover a path. `note_list_by_todo` and `note_relations_by_todo` filter
redundant relations. `note_relation_create(user_id, note_id, todo_id,
prune=False)` now returns a structured result instead of a bool: `ok=False`
with `reason` `covered_by_dir` or `duplicate_key` and `covering_key` for a
rejected write, and `covered` (the existing relations under it) when a new
directory would cover file relations; `prune=True` removes those covered
relations in the same transaction. Two new owner-bound capabilities support
the module surface: `note_relation_check(user_id, todo_id, content_key=None,
note_id=None)` preflights a relation before a note row is created, and
`note_relation_prune(user_id, todo_id=None, apply=False)` reports per-category
counts and samples, deleting relations only with `apply=True`. The note module
requires v48; deploy the host before publishing that module, and roll the
module back before the host drops below v48. No migration or schema change.

Backend **v49** (todo 4833) adds owner-bound `english_vocab_capture(user_id, *,
source, source_ref, source_text, result_text="", source_created_at_unix=None,
dry_run=False)` over the host-owned `english_word` / `english_word_capture`
tables. `source` is `translate` or `lookup`; `source_ref` is the idempotent
source identity (for example `english_translation:<id>`). The host normalizes
and filters the selection (1-4 English tokens, no CJK, no sentence punctuation),
returns `candidate=False, reason="not_candidate"` when rejected, otherwise
inserts or re-queues the word as `unknown` and records the context unless the
word is soft-ignored (`reason="ignored"`) or the source ref was already
captured (`reason="duplicate"`). `dry_run=True` writes nothing and returns
`state` `new` / `existing` / `ignored` / `duplicate` for module-side history
previews. Apply `migration/4833_english_word_capture.sql` before deploying
v49; the English module requires v49 and is published after the host. A host
rollback below v49 requires rolling that module version back or disabling it.

Todo 3068 added the first extension to an *existing* capability rather than a
new one: `run_vm_command` gained explicit `work_dir` and stdin parameters
(the underlying local/SSH execution already supported both; the file module
is the first caller that needs them as part of the contract rather than a
host-internal default), plus a new narrow lookup, `note_list_at_path`, so the
file module's rename endpoint can enforce the note `content_key` guard
without importing the note service. That bumped `BACKEND_CONTRACT_VERSION`
from 3 to **4**, and the file module declares `min_backend_version: 4`. See
*File: a control-plane module over VM infrastructure* below.

Todo 3071 added the note control-plane surface (`note_list` / `note_get` /
`note_create` / `note_import` / `note_update` / `note_delete` /
`note_list_by_todo` / `note_relation_create` / `note_relation_delete` /
`note_relations_by_todo` / `note_relations_by_note`), bumping
`BACKEND_CONTRACT_VERSION` from 4 to **5**; the note module declares
`min_backend_version: 5`. Todo 3137 extended the existing chat list row dict
with `needs_attention`, bumping it from 5 to **6**. Todo 3152 extends
`chat_list` again with optional closed `sort_by` (`updated_at` | `created_at`)
and `sort_order` (`asc` | `desc`) parameters — separate parameters, not a
combined sort enum — defaulting to `updated_at` + `desc` so callers that omit
them keep pure-recency order. That bumps `BACKEND_CONTRACT_VERSION` from 6 to
**7**, and the chat module raises its floor to 7 so list ordering stays
server-side and globally correct across pagination. On the host query path,
`created_at` ordering applies `NULLS LAST` in both directions because a large
historical cohort has NULL `created_at_unix` with no recoverable source; the
`updated_at` branch keeps its pre-3152 form so `idx_chat_user_updated` stays
usable. The ownership boundary is unchanged: the host still owns the `chat`
table and list query; the module owns the controls and validates/forwards the
sort choice.

Todo 3164 added the owner-bound tag control-plane surface
(`tag_list_vocabulary` / `tag_get` / `tag_add` / `tag_remove` / `tag_backfill`)
over host-owned `entity_tag` state, bumping `BACKEND_CONTRACT_VERSION` from 7
to **8**. Todo 3169 then enriched the existing `tag_get` todo row shape with
`updated_at_unix` (the todo row's own timestamp, not the list's effective chat
activity value) so the tag module can sort drill-down todos by recency without
a second fetch or host-imposed display policy. That surface-shape change bumps
`BACKEND_CONTRACT_VERSION` from 8 to **9**; the tag module raises its floor to
9 when it depends on the field. Other carrier row shapes are unchanged, and
API/CLI lookup order stays incidental: presentation ordering remains a module
concern.

Todo 3211 adds the configured-maintainer-only API latency monitoring surface
(`api_latency_summary` / `api_latency_routes` / `api_latency_events` /
`api_latency_meta`) over host-owned capture and rollup tables, bumping
`BACKEND_CONTRACT_VERSION` from 9 to **10**. The `monitor` module declares
`min_backend_version: 10`. This is a fixed query capability, not generic metrics
or SQL access: the host keeps the authoritative ASGI capture boundary, scheduled
rollup/retention, closed dimensions, and telemetry schema; Monitor owns query
facades and presentation.

Todo 3219 adds owner-bound tag rename/merge planning and apply
(`tag_rename_plan` / `tag_rename_apply`) over coordinated authoring-field and
`entity_tag` rewrites, bumping `BACKEND_CONTRACT_VERSION` from 10 to **11**.
The tag module raises its floor to 11 when it publishes the rename route. The
host owns the DB half and the fail-closed `plan_hash` gate; the module CLI owns
on-disk front-matter rewrite, preview/confirm, and the apply journal.

Todo 3290 adds owner-bound durable vocabulary creation (`tag_create_vocabulary`)
over a new host-owned `tag_vocabulary(user_id, tag)` registry, bumping
`BACKEND_CONTRACT_VERSION` from 12 to **13** (todo 3266's provider status reads
had already moved it from 11 to 12). Unlike the `entity_tag` projection, a
`tag_vocabulary` row can exist with zero carrier uses, so a tag becomes a
first-class, explicitly creatable identity rather than something only ever
inferred from tagging a carrier. The host owns normalization, slash-delimited
lowercase-hyphen syntax validation, and an idempotent, uniqueness-race-safe
create; every existing normalized `entity_tag` write (any carrier, and
`tag_rename_apply`, which mutates state, unlike the read-only `tag_rename_plan`)
also keeps `tag_vocabulary` registered in the same transaction, so the module
never needs its own vocabulary bookkeeping.

Todo 3397 advances backend contract **15 to 16** with owner-bound
`tag_delete_vocabulary(user_id, tag)`. It deletes only the exact owner's
vocabulary row when no raw `entity_tag` rows of any type remain, including
unresolved carriers. Blank input raises `TagVocabularyError` (400), absence
raises `LookupError` (404), and nonempty vocabulary raises
`storage.repository.tag_vocabulary.TagVocabularyConflict` (409). Owner/context
validation remains fail-closed (403). Success is `{tag, deleted: true}` with no
internal IDs. It never removes memberships or authored content.

The shared `tag_vocabulary.lock_owner` helper reserves PostgreSQL advisory
namespace **3397** with the internal owner ID as the second integer key.
Deletion locks before existence/membership reads; `ensure`, ordinary membership
writers, rename apply (before rebuilding its plan), and email addition (before
its in-transaction vocabulary validation) cooperate until commit. Under READ
COMMITTED, a writer that wins first makes deletion reject. After deletion,
ordinary compatibility writes may re-register a tag; email requires existing
vocabulary and rejects instead. Raw SQL is outside this protocol, and SQLite
tests do not establish its concurrency guarantee.

Rename plans/hash now include `source_exists` (vocabulary or projection), and
`target_exists` uses the same union. Empty registered sources still retire via
the normal coordinated apply; an existing unused target is a merge. An unknown
source is a no-op after stale-hash validation and cannot create a target.
The tag module must require v16; deploy the host before publishing that module.
The browser contract is unchanged, and membership `rm` is not vocabulary delete.

Todo 3580 adds `describe_time_range` to the existing `storage.service.time_range`
allowlist (inclusive `{input, recognized, from_date, to_date}` for a grammar
token, with optional exclusive-end `effective=` override). That named-export
addition bumps `BACKEND_CONTRACT_VERSION` from 16 to **17**. Finance raises its
floor to 17 when it writes `meta["time_range"]`; deploy this host before
publishing that module. `parse_time_range` stays byte-identical. The same todo
bumps the `@y/host` browser contract from 13 to **14** by exporting
`formatResolvedDateRange`, `formatResolvedInstantRange`, and
`ResolvedRangeLabel` (one physical copy for host LinkList and the six y-module
surfaces). Every later module publish is stamped with min_host_version 14, so
the host deploy cannot be rolled back independently once modules republish.
Todo 3627 bumps the backend contract from 17 to **18** with
`run_vm_command(..., wake=False)` and `ModuleVmAsleepError`. The host checks
EC2 sleep state off-loop only when the authenticated owner's `last_up` is
stale, refuses non-running instances, and always skips the wake prelude.
Fresh `last_up` skips the probe, matching the wake path; a subsequent SSH
failure never falls back to waking. Non-EC2 VMs execute normally. File
requires backend v18 for History's null-on-asleep behavior; deploy the host
before publishing File. `/read` keeps its blocking wake behavior. Older File
versions remain compatible but restore waking for History.

Todo 3777 bumps the backend contract from 18 to **19** with
`run_vm_command(..., wake="nowait")` and `ModuleVmWakingError(retry_after)`,
a `ModuleVmAsleepError` subclass. When `last_up` is stale the host never waits
on a wake and answers within a 1s wall-clock budget: a recently confirmed VM
skips the check, a non-running EC2 instance gets one synchronous
`start_instances` call (`IncorrectInstanceState` is swallowed), a running one
gets a single 0.7s-per-stage SSH probe, and an in-flight blocking prelude is
never joined. The EC2 calls use one attempt with 1s timeouts. Any not-ready
outcome, including an EC2 error or exceeding the budget, raises
`ModuleVmWakingError` (default `retry_after` 2s); a ready probe touches
`last_up` and executes with the prelude skipped. `wake=True` / `False` are
unchanged. File requires backend v19 to return 503 `vm_waking` from `/read` and
`/list`; deploy the host before publishing File. How a module turns that error,
or a usable-but-stale 200, into a client retry is *Retry-later*.

Todo 3781 bumps the backend contract from 19 to **20**. `api_latency_routes`
gains closed keyword parameters `sort_by` (`route`, `request_count`, `p50_ms`,
`p95_ms`, `p99_ms`, `error_rate`; default `p95_ms`) and `sort_dir` (`asc` /
`desc`; default `desc`). The host ranks every route in the window by that field
before applying `limit`; the default call keeps today's order. The below-floor
(`min_samples`) partition always trails the qualified routes, ties break by
route ascending, and null values sort last in either direction. An unsupported
field or direction raises `ValueError` (422 at the module HTTP layer), and the
response echoes `sort_by` / `sort_dir`. Monitor requires backend v20; deploy the
host before publishing Monitor, and roll Monitor back before the host.

Todo 3612 bumps the browser contract from 14 to **15** by exporting
`ChatImageScope`, `ChatImage`, and `ChatMessageImages` (visibility-gated chat
image loading). Chat-module publish that consumes those leaves waits on this
host deploy.

Todo 3676 bumps the browser contract from 15 to **16** with no new `@y/host`
export. The `module` intent gains `activityBarVisibility`, and the host
registers `module.setActivityBarVisibility` plus
`module.retryActivityBarVisibility`. A module that toggles activity-bar
visibility waits on this host deploy.

Todo 3384 enriches the existing `tag_get` todo row shape with a nullable
`created_at` ISO timestamp (the todo row's own creation time, distinct from
the existing `updated_at_unix` field added by todo 3169), bumping
`BACKEND_CONTRACT_VERSION` from 13 to **14**. This follows the same pattern as
the v9 bump: a field addition to an already-hydrated batch lookup, not a new
function or SQL fetch. The tag module raises its floor to 14 when it renders
the field between the todo ID and title.
The tag module raises its floor to 13 when it publishes the create route.

Todo 3387 enriches the existing `tag_get` note row shape with the same
nullable `created_at` ISO timestamp (the note row's own creation time),
bumping `BACKEND_CONTRACT_VERSION` from 14 to **15**. This mirrors the 3384
todo-row addition, but for the note carrier: a field addition to the already-
hydrated `_resolve_notes` batch lookup, not a new function or SQL fetch. The
tag module raises its floor to 15 when it renders the field and sorts notes by
it.

Todo 3796 bumps the backend contract from 20 to **21** (v19 and v20 are todos
3777 and 3781) with fourteen `mcp_*` connector capabilities (`mcp_list`,
`mcp_get`, `mcp_create`, `mcp_update`, `mcp_set_enabled`,
`mcp_set_static_headers`, `mcp_set_oauth_client`, `mcp_connect`,
`mcp_oauth_status`, `mcp_discover_tools`, `mcp_set_approved_tools`,
`mcp_disconnect`, `mcp_delete`, `mcp_launch_status`) and `MCP_ERROR_CODES`.
Each is bound to the request owner *and* the configured maintainer, so a
version published with `dispatch_scope: authenticated` still cannot reach
connectors. A closed failure raises `ValueError` carrying only one of
`not_found` / `stale_revision` / `stale_discovery` / `not_ready` /
`unsupported` / `conflict` / `invalid`; no function returns a token, secret,
header value or launch grant. The finer closed cause of a failed discovery or
connect stays readable as the connector's `last_test_error_code`. The
maintainer gate is not only a capability check: every Claude Code launch
re-checks it, so connectors of an owner who is no longer the configured
maintainer are skipped (`maintainer_required`). The mcp module requires v21; deploy the host and
apply its manual DDL before publishing it, and roll the module back before the
host. Shapes: `code/y-module/mcp/README.md`; requirements:
`docs/prd/mcp-connectors.md`.

Todo 3796 round 2 bumps the backend contract from 21 to **22**: `mcp_connect`
gains a required keyword `redirect_uri` (exactly
`http://127.0.0.1:<port>/callback`, the CLI's RFC 8252 loopback listener) and
`mcp_oauth_complete` submits the listener's `state` / `code` / `error` / `iss`
for a single-use, owner/connector/transaction/redirect-bound central exchange,
returning a closed `outcome`. It changes a signature, so a v21 mcp module's
Connect fails on a v22 host: ship the host and the v22 module together (host
first) and roll them back together.

Todo 3838 bumps the backend contract from 22 to **23** and the browser contract
from 24 to **25**. v23 is the frozen module-facing photo/tag surface. Deploy
this host, and apply `migration/3838_photo_host_tag_carriers.sql`, before any
module that declares `min_backend_version: 23` or `tag_carriers`. Roll those
modules back before rolling the host below v23. Photo processing itself stays
in the module; the host does not decode images.

Todo 3879 bumps the backend contract from 23 to **24**. No host capability is
added: the API image ships Pillow 12.1.1 and `pillow-heif==1.8.0` so the Photo
module can decode in-process on its own request path. Deploy this host before
publishing a Photo version that declares `min_backend_version: 24`.

Todo 3879 (attachment download) bumps the backend contract from 24 to **25**.
`photo_authorize_get_batch` gains an optional `filenames` map (`{photo_id: stored
name}`) that, for the `original` variant only, signs a
`response-content-disposition: attachment` header into each URL so the browser
saves the file under its stored name. Deploy this host before publishing a Photo
version that declares `min_backend_version: 25`, and reactivate Photo v7 before
lowering the host below v25.

Frozen signatures (`agent.module_host`):

- `photo_authorize_upload(user_id, upload_id, *, sha256_b64, byte_count, filename, file_mtime) -> {upload_id, variant, post, expires_in, cache_control, filename, file_mtime, byte_count}`
- `photo_authorize_derived_upload(user_id, photo_id, *, variant, sha256_b64, byte_count) -> {photo_id, variant, post, expires_in, cache_control, byte_count}`
- `photo_verify_and_pin(user_id, object_id, *, variant="original", sha256_b64, byte_count) -> {id, variant, version_id, byte_count, cache_control}`
- `photo_authorize_get(user_id, photo_id, *, variant) -> {photo_id, variant, url, expires_in, cache_control}`
- `photo_authorize_get_batch(user_id, photo_ids, *, variant, filenames=None) -> {data: [{photo_id, variant, url, expires_in, cache_control}], missing: [photo_id]}`
- `photo_delete_objects(user_id, photo_id) -> {photo_id, deleted, cache_control}`
- `published_module_json(user_id, slug, method, path, *, body=None, timeout=5.0) -> dict`
- `async published_module_json_async(user_id, slug, method, path, *, body=None, timeout=5.0) -> dict`
- `tag_add(..., *, require_existing=True)` (v36: the compatibility flag cannot enable implicit creation; the complete batch validates and persists atomically)
- `tag_create_vocabulary(user_id, tag, *, allow_unusual=False)` (v36: new flat names are at most 40 characters; names of at least 20 characters without hyphens require explicit acknowledgement; existing vocabulary remains idempotent)
- `tag_memberships(user_id, entity_type, entity_ids) -> {id: [tag]}`
- `tag_ids_for_exact_tag(user_id, entity_type, tag, *, cursor=None, limit=200) -> {ids, next_cursor}`
- `tag_delete_memberships(user_id, entity_type, entity_id) -> {entity_type, entity_id, deleted}`
- `module_tag_transaction(user_id, entity_type)` context manager yielding `{session, delete_memberships(entity_id) -> int}`

Closed variants are `original`, `thumb`, `display`. Derived upload allows only
`thumb` and `display`. Ids are canonical UUIDs. `byte_count` is a Python `int`
from 0 through 200,000,000. `sha256_b64` is standard Base64 of 32 bytes.
`file_mtime` is an untrusted transfer fact, at most 64 characters, not capture
time. POST and GET expiry is 300 seconds. JSON and object reads are
`cache_control: no-store`. Every call requires the request owner and the
configured maintainer (`Y_AGENT_MODULE_MAINTAINER_USER_ID`). `PhotoStoreError.code`
is `invalid`, `forbidden`, `unavailable`, `conflict`, or `not_found`.

`filenames` is `None` or a dict whose keys are exactly the requested ids; it is
valid only for `original`. Each value is a `str` of 1 to 255 UTF-8 bytes without
NUL (an over-length name is `invalid`, never cut). The header is
`attachment; filename="<ASCII fallback>"; filename*=UTF-8''<percent-encoded name>`
with control, format and line-separator characters removed. Any violation is
`invalid` before bucket I/O.

`photo_authorize_get_batch` takes a list of at most 100 distinct canonical
UUIDs (a repeated id is `invalid`; callers dedupe first) and one closed
variant, and validates the whole batch plus owner and maintainer before any
bucket I/O. A non-empty batch audits the bucket configuration once (six
reads) and then reads each pin, so N ids cost 6 + N reads; an empty batch
returns `{data: [], missing: []}` without bucket I/O. `data` and `missing`
follow input order. Only an absent pin is `missing`; an unsafe bucket, a
transport error or a malformed pin fails the whole call. There is no audit
cache: every call audits afresh. `photo_authorize_get` is the singleton case
and keeps its `not_found` error for an absent pin.

`published_module_json` is the synchronous call for sync (`def`) routes,
workers and the CLI. With a bound request owner it dispatches in-process
through the active-version ASGI dispatcher; FastAPI runs a `def` route in a
worker thread with the request ContextVars copied, so no loop is running
there. On a running event loop it refuses with `ModuleHostError`: an `async`
handler awaits `published_module_json_async` instead (bound owner required).
Without a bound owner (the CLI) it uses the existing `y` credentials
(`Y_API_BASE`, `Y_USER_ID` + `JWT_SECRET_KEY`, or stored `auth.json`) over
streaming HTTP and keeps the CLI's 401 behavior. Both paths check the bound
owner or CLI identity and the configured maintainer before any transport; the
server authenticates the token on its own. The API runtime never imports the
CLI package. Request and response policy is shared (`agent.module_json`):
methods GET and POST, GET without a body, local absolute paths of unreserved
characters only (no scheme, host, `//`, dot segment, query, fragment,
percent-encoding or backslash), JSON-object bodies and responses of at most
1,048,576 bytes, a deadline of at most 5 seconds (finite, may be shortened,
never enlarged), depth cap 2 and no redirects. The ASGI `send` and the CLI
stream both count bytes and stop at the cap or the deadline, and a
`Content-Length` over the cap is refused before reading. Failures raise
`ModuleJsonError` with a closed `code` (`owner`, `method`, `path`, `body`,
`timeout`, `size`, `redirect`, `forbidden`, `not_found`, `upstream`,
`content_type`, `transport`, `recursion`) and never carry the token. A
disabled, unpublished, or maintainer-scoped module called by someone else
fails. The carrier hydration route a module must serve is
`POST /tag-carriers/{type}/resolve` with `{"ids": [...]}` returning
`{"items": [{"id", "title"}]}` for live, not-deleting records only, read from
committed rows in its own session. The host calls it once per type, keeps only
requested ids and a title of at most 200 characters, and falls back to bare ids
on any failure. The resolve route must not take the tag advisory lock or fetch
tags.

Tag Module routes that call these synchronous host services are ordinary `def`
routes. Publish that Tag revision before activating any module that declares
`tag_carriers`; the previously published async Tag keeps working for host
carrier types during the host deploy.

Module carrier writes and deletion serialize on the owner tag lock (advisory
namespace 3397, shared with rename/merge and vocabulary retirement, with a 5
second `lock_timeout`). `tag_add` / `tag_remove` on a declared module carrier
take the lock, then resolve the target through the published route (a separate
read-only session sees only committed state), then write the membership in the
lock-owning transaction; a missing, disabled, failing or not-live target is
refused. `module_tag_transaction(user_id, entity_type)` takes the same lock
first and yields the existing host session plus
`delete_memberships(entity_id)`. A module deleting a carrier marks its row
deleting, deletes memberships through the handle, removes its rows and writes
its outbox in that one transaction; a clean exit commits, any exception rolls
back both domains. If an add wins the lock, the delete removes its membership;
if the delete wins, the add then sees the carrier absent and refuses. Do not
open another host session for those writes inside the block and do not make an
HTTP or module JSON call while it is open; object deletion happens after
commit, with retry. The claim lookup is read-only and takes no 3838 lock.
`tag_memberships`, `tag_ids_for_exact_tag`, `tag_delete_memberships` and
`module_tag_transaction` accept only a type declared by an active module
version (host and unknown types raise `ValueError`), ids of 1 to 128
characters, and at most 200 ids per call; `tag_ids_for_exact_tag` pages by id
cursor rather than truncating. Modules are trusted maintainer code: the bound is
owner plus declared type, not isolation between modules.

`module_version.tag_carriers` is an immutable JSON list, default `[]`. Names
match `^[a-z][a-z0-9_]{0,31}$`, at most 8, no duplicates. Host types (`todo`,
`note`, `entity`, `chat`, `calendar_event`, `reminder`, `routine`, `link`,
`email`, `rss_feed`) are reserved. Another module's active version claims a
type even when that module is disabled. Publish and activation take PostgreSQL
advisory lock namespace 3838 and do not move the active pointer on conflict.
Inactive history does not claim an active route. It does identify a reserved
module type for writes: all immutable versions of the configured trusted
maintainer participate in identity classification, including disabled/inactive
versions. Known module add/remove still requires a current caller-authorized,
enabled claim and target resolution under the owner tag lock. Historical identity
never grants access. Never-declared legacy types retain projection writes; host
carriers bypass module classification, including Email's separate validation.
Missing/stale maintainer configuration or a failed history query raises
`ModuleTagUnavailableError` before any non-host membership/vocabulary write.
Tag maps this closed failure to sanitized 503/no-store. Removing all trusted
version metadata removes historical identity; there is no permanent registry.
The list is on maintainer version payloads and on the non-maintainer
active-version projection.

`module_tag_transaction` rejects malformed, host and genuinely unknown types
with `ValueError`. Owner mismatch stays `ModuleHostAuthError`. Known historical
but inactive/disabled/unauthorized types raise `ModuleTagUnavailableError`, which
is not a ValueError. Classification authority failures use the same closed
unavailable error. Valid available types proceed with the existing owner lock.
Photo prechecks requested ownership before entering, then rechecks under lock:
missing/foreign ids remain 404, owner refusal 403, unavailable 503, unexpected
faults sanitized 500, all no-store. Deletion does not perform object cleanup
unless the row/membership transaction succeeded.

Browser contract v25 adds the `camera` icon and `module.openRecord`
`{slug, type, id}`. It opens `ui:<slug>` when that slug is in the current
authorized catalog, enabled, and has a detail UI, and `type` (at most 32
characters) and `id` (at most 128) are non-empty. It does not require a carrier
declaration or a title, so Food can open `meal` / `restaurant` records without
declaring them as tag carriers. It latches in-memory `{type, id, nonce}` as
`openRecord`; the receiving module validates its type and fetches the record
through its own authorized API. `tag.open` is a separate adapter: it needs a
hydrated, non-blank title, maps the declared carrier type to its owning slug in
the current catalog, then calls the generic command. A bare id, a disabled or
detail-less module, or an undeclared type is a no-op. Host carriers keep their
existing paths and `module.openView` is unchanged. Signed photo responses are
not written to the persistent SWR cache (`/api/module/photo/` and any payload
containing `X-Amz-Signature`).

Private bucket `Y_AGENT_PHOTO_BUCKET` is separate from the CDN bucket and the
upload-staging bucket. It is versioned, encrypted, bucket-owner enforced,
public-access blocked, TLS-only, and CORS-limited to the exact
`Y_AGENT_PHOTO_CORS_ORIGINS` list (production default `https://yovy.app`,
methods GET, HEAD, POST; a development origin is an explicit override, never a
production default). The stack does not manage IAM for it: the Lambda role
reaches the bucket through its existing `AmazonS3FullAccess` (the deploy role
cannot create `AWS::IAM::Policy`); least-privilege scoping to `photos/*` is a
follow-up outside this stack. There is no public fallback. Keys are
`photos/{public_user_id}/{uuid}/{variant}` plus a `{variant}.pin` marker.
Completion HEAD must match size and checksum before the version id is pinned.
Only recognized object absence from that HEAD maps to the existing invalid
store error (Photo failed/not_uploaded, retryable under an unexpired grant).
Audit/configuration failures, AccessDenied, timeouts and 5xx are not absence and
never create a pin.
A later version cannot replace a pin. Delete removes every version and delete
marker under that id prefix and is safe to retry. Abandoned-version sweeping
is a release job, not this host slice: do not add a lifecycle rule that
expires current photo versions.

Decoder dependencies are pinned in both the CLI and API lock sets: Pillow
(locked 12.1.1) and `pillow-heif==1.8.0` (todo 3879). The host itself does not
import them; only the Photo module does.

Job operation: durable Photo-owned rows. The CLI derives locally at upload,
import and retry. A web upload is processed by the Photo module synchronously
inside the upload-complete or retry request under a bounded deadline, in a
resource-limited child process. `y photo process-pending` remains a manual
drain command, not a schedule. Not API background tasks outliving the request,
not a worker-loaded module, not a browser conversion. A crash must leave the job
leased or retryable, never a second ready original. Deletion writes a tombstone
before object deletion and retries independently. Rollback of the first Photo
version is disable, not an older version. Host rollback below v25 is forbidden
while an active module version still declares backend floor 25 (likewise v24 for floor 24): reactivate the
pre-release Photo version first (and re-enable the retired routine if needed),
only then lower the host. Tag carriers need v23, not v24, so `tag_carriers`
alone does not block a return to host v23.
The manual DDL is expand-only and stays applied across that rollback.

**v1 has shipped and been
superseded**, so the versioning rule going forward is the plain one stated
above: every later addition to the host surface is a version bump, and a module
that needs it raises its `min_backend_version`; a host below a module's declared
floor refuses to load that module's bundle with an explicit message
(`agent/src/agent/module_host.py` carries the authoritative capability list per
version; `agent/tests/test_module_host.py` and `api/tests/test_module_runtime.py`
pin the floor-rejection behavior).

### Migrations: owner-applied, never automatic

Module migration SQL lives in the module directory and is applied **by the owner,
by hand**, exactly as host migrations are today. There is no migration runner, no
DDL at publish time, and no DDL at activation time. Loading a bundle never
touches schema.

This is a deliberate refusal of the obvious convenience. An automatic runner
would mean an HTTP request or a pointer move could alter the database, which
turns a code rollback into a data event and makes the blast radius of a bad
publish unbounded. Hand-applied SQL keeps the destructive operation attached to a
human decision, and it is not the slow part of the loop anyway: schema changes
were never gated on a deploy, only the ORM models were.

`y module schema-sql <slug>` generates `CREATE TABLE` DDL from the module's own
metadata as an authoring aid. It **prints**; it never executes. Bootstrapping a
module on a fresh database is that output, reviewed, piped to psql by the owner.

### Code/schema skew: publish-time preflight, no runtime gate

Ownership puts a module's two halves on different clocks — code moves by pointer
in seconds, schema moves when the owner runs psql — so drift is a real failure
mode with three directions:

| Drift | Severity | Handling |
|---|---|---|
| Code published that needs schema not yet applied | Common; fails at request time with a raw SQL error after the pointer already moved | **Prevented**: publish-time preflight |
| Code rolled back to a version predating a column | Benign; an unused column is invisible | None needed |
| Destructive DDL applied (drop / rename / narrow) | Breaks every rollback-reachable older bundle at once | **Discipline**: expand/contract |

`y module publish <slug>` walks the module's own metadata and checks every table
and column against live `information_schema`, refusing the publish when the
models reference schema the database does not have. This needs no revision table
and no stamping step to forget, because the database is already the authoritative
record of what has been applied, and it folds into the existing rule that a failed
publish leaves the active version untouched.

There is deliberately **no runtime schema check at bundle load**. It would buy
only a nicer message for a case the preflight already prevents, at the cost of an
`information_schema` query on every cold load, and failure isolation already
bounds the blast radius to the module's own routes.

Destructive changes cannot be caught at publish time by construction, so they are
a stated discipline: **migrations are expand-only while any older version is still
rollback-reachable**. Removing a column is a two-step contract — publish code that
stops using it, then drop it — which is the standard expand/migrate/contract
pattern and costs nothing extra when the SQL is being written by hand regardless.

**Rollback restores code, never data.** `y module rollback` moves a pointer; it
does not run down-migrations, and `y module delete` leaves the module's tables in
place. Recovery is never a data-loss decision.

### Cross-module data access

One table has exactly one owner, and only its owner reads it directly.

| Reference | Verdict |
|---|---|
| Module table → host kernel table (`finance_holding.user_id → user.id`, FK with `ON DELETE CASCADE`) | **Allowed.** Kernel schema changes only through a host deploy, so a module can depend on it as it depends on the Python host contract. |
| Module A code → module B's tables | **Forbidden.** B reshapes its schema at any publish with no coordination; the read would break silently, at a distance, with no version pin. |
| Module A table → FK to module B's table | **Forbidden.** Same, plus it couples two independently applied migration timelines and creates create/drop ordering nobody owns. |
| Host code → module tables | **Forbidden.** The host must not know any module's schema, or the ownership claim is fiction. |

The escape hatch for genuinely shared data is a **`common` module** rather than
promotion into the host: a table read by more than one module is by definition
not private, so it moves to `common`, which owns it like any other module owns
its own tables. Shared data therefore stays hot-loadable instead of being frozen
into the deploy cycle, and the one-owner-per-table rule survives intact.

`common` owns **tables**, not cross-schema queries. Letting `common` hold a query
that joins two modules' private tables would not remove the coupling, only
relocate it: `common` would become the schema-dependent reader that the fourth
row forbids for the host, breakable by either module's next migration with no
signal at publish time.

Consumers get `common` by **build-time vendoring**: `y module publish finance`
copies `code/y-module/common/` into finance's bundle. A module version stays
self-contained bytes, so the single-pointer atomicity the versioning design rests
on is preserved — rolling back finance restores the `common` code it was built and
tested against. A runtime dependency edge with declared version floors and loader
resolution was rejected: it means rolling back `common` can break `finance` while
rolling back `finance` does not restore `common`, and that is a dependency graph
with currently zero demand. The cost of vendoring is that `common`'s DDL has a
single timeline shared with older vendored copies, so its migrations are
expand-only under the same discipline as any other module's.

Anything a module needs from another domain's *behavior*, as opposed to its
storage, it gets through that module's published HTTP routes or CLI.

### Background jobs

**A module has no worker part.** Its scheduled work is one of its own CLI
commands, and the host contributes only a trigger.

The `routine` table is already a generic per-user cron scheduler with a pre-fire
guard, ticked by the admin Lambda. Today its only action is chat dispatch, which
fires an agent session; that remains available and is how a judgment-shaped
routine should run. For deterministic work it gains a second action type: **run
an argv on the owner's VM** via the same `run_vm_command` capability the host
already exposes to modules. A module's scheduled sync is then `y finance sync`
plus a routine row — no model call, no conversation, no bundle loading anywhere.

Running module code inside the worker Lambda was rejected. It would put module
Python in a second runtime with its own image, dependency set, contract version,
failure isolation, and Lambda lease/handoff semantics, in exchange for nothing
that VM execution does not already provide.

Two consequences are stated rather than left to be discovered:

- **Scheduled jobs run local source, so they are unversioned**, the same asymmetry
  already accepted for the CLI half. A rollback restores API and UI; it does not
  change what a scheduled job runs.
- **A module's schedule is host data, not part of its version.** The `routine` row
  is created by hand and survives publish, rollback, and delete.

Jobs inherit the EC2 instance's wake latency and availability. That is correct for
daily syncs and wrong for anything latency-critical; nothing in scope is.

### Loading mechanics

The published API bundle is an archive, so a module is not forced into one file.
Loading, in the API process:

```
resolve active version for slug
  -> cached by sha256?  yes -> use it
  -> fetch bundle bytes (S3 or local bundle dir)
  -> verify sha256(bytes) === version.api_sha256
  -> materialize under /tmp and import under a version-unique package name
  -> module.router : APIRouter
  -> build sub-app, cache by sha256
```

Two details are load-bearing. Imports use a **version-unique top-level package
name** derived from slug and hash, so two versions of the same module can coexist
in one warm container without colliding in `sys.modules` mid-switch. Hyphens in
the slug are rewritten to underscores first (`family-finance` becomes
`family_finance`): a slug may contain hyphens, and the import name must stay an
identifier. The content hash is not rewritten, so two versions still never share
a package. The local CLI package name uses the same hyphen rule without the
hash. The cache key is the **content hash**, not the version id, so an unchanged
rebuild reuses a loaded module and a rollback to an already-loaded version is free.

Cold-start cost, fetch plus verify plus import on the first request to a module
route, is accepted. It is bounded, it is paid once per container per module, and
it applies only to modules actually called, with one exception. Before the API
process accepts traffic, its lifespan synchronously loads the maintainer's
active `chat` module through the same loader (todo 3780), so that module is
warm even when no request has called it yet. The step is fail-open. Once 1.5s
has elapsed, later warmup steps are skipped, and a step already running is not
cancelled. No other slug is prewarmed. A request still resolves the active
version itself; the prewarm only moves the first load off the request path.

### Atomic joint versioning

One `module_version` row spans both published halves. Publishing builds both,
records both, and moves one pointer.

```
module
  module_id           public string id
  user_id             owner (FK)
  slug                unique per owner
  active_version_id   FK -> module_version, nullable
  enabled             bool

module_version
  version_id           public string id
  module_id            FK
  version_no           monotonic per module
  -- UI part (nullable: a backend-only module has none)
  ui_sha256
  ui_storage_key
  label
  icon
  min_host_version     browser contract floor
  ui_surfaces          claimed host slots: comma list of panel/detail/shell
  ui_public            retired, inert (todo 3739); column kept, no longer written
  -- API part (nullable: a UI-only module has none)
  api_sha256
  api_storage_key
  min_backend_version  Python host surface floor
  -- exposure (version-level, see Per-version exposure)
  dispatch_scope       maintainer | authenticated
  source_digest
  built_at
  description
  trace_id             todo/trace this version was published for
  tag_carriers         JSON list, default []; module tag-carrier claims (todo 3838)
  source_commit        nullable VARCHAR(40); exact origin/main SHA (todo 3886)
```

#### Publish provenance

`y module publish [<slug>] [--source-sha <sha>]` builds and uploads only when the
canonical checkout `/Users/roy/luohy15/code/y-module` satisfies all of the
following. Otherwise it fails closed before any API call. There is no bypass
and no historical-SHA mode.

- The slug defaults to the first directory under that checkout that contains
  the current working directory. `--source-sha` defaults to `git rev-parse HEAD`
  of that checkout. When passed, it is the full 40-hex lowercase SHA of the
  approved candidate. Either way the resolved SHA must be the live tip. The CLI
  never substitutes a newer tip. `-d` defaults to the HEAD commit subject.
- Remote truth is `git ls-remote origin refs/heads/main` (read-only, 30s
  timeout). The stale local `origin/main` ref is not consulted. A failure,
  empty output or timeout refuses.
- HEAD must equal that live tip. Ahead, behind and diverged each refuse with
  a distinct message from `git merge-base --is-ancestor`. When the tip commit
  is not already local, the CLI downloads the objects with
  `git fetch --refmap=` (no branch, remote-tracking ref or FETCH_HEAD write)
  so that comparison can run. It never pushes, resets, merges, stashes or
  fetches into branches.
- Build inputs `<slug>/`, `common/` and `shared/` must be clean.
  `git status --porcelain=v1 -z --untracked-files=all --ignored=matching`
  refuses every entry except paths whose components include `.build`,
  `__pycache__`, `tests`, `node_modules` or `.pytest_cache`, and `.pyc` /
  `.pyo` files. Ignored files the API zip would otherwise pick up (for
  example `*.test.*`) refuse. Dirt outside those three paths does not. A symlink
  inside those paths also refuses, including a clean committed one: the API
  zip follows file links, and `os.walk` follows a symlink given as its start,
  so a linked `<slug>`, `common`, or `shared` root is refused the same way. The
  link text is not the bytes that would ship.
  Links under the allowed noise components above are ignored. As of
  2026-10-13 the y-module canonical checkout has no symlink under any slug,
  `common/`, or `shared/`. A symlink at that checkout's repo root, if one
  exists, sits outside those three paths and is not an input to this check.
- The same check runs again after both builds and before `resolve_or_create`,
  so a tree that changes mid-build is caught. Prebuilt `.build` output is
  never reused.

`POST /api/module/publish` requires `source_commit` matching `^[0-9a-f]{40}$`
and returns 400 otherwise, before any bundle write. The check is shape only:
`luohy15/y-module` is private, and this API has no GitHub token, so it cannot
prove the SHA is main's tip. The CLI is the enforcing boundary. The accepted
SHA is stored on `module_version.source_commit` (nullable for rows published
before the column). `y module versions` prints `src=<12>` when it is present.
Rollback and activate still only move the pointer. The column is added by the
hand-applied expand-only DDL `migration/3886_module_version_source_commit.sql`,
which must land before the host that writes it. Order: DDL, then host deploy,
then CLI. An old CLI against the new API is refused. A new CLI against an old
API sends a field the old API ignores.

Both parts are nullable, which is what makes "a UI artifact is a module with
only a UI part" true in the schema rather than only in prose.

**`icon` is either a host registry key or a module SVG.** `module.json`
`"icon"` is a registry key, or a path ending in `.svg` under `ui/` (for example
`"ui/icon.svg"`). `y module publish` checks a key against the frozen registry
before building, and reads an SVG path from the module directory, rejecting
`..` and anything outside `ui/`. `--icon` accepts either form. The normalized
markup is stored on the existing unbounded `module_version.icon` column (no new
column, no migration). A stored value that starts with `<svg` is an inline
glyph; anything else is a registry key. The same normalizer runs on API publish
and returns 400 for a bad value. An SVG must parse as XML, use an `svg` root in
the SVG namespace, include `viewBox`, stay at or under 4096 bytes after
whitespace collapse, and use only `svg`, `g`, `path`, `circle`, `ellipse`,
`rect`, `line`, `polyline`, and `polygon`. `on*` attributes, `href`,
`xlink:href`, and `style` are rejected. `width`, `height`, an XML declaration,
and comments are stripped. The host renders inline glyphs through DOMPurify's
SVG profile into an 18×18 span; an empty sanitize result falls back to `box`.
Browser contract **v27 → v28** (todo 3884) adds the presentational
`FrontMatterCard` and `MARKDOWN_ARTICLE_TABLE_CLASSES` exports. The public
trace and the file module render file metadata through that one host card.
`tags` is an optional slot, so an authenticated editor never reaches a public
route. Older modules keep loading. Browser contract **v26 → v27** (todo 3861) adds no `@y/host` export and no
registry key. An older host treats markup as an unknown key and shows `box`.
New glyphs come from modules. The registry stays valid for rollback-reachable
versions and is not extended.

The registry keys are `chart`, `calendar`, `list`, `bot`,
`todo`, `file`, `file-text`, `package`, `box`, `message`, `tag`, `activity`,
`mail`, `bell`, `clock`, `utensils`, `entity`, `git-branch`, `pencil`, `link`,
`rss`, and `camera`. `bell` and `clock` arrived with browser contract v20; `entity` and
`git-branch` with v21; `pencil` with v22; `link` and `rss` with v23 (todo 3708);
`camera` with v25 (todo 3838). `box` is the host rendering fallback for an
unknown legacy persisted value. It is not a default. `y module create --icon`
is required. A registry key is rejected when it is `box`, unknown, or already
held by another module; the error names the holder and points at
`--icon <file>.svg`. A path ending in `.svg` must be an existing local file.
Create reads it, normalizes it, rejects a duplicate glyph, and only then writes
the scaffold: `ui/icon.svg` plus module.json `"icon": "ui/icon.svg"`. A rejected
icon leaves no directory. When every registry key is taken, that SVG path still
works. `y module publish` rejects a missing icon, `box`, and any icon (key or
normalized SVG) another module under the canonical source root already holds.
That check runs after icon resolution and before either build. There is no
switch that skips it, and `--icon` on publish takes the same path. Browser
contract **v30 → v31** (todo 4076) adds one `@y/host` export, `ModuleIcon({ icon })`,
which returns the same glyph the activity bar uses. The registry is not
extended. The host still owns the registry SVGs, so an existing key can gain a
corrected glyph through an ordinary host deploy.

Browser contract **v31 → v32** (todo 4283) adds `ChatMessageFiles({ files })`
and optional `files: string[]` on `ChatMessagePresentationProps` and
`ChatTurnMessage`. The host renders user and assistant file chips. A click
opens the file in the host File tab through `file.open`; the File detail owns
preview and download. Without a
`ChatImageScope`, a token, or permission for local attachments, chips are inert.
Rendering and PNG export never fetch file bytes. Deploy host v32 before
publishing a chat module that passes files; that module requires host v32.

**The CLI part is deliberately not versioned.** It is never published and never
stored; it is always read from local source on disk. This is a real asymmetry and
is stated rather than hidden: the CLI is the *development* surface and the
published version is the *deployed* surface. A rollback restores the API and UI;
it does not touch what the CLI runs, because the CLI runs whatever is currently
on disk. The corollary is the intended workflow, iterate against the CLI, then
publish the source you tested. Scheduled jobs inherit this asymmetry, since a job
is a CLI command.

**Schema is not versioned either, and for a stronger reason.** The version
pointer governs code only. Migrations are applied by hand and never reversed by
the system, so a version is a claim about what code was running, not about what
the database looked like. The publish-time preflight is what keeps the two
consistent in the forward direction, and the expand-only discipline is what keeps
older versions loadable in the backward one.

### CLI dynamic command registration

The dynamic UI artifact PRD explicitly ruled this out, on the grounds that
importing remote Python into `y` is a materially harsher problem than a browser
ES module. That reasoning is superseded by a fact about the current install, not
by a change of risk appetite: **`y` already executes Python out of the user's
home directory**, because the VM's tool install is editable and points at the
working checkout. Importing `code/y-module/<slug>/` is the same
capability, differently spelled.

The CLI scans the modules directory and registers one click group per slug,
**lazily**: a custom group resolver imports only the module actually invoked. `y`
is on the hot path for every agent turn, and the root group already imports
around thirty command modules eagerly; module discovery must not add to that.

The CLI reads **local source, never the published bundle**. There is no
fetch-the-bundle fallback in v1: a second code path for a case that may never
arise. The known consequence is that `y <slug>` does not exist on a machine
without the module source, which after the finance migration means the Mac.
`$Y_AGENT_HOME` exists on both machines, so the mechanism works anywhere the
source is present; getting it there is `y file download`.

### Family Finance replacement (todo 4143)

Family Finance uses `family-finance` as its canonical slug and CLI group.
There is no Household compatibility alias. CLI discovery and loading use only
the requested same-named source. Once the old source is replaced, `y household`
is undiscoverable and fails as an unknown command. Until then it still loads
its own source natively; module enablement does not fence local CLI execution.

HTTP dispatch resolves only the requested slug and strips that slug without
rewriting resource paths, method, query, or JSON bodies. An enabled Household
module still serves its own routes natively. A retained disabled `household`
module returns 403; an absent module returns 404. Neither case redirects to
`family-finance`, even when the replacement is enabled. Load failures surface
for the requested module without trying another slug.

The separately authorized cutover disables the old module and replaces its
source. Disabled version history is not an executable rollback after the ledger
rename. Published and local Python package names still normalize slug hyphens
to underscores; that import support is independent of CLI and HTTP aliases.

### Failure isolation

Once backend code ships outside the deploy pipeline there is no CI between a
mistake and the running API, so failure handling is a requirement rather than
polish.

- Bundles load **lazily, on first request** to a module route. A broken module
  cannot affect an unrelated endpoint and cannot crash a cold start.
- Fetch failure, hash mismatch, import error, and backend-version incompatibility
  each return a distinct error naming slug, version, and failure kind, the
  server-side mirror of the loader's distinct error cards.
- A handler that raises produces an ordinary error response confined to that
  request inside the sub-app.
- On the CLI side, lazy per-group import gives the same property for free: a
  module whose `cli.py` fails to import breaks only `y <slug>`.
- Recovery is `y module rollback <slug>`, not restoring repo code.

### Unification: `y ui` becomes `y module`

A hard cut, no alias, matching how the `y ... list` time filters were cut.

| Surface | Change |
|---|---|
| Tables | `ui_artifact` → `module`, `ui_artifact_version` → `module_version`; `sha256`/`storage_key` → `ui_sha256`/`ui_storage_key`; add nullable API-part columns. Manual SQL, run by the maintainer. |
| Endpoints | `/api/ui/*` → `/api/module/*` |
| CLI | `y ui create/list/versions/publish/rollback/activate/enable/disable/delete` → `y module ...` |
| Web loader | Retargeted to the new endpoints; ships in the bundle, deploys with the app. |
| `@y/host` contract | **Unchanged, no version bump.** The artifact-facing surface does not know what the table is called. |
| VM source layout | `$Y_AGENT_HOME/ui/<slug>.tsx` and `<slug>/` → `$Y_AGENT_HOME/modules/<slug>/` |

The browser runtime contract stays authoritative in the dynamic UI artifacts
PRD. This PRD owns module identity, versioning, publish, the CLI surface, and
the backend half.

**Cutover ordering is a hard requirement, not a hope.** Renaming the endpoints
means the API and the web bundle must deploy together, and all existing
artifacts must be republished from their relocated sources. The prior PRD already
documents a live instance of this hazard, where a contract bump stranded any
artifact published in the deploy gap. Same shape here, so the sequence is
specified rather than discovered: migrate the DB, deploy API and web together,
relocate sources, republish every module, and run no publish in the gap.

The source relocation invalidates the `/Users/roy/luohy15/ui/...` paths recorded
in existing plan notes and delivery records. Those records are historical and are
not rewritten.

### The finance seam

Finance established the clean reference case: **nothing outside finance touches
finance data.** Its entities are imported only by finance repositories and
services; the only outward schema edge is an integer `user_id`. The boundary is
**domain versus infrastructure**, not reads versus writes: the module owns its
tables, models, queries, HTTP behavior (including Refresh), and CLI; the host
keeps auth, session/transaction management, VM execution, and dependencies. This
supersedes the part of decision 3020-D2 that had the host retaining finance
writer services for a worker path that never existed. Built-ins were deleted
outright (no dual-run, no in-bundle fallback). Instance inventory and hazards:
`code/y-module/finance/README.md`.

### Bot as the second full-stack module: a host-kernel-table exception

Bot established a deliberate exception to "ORM entities and table definitions:
**Module**". Unlike finance, `bot_config` is read on the worker dispatch hot path
(`agent/config.py`, `worker/runner.py`, usage sync, inline/link bots, `y init`).
Modules have no worker half, and host code must not read module-owned tables, so
a finance-style data move was impossible.

The rule: when (and only when) host runtime code outside the API process depends
on domain state on a hot path, that state may stay host kernel and the module
becomes a **control-plane** over it through a narrow, versioned `module_host`
capability (`bot_config_*` on backend contract v2). The module owns management
surfaces; the host keeps the tables and routing-selection routes such as
`GET /api/chat/bot-options`. This is not a general escape hatch from
module-owns-its-tables. Authorization decision:
`pages/decision-3028-bot-module-auth.md`. Instance inventory:
`code/y-module/bot/README.md`.

### The `shell` surface and the renderer seam

Until todo 3042 the browser contract had two slots: a no-props `panel` in the
~280px sidebar, required, and an optional `detail` that opens full-width as a
tab. Chat's live conversation is neither. It is the persistent centre column, and
a `detail` tab is unmounted when closed, which would tear down a live SSE
session mid-turn.

**Panel location is a v6 host capability.** A module may mount the same `panel`
export in either sidebar, including simultaneous mounts, without receiving props.
`@y/host` therefore exports `usePanelLocation(): "left" | "right"`. The host's
`ArtifactMount` provides the location through React context only for
`surface="panel"`; it defaults to `"left"` when the host caller does not specify
a location. `detail` and `shell` mounts do not provide a panel location and the
hook consequently retains its `"left"` default there. This additive browser
contract v6 capability describes placement only. It does not prescribe any
module behavior.

**`shell` is the third slot**: an optional export, claimed through `ui_surfaces`,
occupied by **at most one module at a time** (the lowest slug among enabled
claimants, which is a tie-break rather than a feature). The host resolves the
claimant from module metadata before fetching any bundle, and the slot has an
explicit precedence order: logged-out renders the host branch and never waits on
the module list; a logged-in user whose module list is still loading waits rather
than mounting a fallback that would open a wasted SSE; an enabled claimant
mounts; otherwise the host renders `ChatFallbackView`. Like the other surfaces it
receives **no props**: what the shell module needs from the app arrives through
the existing intent channel, and what it needs the app to do goes out through
`runHostCommand` (the host registers nine for chat, e.g. `chat.open`, `chat.historyStep`,
`chat.setTraceFilter`, `chat.openFile`, `chat.openTrace`; `chat.openArtifact` was
retired with the inline renderer in todo 4772).

**The renderer seam is the shared presenter, not a second bubble.** Todo 3892
supersedes the todo 3042/3061 choice to keep public bubble presentation
deliberately plainer. The chat module owns conversation orchestration: data
loading, SSE, parsing and adaptation, message ordering, scroll and
selection, the composer, controls, full-output retrieval, and export
orchestration. It owns neither a parallel implementation of one message nor
of the turn list: the host `ChatTurnList` (round 2) groups turns and renders the
process summary row and expanded process. The
host owns `ChatMessagePresentation`, a prop-driven presenter consumed by the
public and fallback adapters directly and by the chat module through `@y/host`.
Interactive file, chat, trace, source, artifact-tab, and full-output actions are
optional callbacks. Public adapters omit them. Rendering shared content does not
authorize another fetch.

The host likewise owns `MarkdownBodyPreview`, the reusable Markdown article and
responsive TOC chrome. Host `MarkdownPreview` and the file module keep their own
front-matter adapters, heading and link policy, and export orchestration. The
metadata card is the single host-owned `FrontMatterCard` from todo 3884.
Export-only HTML and PDF rendering stays a separate document target.

Shared presentation performs no domain fetch, SWR read, authentication lookup,
host command, or module discovery. Attachment transport stays the existing
host image scope, and a public wrapper passes `allowLocalAttachments={false}`
so a signed-in visitor of a share URL still cannot enter authenticated local-file
resolution. No public raw-file endpoint and no public module bundle load are
added.

Browser contract **v28 → v29** (todo 3892) exports `ChatMessagePresentation`,
`MarkdownBodyPreview`, and their prop types. The exports are additive. Host
deployment precedes publication of chat or file versions that import them.
Older module versions stay loadable. A rollback that removes v29 must restore
the dependent module versions first.

Browser contract **v29 → v30** (todo 3892 round 2) exports `ChatTurnList`,
`ChatTurnListProps` and `ChatTurnMessage`: one turn grouping, process summary row
and expanded process for share, snapshot, fallback and authenticated chat.
Absent capability props mean no control. Additive; host deployment precedes
publishing a chat version with `min_host_version` 30.

The host still owns every leaf whose dependency is measured in megabytes and
hands them to the module as component values on `@y/host`:
`PatchDiff` (`@pierre/diffs/react`), `ImageLightbox`, the PNG capture
primitive, (since todo 3068 / contract v7) `CodeEditor` (CodeMirror with
host-lazy language grammars), and (since todo 3179 / contract v10) `TraceView`
(the authoritative authenticated todo detail / public-trace leaf, including
waterfall and share). Browser contract **v42 → v43** (todo 4772) is a breaking
removal: the inline chart leaf (`ArtifactView` with `ArtifactType` /
`ArtifactMode`) and `onOpenArtifact` on `ChatMessagePresentationProps` /
`ChatTurnListProps` are gone, because `mermaid` / `vega-lite` / `artifact-svg`
fences now render as ordinary code blocks. A module that still passes
`onOpenArtifact` keeps mounting: the host no longer registers
`chat.openArtifact`, and `runHostCommand` treats an unregistered name as a
silent no-op. Removing the prop is cleanup, not a load-time requirement, so no
`min_host_version` bump is implied; a module that imports the removed names
must publish after host v43. Browser contract **v43 → v44** (todo 4787)
extends the existing `file.reveal` host command (`{ path, location?, workDir? }`,
with no new `@y/host` export). `location` defaults to `left` and keeps the
existing left Files-tree behavior; `location: "right"` retargets the right Files
context's `workDir` to the optional `workDir` root, switches the right sidebar
to the Files panel and expands it (opening the mobile right drawer on narrow
viewports), leaving the left panel and activity-bar pins untouched. The
published `file` intent carries `reveal.location` so a Files panel consumes only
the reveal for its own location. A module that sends either optional field sets
`min_host_version: 44`; an older host ignores the extra fields and treats the
payload as a left reveal. Host deployment precedes publication. Browser contract
**v44 → v45** (todo 4797) adds the `link.openList` host command (no new `@y/host`
export) and retires the standalone `rss` module into `link`: source/author
filters and the `rss-moved` notice on the `link-list` intent, legacy
`rss.open` / `rss_feed` tag / restored `ui:rss` / `artifact:rss` / `rss` pin
redirects, and removal of `rss` from the selection-only module surfaces. A
module that calls `link.openList` sets `min_host_version: 45`; deploy this host
before publishing the merged `link` version and disabling `rss`. See *Unified
link list and RSS retirement*. Browser contract
**v16 → v17** (todo 3674) added
`useTabRefresh(handler, { title })`, a per-module registration for the
centre-tab refresh control. **v17 → v18** (same todo) supersedes it: tab refresh
is now generic host logic that every module detail tab gets unconditionally, so
`useTabRefresh` is a documented no-op kept only while the module versions that
call it stay rollback-reachable. The host wraps each detail mount in a per-tab
registry plus an SWR middleware that records every mounted hook's bound
`mutate`, then refreshes in two stages: revalidate those keys, await them, and
remount that tab's subtree. v18 exports `useTabDirty(dirty)`, with which a
surface asks the host to confirm before a refresh discards an unsaved draft;
cancelling leaves both stages unstarted, because a revalidation whose fresh
payload no longer contains the edited record destroys the draft just as a
remount does. It is a guard, not a capability gate. Both hooks are pure state with no network
access; a module published at v18
refuses to mount on an older host. Requirements and which per-module buttons
move live in [web-refresh-policy](web-refresh-policy.md). Browser contract
**v18 → v19** (todo 3680) extends the same registry/middleware wrapping to
`surface="panel"` mounts: a left-sidebar panel rendered under the host's own
panel refresh row gets its bound SWR mutates recorded and can call the
existing `useTabDirty(dirty)` exactly as a detail tab does. No new export —
the guarantee is that the host actually performs the wrapping for a panel
mount, so a module that depends on it declares `min_host_version: 19` rather
than assuming an older host's panel mount already behaves this way. Browser
contract **v19 → v20** (todo 3708) adds icon keys `bell` and `clock` and the
host command `chat.setRoutineFilter` (`{routineName: string|null, routineOnly: boolean}`),
with no new `@y/host` export. A module that uses either icon, or that calls
the command, declares `min_host_version: 20`. Browser contract **v20 → v21**
(todo 3708 batch 2) adds icon keys `entity` and `git-branch`, exports the
host-owned `MarkdownPreview` leaf, and supplies live VM/work-directory context
to module detail mounts. The host command `entity.open` latches selection and
opens `ui:entity`; the host keeps entity relations. Entity remains UI-only
(`panel` + `detail`). Dev owns its API, local CLI and UI: `y dev wt`,
`y dev commit` and the thin `y dev release` commands load from canonical
`code/y-module/dev`. Its worktree routes are
`/api/module/dev/worktree{,/list,/detail,/by-name,/update,/remove}`. The host
retains `dev_worktree` persistence and resume-advice lookup, and all release
APIs, tables, services, worker grant recovery, liveness and outbox machinery.
Backend contract v26 exports six request-owner-bound `dev_worktree_*`
capabilities and the pure `normalize_project_key` / `ProjectKeyError` pair;
normalization reuses the kernel function, without request context or DB access.
Dev declares `min_backend_version: 26` and `dispatch_scope: authenticated`;
rows remain isolated to the authenticated owner. Old `/api/dev-worktree/*`
routes remain supported compatibility adapters over the same service, not
redirects or a local fallback. Both paths return every active row when limit
is omitted; removed/all default to 50, positive explicit limits are honored,
and zero/negative limits return 422. Registry failures must abort before any
session/process/filesystem cleanup. No table migration, ID rewrite or
`/tmp/dev-sessions/<name>` rename occurs.

Rollout requires the v26 host first, then canonical module source and an
API-bearing Dev publish with read-only route/list parity verified, then
built-in CLI retirement. Already-running old commands keep their compatible
HTTP routes. Do not disable Dev, activate a UI-only Dev version, or roll the
host below v26 while new clients depend on it. Recovery requires a known-good
API-bearing version or explicitly authorized coordinated CLI/source restoration
and module rollback; no automatic fallback. Module ownership and recovery
hazards are also documented in `code/y-module/dev/README.md`.
Their built-in panels and exact `entity.md`/`dev.md` special tabs retire; real
file paths with those names remain ordinary files. The historical rule of thumb (module owns message look, host owns megabyte
leaves) is superseded for message chrome and Markdown body/TOC by todo 3892.
The module still owns parsers and orchestration. The host owns the shared
presenter, turn-list grouping (`ChatTurnList`, round 2) and every leaf measured
in megabytes.

The numbers are why the seam sits there. Bundling the whole subtree into the
module produces **20.8 MB** (shiki grammars ≈ 9.95 MB, the artifact subtree
≈ 10.3 MB, because esbuild inlines `import()` when splitting is off). With the
leaves external it is 479 KB, and with `react-markdown` + `remark-gfm` also
external it is **102 KB** — the same order as bot (155 KB) and finance (238 KB).
Chat's shipped v5 UI is ~170 KB against a stated 250 KB ceiling.

`react-markdown` and `remark-gfm` becoming externals is the first growth of the
externals list since contract v4 added `swr/infinite`, and it is free in the
dimension that list was protecting: both are already eager in the host's main chunk and stay there,
because the host's own renderer still uses them, so the main chunk gains 0 bytes.
mermaid, vega, cytoscape, and katex remained **not** externals at that point:
they were lazily split chunks reached from inside host code, and making them
externals would have moved their cost from first-artifact-render to
before-shell-mount. Mermaid and vega were later deleted outright with the inline
renderer (todo 4772). That is
the content of the `@y/host` **v4 → v5** bump, together with the exported leaf set
and a default parsing set the module may use as-is or replace.

**Drift control is one physical presenter, not a plainer fallback.**
`HostMessageView` is a thin list and scroll adapter over `ChatMessagePresentation`.
Its 300-line ceiling is an adapter-size guard, not a reason to keep public
bubbles simpler or to compress the shared leaves back into the adapter. The
public trace (`/t/:shareId`), the public chat share (`/s/:shareId`), and
`ChatFallbackView` all use that adapter. Fallback keeps authenticated local
attachments when the caller omits the denial. Public wrappers always deny them.
Round 2 unified list grouping in the host `ChatTurnList`; share, snapshot,
fallback and authenticated chat render the same turn list.

Fixes to shared message, body, and TOC presentation require a host web
deployment. Authenticated orchestration and capability wiring still ship through
module publication. Only a change to an artifact, diff, or image leaf that is
not part of the shared presenter needs a host web deploy for that leaf alone.

### Chat: a control-plane module over the runtime kernel

Chat extends the bot control-plane precedent in two directions: a domain every
account uses (per-version `dispatch_scope: authenticated`) and a domain that
owns the app's centre column (the `shell` surface and the renderer seam). The
module owns **browsing and conversation orchestration**. Shared message, turn-list grouping (process summary row and expanded process, `ChatTurnList`, browser contract v30) and Markdown body presentation are host-owned (todo 3892, decision `pages/decision-3892-shared-presentation.md`, plan `pages/plan-3892-shared-presentation.md`). The host owns the **runtime**.

Four hard constraints shaped the boundary. Modules having no worker half, no
unauthenticated routes, and no host reads of module tables all still stand, so
the `chat` table/worker/Telegram path and every conversational route stay host.
Maintainer-only backend dispatch was the one that dissolved: it became a
per-version property (*Per-version exposure*). `y chat` is a **hybrid group**:
dispatch (`-m` / `-i`), `stop`, `attach`, and import stay built-in so a bad
module edit cannot take out the recovery mechanism; browse subcommands fall
through to module CLI. Under every failure mode, conversations remain reachable
through host routes and `ChatFallbackView`. Instance inventory and hazards:
`code/y-module/chat/README.md`. Scope decision:
`pages/decision-3042-chat-module-scope.md`.

### File: a control-plane module over VM infrastructure

File established that a module may own a **control plane over host VM
infrastructure** with no database tables of its own. Files are credentials,
SSH, EC2 lifecycle, and local-vs-remote execution — not module-owned data. The
module owns authenticated file HTTP, the transfer CLI, and the Files panel /
`detail` workspace; the host keeps VM credentials/execution, request-owner
enforcement, the note `content_key` rename guard (via `note_list_at_path`), and
the generic special/public tab shell in `FileViewer.tsx`.

Two transferable operational lessons. (1) After a browser-contract bump, verify
the live `__Y_HOST__.version`; a green deploy report is not proof the new
bundle is being served. (2) A module published against routes another module is
about to cut must be retargeted first. Backend contract v4 added
`run_vm_command` work_dir/stdin and `note_list_at_path`; browser contract v7
exported host `CodeEditor` after direct CodeMirror bundling breached the module
size ceiling (`pages/decision-3068-codemirror-bundle-measurement.md`). Instance
inventory and hazards: `code/y-module/file/README.md`.

### Retry-later

Some module routes cannot finish on the first request: the dependency is slower
than the answer the UI should show (an EC2 boot, a live quote provider). The
contract (todo 3794) is to answer within about 1s, then let the client fetch the
real result without a reload. This is not a backend-contract bump and not a host
async-invoke capability. A Lambda stops when it sends the response, so the slow
work either keeps running somewhere that outlives that response, or it runs
inside a later request the client makes on purpose.

Two shapes, and clients must accept either:

- **not-ready.** HTTP 503, a `Retry-After` header, and a JSON `detail` of
  `{code, message, retry_after}`. `code` is only a reason label (`vm_waking` is
  File's). Clients key off the status and `retry_after`, not the label. The host
  side of the EC2 case is `run_vm_command(..., wake="nowait")` raising
  `ModuleVmWakingError` (backend contract v19, above). That kick is host-side:
  `start_instances` continues after the 503. File maps the error to this body
  itself.
- **stale.** HTTP 200 with a usable body plus a module-specific staleness flag.
  Finance's flag is `realtime_source: "partial"`. The client runs one refresh
  action and revalidates. The refresh is an ordinary module route, not host
  work. Finance's is `POST /api/module/finance/realtime-quotes/refresh`; the
  route inventory stays in `code/y-module/finance/README.md`. Nothing on the host
  keeps fetching after the 200.

Shared client code is y-module `shared/ui/retry-later.ts`. That directory is
compile-time source: `build.mjs` inlines it into each module bundle, and there
is no separately published shared UI runtime and no `@y/host` export. Host
`jsonFetcher` is unchanged. It throws the body text and drops status and
headers, so it cannot see a 503 `Retry-After`. The helper is `parseRetryLater`
(any `code` is accepted; missing header and body fall back to 2s; a non-503 is
not a retry), `nextRetryDelay` (stop once elapsed time reaches the 120s cap),
`RetryLaterError`, and `retryLaterFetcher` (an SWR fetcher that keeps status and
`Retry-After`). File imports it, or keeps a thin re-export, and its 3777 wake
behavior stays the same.

There is no shared server helper. File is the only 503 emitter. A second module
that needs the same 503 is the point to map `ModuleVmWakingError` once in the
host dispatcher, as a later contract bump, instead of copying File's mapping.
Until then each emitter owns its response.

### Todo: an in-place detail over the host TraceView leaf

Todo Detail (todo 3179) is the next browser-contract leaf after `CodeEditor`.
The authenticated todo detail / public-trace presentation stays one physical
host implementation (`TraceView` + waterfall + share + todo detail). Browser
contract **v9 → v10** exports that leaf on `@y/host` so the Todo module's
`detail` surface can mount it for an in-place Finance-style drill-down, rather
than copying the presentation into y-module or keeping a second path behind the
reserved `trace.md` tab. Narrow host-command adapters cover the callbacks the
exported view needs (`link.open`, `calendar.focusDate`, `trace.clearRoute`;
`chat.open` / `file.open` are reused). Public `/t/:shareId` keeps injecting the
same leaf read-only. Host deploy A must land before any Todo module publish that
depends on v10, because `build.mjs` stamps `min_host_version` from
`contract.json`.

### Tag: a presentation module over shared kernel projection state

Tag is a presentation module over the host-owned **`entity_tag` projection**.
The module owns the authenticated `/api/module/tag/*` facade, lazy `y tag` CLI,
and `artifact:tag` panel. Its backend uses the owner-bound `tag_*` capabilities
introduced in backend contract v8 and enriched in v9 (`tag_get` todo rows carry
`updated_at_unix` for client-side recency sorting); it neither reads the
database directly nor duplicates normalization or resolver behavior. The host
retains the projection table, normalization, carrier synchronization and
cleanup, resolver hydration, every carrier's exact-tag filters, and the
`tag.open` navigation adapter. Presentation ordering (todo recency, note
alphabetical) is module-owned. Disabling or deleting the module removes tag
browsing and command presentation only. Carrier authoring, projection
maintenance, and filters keep working in the kernel. Instance inventory:
`code/y-module/tag/README.md`.

### Monitor: a presentation module over API telemetry kernel state

Monitor is a presentation and query-control module over host-owned
`api_latency_event` and `api_latency_rollup`. There is no maintenance cursor:
scheduled maintenance reconciles complete, still-fully-retained raw per-hour counts
against stored hourly counts and fully replaces at most 24 mismatched hours per run,
leaving the raw-cutoff boundary hour's durable history intact, so late long-lived
requests remain self-discovering without commit-order or watermark assumptions. The
host's outer pure-ASGI middleware records one privacy-safe event per eligible inbound
request, including resolved module slug and child route template, and scheduled worker
maintenance builds hourly/daily histograms and enforces bounded retention. Monitor reaches
that state only through the four configured-maintainer-only backend contract v10
`api_latency_*` queries. Matching the request caller is insufficient because the
telemetry is global; the capability itself also resolves and enforces the configured
module maintainer. Route ranking is host-side: `api_latency_routes` takes closed
`sort_by` / `sort_dir` (backend contract v20, todo 3781) and sorts all routes before
the row limit, so a table column click reorders the whole window. Disabling or rolling back Monitor removes the views,
not collection or retention. Instance inventory: `code/y-module/monitor/README.md`.

### Note: a control-plane module over shared kernel state

Note is a control-plane module over **shared host kernel state**, not a
finance-style data move. Host code reads note state on unauthenticated and
in-process share paths (`trace.py`, public shares, the file rename guard), so
the `note` / `note_todo_relation` / `note_share` tables, all five share routes,
`y assoc note`, the todo 3041 content-path authority, and `PublicNoteList` stay
host. The module owns the authenticated authoring/browsing surface and reaches
host note state only through the owner-bound `note_*` capability (backend
contract v5). Disable or rollback therefore affects the authenticated control
plane, not public shares or the association primitive. Instance inventory:
`code/y-module/note/README.md`.

### Host CSS contract (additive, not versioned)

Beyond the `@y/host` browser contract and the `sol-*` color-token contract (see
`pages/feature-y-agent-theming.md`), host `web/src/style.css` ships an
**append-only CSS class contract** for module UI: `.y-check` and `.y-field`;
`.y-reading-column` with its `--y-reading-column` measure (the centred 46rem
reading column the expanded markdown reader and the expanded chat view share,
todo 4689); the desktop TOC-gutter classes `.y-reading-toc-host`,
`.y-reading-toc-gutter` and `.y-reading-toc-overlay`, the *reserve variant* for
a module whose TOC sits in a reserved strip, whose `--y-toc-gutter` the
consuming module sets on its own root (no host default); plus
theme keys `--radius` and `--shadow-float` registered in
`cli/src/yagent/sdk/theme.css` under `@theme reference`. Modules apply the class
names from TSX and inherit the tokens at runtime; the class names must never be
renamed while older module versions stay rollback-reachable. Full control
conventions live in `docs/prd/design-language.md`.

The alternative is the *page-centred overlay* shape: no gutter is reserved, the
column stays centred on the full width, and the module pins its own TOC into the
free margin beside it (the expanded chat view since todo 4689 revision 3, gated
by a container query on the message wrapper). A page-centred host carries one
rule: the overlay must set its own `max-width` derived from `--y-reading-column`
and the gap (for example `calc(50% - var(--y-reading-column)/2 - 1.5rem)`), so a
narrow layout narrows the TOC instead of letting it cover the column, and it
must not set `--y-toc-gutter`, which belongs to the reserve variant only. The
gutter classes remain published for rollback-reachable module versions.

## Documentation ownership

y-agent documents the **host**: architecture, the module-system contract and its
precedents, host-retained tables/routes/render leaves, and the backend/browser
contract versions it ships. The standalone `y-module` repository documents each
**module**: what it owns, its surfaces, routes, CLI, host capabilities it
depends on, and its rollback hazards. Where both are true, y-agent states the
rule and y-module states the instance.

Active version numbers and bundle hashes are queryable (`y module list`,
`y module versions <slug>`) and must not be restated in prose in either repo.
Known-bad version *ranges* are not queryable and remain durable knowledge in
each module README's rollback-hazards list. Historical Delivery Records rows
are exempt and stay verbatim.

Public docs under `docs/*.md` (copied into the deployed SPA by
`scripts/build-docs.sh`) are a user surface, not an authority surface: they
describe what a user can do, drop internal ownership/version prose, and gain
**no** links into the private y-module repository.

## Testing Decisions

Test the observable contract, not the loader's internals.

- **Publish and rollback semantics** are the highest-value target and need no
  runtime loading: a publish creates one immutable version spanning both parts
  and moves the pointer; a failed build leaves the active version untouched;
  rollback repoints both halves without rebuilding; activating a historical
  version by number works. Service-level tests, the established pattern on the
  Python side.
- **Atomicity is the distinguishing property** of this design over the previous
  one, so it gets an explicit test: there is no reachable state in which the
  active version's API and UI halves come from different publishes.
- **Integrity enforcement must be tested as a negative**, and matters more here
  than in the browser: a bundle whose bytes do not match the recorded hash is
  refused and never imported. This is the control standing in for runtime
  containment.
- **Failure isolation** is tested by asserting the blast radius, not the message:
  a module that fails to load returns its distinct error on its own routes while
  unrelated endpoints answer normally, and each failure kind is distinguishable.
- **Version-unique import naming and metadata isolation**: two versions of one
  module, each declaring the same tables against its own `DeclarativeBase`, load
  in the same process without collision. This is the subtle bug that would
  otherwise appear only under warm-container version switches in production, and
  it is the reason module entities may not share the host's `Base`.
- **Backend contract gating**: a module declaring a floor above the running host
  refuses to load and reports why.
- **Schema preflight is tested in both directions**: a publish is refused when a
  model references a table or column the database lacks, and succeeds once the
  migration has been applied. The negative case is the one that matters, since it
  is the whole reason the check exists.
- **Preflight failure leaves the active version untouched** — same assertion shape
  as a failed build, and worth its own test because it is what makes a rejected
  publish safe rather than merely annoying.
- **Host database initialization ignores module tables**: running `init_tables()`
  creates no module-owned table and errors on none. This asserts the metadata
  separation from the host's side.
- **Lazy CLI registration**: invoking an unrelated command does not import module
  code, and a module whose CLI raises on import leaves other groups working. The
  first is a performance guarantee on the agent hot path and deserves an assertion
  rather than trust.
- **Finance migration is verified by behavioral equivalence**: the module's
  endpoints return the same figures for the same inputs as the built-in
  controller did. The existing finance service and repository tests are the prior
  art and move into the module with the code they cover, including the ones that
  now exercise module-owned entities.
- Not worth testing: esbuild's correctness, the exact bytes of a build, SQLAlchemy's
  own DDL generation, or FastAPI's own routing.

The cross-module access rules are **not mechanically enforced** and so are not
tested. Nothing stops a module from importing another's package or querying its
table; the rule is upheld in authoring and review, the same way the host's
"controllers do not call repositories directly" convention is. Making it
enforceable would require either separate database roles per module or an import
hook, both of which cost more than the single-user failure mode justifies.

## Out of Scope

- **MCP connector behavior and runtime authorization**: owned by
  [mcp-connectors](mcp-connectors.md), including its management module and
  host-owned credential/runtime boundary. This PRD owns the general module
  packaging, host-contract and publication rules, not connector semantics.
- **Module code running in the worker Lambda.** A module is data + API + CLI + UI.
  Scheduled work is a module CLI command triggered by a host routine, so module
  Python runs in exactly one runtime.
- **An automatic migration runner, and DDL at publish or activation time.**
  Migrations are applied by the owner, by hand. `y module schema-sql` prints DDL
  and never executes it.
- **Down-migrations and data rollback.** The version pointer governs code only;
  recovery never destroys data.
- **A runtime schema check at bundle load.** The publish-time preflight covers the
  drift direction that actually occurs.
- **Schedules declared in the module manifest and reconciled by publish.** Routine
  rows are created by hand; revisit when a second module wants one.
- **A runtime module dependency graph.** `common` is vendored at build time; there
  are no declared inter-module version floors and no loader-side resolution.
- **Cross-module table access, and `common` as a holder of cross-schema queries.**
  A table read by more than one module moves into `common` and is owned there.
- **Mechanical enforcement of the cross-module rules.** No per-module database
  role, no import hook; the boundary is upheld by authoring and review.
- **Adding Python dependencies without a deploy.** The importable set is fixed by
  the deployed API image.
- **Publishing the CLI half.** The CLI always runs local source; it is not
  versioned, not uploaded, and not covered by rollback.
- **Sandboxed execution of untrusted third-party modules.** v1 assumes
  owner-authored code. If modules ever come from other authors, the isolation
  model must be revisited.
- **Sharing modules between users, or a module marketplace.**
- **Unauthenticated module routes.** The public-route allowlist stays host-owned.
  `module_version.ui_public` is retired and inert (todo 3739); anonymous backend
  dispatch is not on the table (`pages/decision-3042-public-dispatch-scope.md`).
- **Automatic rollback on failure.** Failure surfaces an explicit error; it does
  not silently change what is live.
- **Migrating domains other than finance.** Existing UI-only artifacts are
  renamed into modules but keep only a UI part; giving them backends is separate
  work. (As of todo 3028, bot is that separate work done, and as of todo 3042 so
  is chat: see *Bot as the second full-stack module* and *Chat: a control-plane
  module over the runtime kernel* above. Other UI-only artifacts remain UI-only
  until their own migration.)
- **Changing the browser runtime contract.** The loader, hash verification, error
  boundaries, externals set, and `@y/host` surface carry over untouched and remain
  owned by the dynamic UI artifacts PRD. (Held through five migrations; **partly
  superseded by todo 3042**, which added the `shell` surface, two externals, and
  the host render leaves as `@y/host` v5. The loader, hash verification, and error
  boundaries are still untouched, and ownership still sits with that PRD.)
- **A compatibility shim for `/api/finance/*` or `y ui`.** Hard cut.


### Detail-only UI modules (browser contract v33)

Contract **v32 → v33** allows a bundle exporting `detail` without `panel`.
`LoadedArtifact.Panel` is nullable; mounts fall back to the available panel or
detail component. No new `@y/host` export is added. Detail-only rail entries open
`ui:<slug>` without selecting a sidebar. English opens its first-level Vocabulary,
Corrections, and Patterns tabs this way, including from the Modules list.
Deploy host v33 before publishing the detail-only English module; SDK builds
stamp the minimum host version from `contract.json`.
