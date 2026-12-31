"""Host contract for hot-loaded backend modules (todo 3020, phase 3 / D9).

One physical source for the backend half of the module system. Modules may
import from this module and from the pure-function allowlist below. Nothing
else from host packages is contract.

The v1 surface a module may import from here:
  - BACKEND_CONTRACT_VERSION      the host's own contract version (see below)
  - session()                     DB session with get_db() transaction semantics
  - run_vm_command()              argv on the authenticated owner's VM
  - cli_user_id()                 acting user for the CLI half (`y <slug> …`),
                                  the counterpart of `request.state.user_id`
  - EXTERNAL_TABLE_INFO_KEY       Table.info marker for a referenced-but-not-owned
                                  host kernel table (D4), read by host tooling
                                  via is_external_table() / owned_tables()

The v2 surface adds a narrow bot-config store:
  - bot_config_list / bot_config_get / bot_config_upsert / bot_config_delete /
    bot_config_set_enabled / bot_config_rename
These operate on host-owned BotConfig values only: no repositories, no raw
sessions, no entities, and no generic host-table access. bot_config_rename goes
through the host service so its `chat.bot_name` cascade is preserved.

The v3 surface adds request-bound chat browsing and sharing over host-owned chat
state:
  - chat_list / chat_get / chat_create_share

The v4 surface extends request-bound VM execution with explicit working-directory
and stdin support, and adds a narrow note-path lookup for file rename guards:
  - run_vm_command(..., work_dir=..., stdin=...)
  - note_list_at_path

The v5 surface adds request-bound note browsing and authoring over host-owned
note / note_todo_relation state (todo 3071):
  - note_list / note_get / note_create / note_import / note_update / note_delete
  - note_list_by_todo
  - note_relation_create / note_relation_delete
  - note_relations_by_todo / note_relations_by_note
Functions that accept a content_key enforce the home-escape invariant so a
module cannot store a `../`-escaping key regardless of published bytes.

The v10 surface adds fixed configured-maintainer-only API latency monitoring queries:
  - api_latency_summary / api_latency_routes / api_latency_events / api_latency_meta

The v11 surface adds owner-bound tag rename/merge planning and apply:
  - tag_rename_plan / tag_rename_apply

The v12 provider service health surface was retired in todo 4157.

The v13 surface adds owner-bound durable vocabulary creation:
  - tag_create_vocabulary

The v14 surface enriches the existing `tag_get` todo row shape with a nullable
`created_at` ISO timestamp (the todo row's own creation time), a surface
addition alongside the v9 `updated_at_unix` field, not a new function.

The v15 surface enriches the existing `tag_get` note row shape with a nullable
`created_at` ISO timestamp (the note row's own creation time), the same
addition as v14 but for the note carrier instead of the todo carrier.

The v21 surface adds owner-bound, configured-maintainer-only MCP connector
management (todo 3796):
  - mcp_list / mcp_get / mcp_create / mcp_update / mcp_set_enabled /
    mcp_set_static_headers / mcp_set_oauth_client / mcp_connect /
    mcp_oauth_status / mcp_discover_tools / mcp_set_approved_tools /
    mcp_disconnect / mcp_delete / mcp_launch_status
  - MCP_ERROR_CODES, the closed ValueError codes those functions raise
The v22 surface replaces the API-hosted OAuth callback with an RFC 8252
loopback redirect caught by the module CLI (todo 3796 round 2):
  - mcp_connect gains the required keyword `redirect_uri`
    (`http://127.0.0.1:<port>/callback`)
  - mcp_oauth_complete submits the listener's state/code/error/iss
Credentials are write-only through this surface: no function returns a token,
secret, header value or launch grant.

Every request-bound capability is bound to the authenticated request owner, like
run_vm_command, so a module cannot read or overwrite another user's state. These
capabilities are API-request-scoped only: the module CLI half has `cli_user_id()`
but no bound request owner, so it must use the module HTTP API instead.

is_external_table() / owned_tables() are host tooling (publish preflight,
`y module schema-sql`), so the marker is interpreted in exactly one place; a
module only ever needs the constant.

Allowlist (pure functions, no DB, no entity, no repository):
  - storage.service.time_range  (parse_time_range, describe_time_range,
    TIME_RANGE_ALIASES)
  - storage.util timestamp helpers
    (get_utc_iso8601_timestamp, get_unix_timestamp, local_today)

Explicit non-list (modules must not reach for these):
  - agent.vm_command / agent.tools executors
  - paramiko / boto3 objects or credentials
  - raw SQLAlchemy Engine / SessionLocal
  - any host repository or service other than the allowlist above
  - worker internals

Paramiko/boto3 imports stay inside run_vm_command so importing this module
stays cheap on the `y` hot path.

Contract version: cli_user_id and the external-table protocol are part of v1,
not a v2 bump, because v1 has never shipped — no host carrying
BACKEND_CONTRACT_VERSION has been deployed and no backend module version has
been published against it. The bot-config capability is a genuine surface
addition (todo 3028), so it bumps BACKEND_CONTRACT_VERSION from 1 to 2. The chat
control-plane capability (todo 3042) bumps it from 2 to 3. The file control-plane
capability (todo 3068) extends VM execution with work_dir and stdin and adds
note_list_at_path, bumping it from 3 to 4. The note control-plane capability
(todo 3071) adds the eleven owner-bound note_* functions and bumps it from 4
to 5. The three-state chat attention UX (todo 3137) adds `needs_attention` to
`chat_list` row dicts, a surface addition to the existing v3 chat capability,
bumping it from 5 to 6. Chat-list server-side sorting (todo 3152) adds optional
closed `sort_by` / `sort_order` parameters to `chat_list`, bumping it from 6
to 7. The tag control-plane capability (todo 3164) adds owner-bound
`tag_list_vocabulary` / `tag_get` / `tag_add` / `tag_remove` / `tag_backfill`
adapters over `storage.service.tag`, bumping it from 7 to 8. Todo 3169
enriches the existing `tag_get` todo row with `updated_at_unix` (the todo
row's own timestamp) so presentation clients can sort without a second
fetch, bumping it from 8 to 9. API latency monitoring (todo 3211) adds four
fixed configured-maintainer-only query functions over host-owned telemetry state, bumping it
from 9 to 10. Tag rename/merge (todo 3219) adds owner-bound
`tag_rename_plan` / `tag_rename_apply` over coordinated authoring + entity_tag
rewrites, bumping it from 10 to 11. Provider status reads (todo 3266) add four
fixed configured-maintainer-only queries over host-owned external-status data,
bumping it from 11 to 12. Durable canonical tag creation (todo 3290) adds
owner-bound `tag_create_vocabulary`, a normalize-validate-idempotent-create
adapter over `storage.service.tag.create_vocabulary` backed by the new
`tag_vocabulary` table, bumping it from 12 to 13; the tag module raises its
floor to 13 when it publishes the create route. Todo 3384 enriches the
existing `tag_get` todo row with a nullable `created_at` ISO timestamp (the
todo row's own creation time, alongside the existing `updated_at_unix`
field), bumping it from 13 to 14; the tag module raises its floor to 14 when
it renders the field. Todo 3387 enriches the existing `tag_get` note row with
the same nullable `created_at` ISO timestamp (the note row's own creation
time), bumping it from 14 to 15; the tag module raises its floor to 15 when
it renders the field. Todo 3397 adds owner-bound `tag_delete_vocabulary`
(empty-only, exact spelling) and vocabulary-aware rename plans with
`source_exists`, bumping it from 15 to 16. The tag module requires v16 for
these operations; deploy the host before publishing the module.
Todo 3580 adds `describe_time_range` to the existing `storage.service.time_range`
allowlist (inclusive `{input, recognized, from_date, to_date}` for a grammar
token, with optional `effective=` override). That is a named-export surface
addition, so it bumps the version from 16 to 17. Finance raises its floor to
17 when it writes `meta["time_range"]`; deploy this host before publishing
that module. `parse_time_range` stays byte-identical.
Todo 3627 adds `run_vm_command(wake=False)` with an owner-bound read-only
EC2 sleep probe, typed `ModuleVmAsleepError`, and no wake prelude. This bumps
17 to 18; File requires v18 and must be published after the host deployment.
Todo 3777 adds `run_vm_command(wake="nowait")` and typed
`ModuleVmWakingError(retry_after, default 2s)` (a `ModuleVmAsleepError` subclass): a stale
VM is started or probed without waiting and the call raises instead of
blocking. This bumps 18 to 19; File requires v19 for `/read` and `/list`.
Todo 3781 adds optional closed `sort_by` / `sort_dir` parameters to
`api_latency_routes` (rank all routes by the chosen field before the limit;
default p95 desc is unchanged), bumping it from 19 to 20. Monitor requires v20;
deploy the host before publishing Monitor, and roll Monitor back before the host.
Todo 3796 adds the fourteen owner-bound, configured-maintainer-only `mcp_*`
connector capabilities and `MCP_ERROR_CODES`, bumping 20 to 21 (v19 and v20
are todos 3777 and 3781). The mcp module requires v21; deploy the host (and
apply its manual DDL) before publishing it, and roll the module back or
disable it before rolling the host below v21.
Todo 3796 round 2 makes `mcp_connect` take a required loopback `redirect_uri`
and adds `mcp_oauth_complete`, bumping 21 to 22. A signature change, not just
an addition: a v21 mcp module's Connect fails on a v22 host, so the host and
the v22 module ship together (host first) and roll back together.
Todo 3838 adds owner-and-maintainer photo object primitives
(`photo_authorize_upload`, `photo_authorize_derived_upload`,
`photo_verify_and_pin`, `photo_authorize_get`, `photo_authorize_get_batch`,
`photo_delete_objects`),
`published_module_json` / `published_module_json_async` for owner-bound calls
into a published module's JSON routes (policy in `agent.module_json`), tag
helpers `tag_memberships`, `tag_ids_for_exact_tag` (cursor-paged),
`tag_delete_memberships`, the owner-locked `module_tag_transaction` for
carrier deletion, plus optional `require_existing` on `tag_add`.
That bumps 22 to 23. Todo 3879 bumps 23 to 24: no new capability, the API now
ships Pillow and pillow-heif so the Photo module can decode on its request path.
Photo requires v24; deploy this host before publishing it.
Todo 3879 bumps 24 to 25: `photo_authorize_get_batch` takes optional `filenames` so the
original downloads as an attachment. Photo v8 requires v25; deploy this host first and
activate photo v7 before rolling the host below v25.
Todo 3941 bumps 25 to 26: six owner-bound `dev_worktree_*` capabilities over the
host worktree registry (list/get/by_name/create/update/remove). The table stays
host-owned. The same v26 cutover exports the pure `normalize_project_key`
function and its `ProjectKeyError` (a ValueError) for Dev's release CLI, without
request-owner or database access. Both are re-exports of the kernel's single
normalizer, not a second implementation. Dev declares `min_backend_version: 26` when its API is published;
deploy this host before that publish, and do not roll the host below v26 while
that API is active. The old `/api/dev-worktree/*` routes stay as adapters over
the same list policy.
Modules declare the minimum version they use and an
older host rejects their bundle. Every later addition to the surface above
bumps the version and, for modules that need it, `min_backend_version`.
Todo 4224 bumps 32 to 33: owner-bound `bot_config_set_sub_ref` sets or clears
a pointer bot's subscription target (`sub_ref_bot_name`). Full upserts omit
the column. Apply `migration/4224_sub_ref_bot_name.sql` before deploying this
host; the bot module requires v33 and is published after the host.
Todo 4246 bumps 33 to 34: `chat_list` rows carry the chat's
`execution_target` (empty string means the default node) so a sidebar can
badge the execution node without opening the chat. The chat module raises its
floor to 34 when it renders the field; deploy this host first.
Todo 4275 bumps 34 to 35: voice_put_part, voice_finalize_parts and
voice_delete_parts replace the single-shot voice upload capability. Owner and
maintainer binding remain mandatory. Deploy host v35 before publishing Voice
and Chat's chunked clients; disable or roll back those modules before rolling
the host below v35. Old Voice upload bundles cannot run on this host.
Todo 4277 bumps 35 to 36: tag_create_vocabulary accepts allow_unusual=False,
requiring explicit acknowledgement for unusual new spellings. Membership writes
require existing vocabulary and tag_add batches are atomic. Deploy host v36
before publishing the Tag module that forwards the acknowledgement keyword.
Todo 4349 bumps 36 to 37: BotConfig.backends is an ordered array of
per-backend connection entries (backend, base_url, optional model). Entry 0
is preferred and mirrored into the row columns. NULL derives one entry from
those columns. Apply migration/4349_bot_backends.sql before deploying this
host. The bot module requires v37 and is published after; do not edit bots
through an older module in between.
Todo 4357 bumps 37 to 38: pi is an agentic backend and BotConfig.backends
accepts up to three unique connection entries. Deploy host v38 before publishing
the Bot module that offers pi and declares min_backend_version 38. The chat
backend rename is a separate data-only migration after deployed acceptance.
Todo 4401 bumps 38 to 39: user_is_admin reads the request owner's admin marker.
Apply migration/4401_user_admin.sql before deploying v39, then publish Bot.
Todo 4409 bumps 39 to 40: channel_list and channel_unbind manage the request
owner's IM bindings. Deploy v40 before publishing Gateway; no migration.
Todo 4431 bumps 40 to 41: chat_message_bounds reads owner-scoped transcript
endpoints without returning message bodies. Todo 4489 bumps 41 to 42:
chat_voice_take_links resolves the inbound message each owned voice take
produced, keyed by take id, with no message body. Apply
migration/4489_chat_voice_message.sql before deploying this host; the Voice
module requires v42 and is published after.
Todo 4598 bumps 42 to 43: `dsh_patch_render` / `dsh_patch_validate` expose the
host's dsh launch-override mechanism to a module that authors the override
bundle. Both are pure functions over plain data — no request owner, no
`user_id`, no database, no VM — so the `agent` module can preview a launch
patch (`POST /validate`) and the worker's load path (S3) can validate a
published manifest. Deploy this host before publishing the `agent` module,
which declares `min_backend_version: 43`.
Todo 4590 bumps 43 to 44: `dsh_patch_render` accepts `image_input`, the
resolved model's declared image capability, and reflects it in the host model
catalog row on the OpenRouter route. `model_context_window.input_modalities`
backs it, so apply `migration/4590_model_input_modalities.sql` before
deploying this host. Todo 4651 bumps 44 to 45: `chat_list` accepts optional
`trace_tag`, an exact tag on the todo of the chat's trace (matching
entity_tag's `todo` rows through `chat.trace_id`), so `y chat search` can
filter by tag without changing `tag` (the chat entity tag) or the list
semantics. The chat module raises its floor to 45 when it forwards the filter;
deploy this host before publishing that module. Todo 4651 round 3 bumps 45 to
46: `tag` now has the same meaning as `trace_tag` (an exact tag on the todo of
the chat's trace), resolved by one storage predicate, so `y chat list --tag`
and `y chat search --tag` agree. `trace_tag` stays accepted for module builds
that are still rollback-reachable. The chat module raises its floor to 46 when
it sends `tag` from both commands; deploy this host before publishing it.
Todo 4700 bumps 46 to 47: `voice_finalize_parts` returns `data`, the assembled
WAV bytes of a fresh commit, in the same process, so the Voice module
transcribes without re-reading the object it just wrote. A replayed or
concurrently committed take omits `data` and the module falls back to
`voice_get_object` for its pinned version, so an older host or a rollback
keeps working. No migration or schema change.
Todo 4792 bumps 47 to 48: note-todo relations use one storage rule for
redundant association paths. `note_list_by_todo` and `note_relations_by_todo`
filter directory-covered and duplicate-key relations. `note_relation_create`
takes optional `prune` and returns a structured result (`ok`, `reason`
`covered_by_dir` / `duplicate_key`, `covering_key`, `covered`, `pruned`,
`created`): a covered file relation is rejected, a directory that covers
existing file relations succeeds and lists them, and `prune=True` removes
them in the same transaction. `note_relation_check` preflights a raw
`content_key` or `note_id` before import, and `note_relation_prune` reports
or with `apply=True` deletes redundant relations. The note module requires
v48 and is published after the host.
Todo 4833 bumps 48 to 49: owner-bound `english_vocab_capture` captures one
translate/lookup candidate into the English vocabulary study queue with
normalization, filtering, soft-ignore blocking, and per-source context.
`dry_run=True` classifies the candidate without writing. Apply
`migration/4833_english_word_capture.sql` before deploying this host; the
English module raises its floor to 49 when it calls this capability.
Todo 4857 bumps 49 to 50: owner-bound `voice_put_speech` / `voice_get_speech`
store and read one immutable speech object (up to 16 MB, `audio/mpeg` or
`audio/wav`) under the caller's own `voice/{public}/{speech_id}/original` key,
reusing the voice store's version pinning, tenant sealing and prefix deletion.
Deploy this host before publishing the Voice module that declares
`min_backend_version: 50`.
Todo 4906 bumps 50 to 51: owner-bound `usage_limits_snapshot` returns
normalized subscription-limit snapshot items for every backend, including
`opencode` and `vercel` from their newest persisted observation in any
attempt, with one deterministic item per backend (newest `observed_at`).
Deploy this host v51 before publishing the Bot module that declares
`min_backend_version: 51`.
Todo 4912 bumps 51 to 52: `chat_get` also returns `backend` (the chat's stored
backend, nullable) and `provider_route` (the provider name the chat currently
resolves to, nullable), so a module can verify which provider actually served
a chat. A field addition; deploy this host v52 before publishing the Benchmark
module that declares `min_backend_version: 52`.
Todo 4906 bumps 52 to 53: owner-bound `flat_subscription_fees` returns the
request owner's validated `model_pricing.flat_subscriptions` source→monthly fee
(USD) mapping, so a module can display configured subscription prices without
reading host preferences. Deploy this host v53 before publishing the Bot module
that declares `min_backend_version: 53`.
Todo 4918 bumps 53 to 54: owner-bound `flat_subscription_monthly_usage` returns
the current deployment-timezone calendar month's subscription usage as
`provider → total_tokens`, omitting providers with no usage row, so modules can
show subscription monthly usage beside the configured fee. Todo 5146 keeps the
same capability shape but derives it from `model_usage_window` day rows instead
of the removed flat snapshot table. Deploy this host v54 before publishing the
Bot module that declares `min_backend_version: 54`; the bot bundle publishes
after the host (todo 4918).
Todo 4610 bumps 54 to 55: owner-bound `gateway_send` sends one owner-bound
gateway message with `message_type="checkin"` forced on the delivery ledger,
and `gateway_delivery_status` reads the owner's delivery row by id so the
checkin module can reconcile sent/queued/deferred/failed/expired outcomes
without touching host tables. Deploy this host v55 before publishing the
checkin module that declares `min_backend_version: 55`.
Todo 4959 bumps 55 to 56: `chat_list` accepts optional `identity` (a root
Manager identity: `general` or a module slug) and its rows carry
`manager_identity` (effective identity, `""` for non-root chats) and
`manager_tag` (canonical `y-agent-<slug>` tag, `""` for general/non-root);
`tag` now matches a tag on the chat's trace todo OR on the chat itself.
`chat_get` also returns `manager_identity` and `manager_tag`. Todo 4967 drops
the transient `handoff_to` field from this contract; no version bump because
the field is optional and chat stops reading it. Deploy this host v56 before
publishing the chat module that declares `min_backend_version: 56`.
Todo 4974 bumps 56 to 57: `chat_get` also returns `backend_version` (the
creation-time version pin, nullable) and `backend_version_launched` (the
version the worker probed on the node at launch, nullable), so the Benchmark
module can verify which dsh version actually served a chat. A field addition;
apply `migration/4974_chat_backend_version.sql` before deploying this host v57,
then publish the Benchmark module that declares `min_backend_version: 57`.
Todo 4988 bumps 57 to 58: `chat_list` accepts optional `include_linked` (with
`trace_id`, also returns chats associated to that todo through
`chat_todo_link`, default semantics unchanged) and its rows carry `origin`
(the chat's imported archive provenance, empty for ordinary chats) and
`read_only` (whether `origin` is an imported archive origin). Deploy this host
v58 before publishing the chat module that requests `include_linked` and
renders the badges; that module declares `min_backend_version: 58`.
Todo 5000 bumps 58 to 59: `chat_list` rows drop `unread`; attention is binary
(`needs_attention` / `none`). Publish the chat/todo modules that stop reading
`unread` before deploying this host v59: they keep `min_backend_version: 58`
(an older module ignores a missing `unread` on a v59 host), while an older
module UI would still call the removed `/api/chat/read` and
`/api/chat/trace/read*` routes if the host deployed first.
Todo 5011 bumps 59 to 60: the tag-carrier module contract adds
`POST /tag-carriers/<type>/search` with body `{query, limit}` (limit 1..6) and
response `{items: [{id, title}]}`, over the existing owner-bound
`published_module_json` capability. The host reference picker calls it from
`/api/reference/search` and degrades any module failure to an empty list. No
new host capability function is added; the version bump records the new module
route contract. Deploy this host v60 before publishing the carrier modules
(search) and the chat module (which declares `min_backend_version: 60`).
Todo 5036 bumps 60 to 61: the English vocabulary contract drops the scan flow
(`POST /api/english/vocab/seed`, the tier/`max_rank` scan query, and tier
progress in `/stats`) and adds spaced review over the Unknown queue:
`GET /api/english/vocab/review` returns due cards and
`POST /api/english/vocab/review/grade` records `again|good|easy|known`;
`/stats` becomes a review summary. The review timestamps
(`review_due_unix`, `reviewed_at_unix`, `next_due_unix`) use the host-wide
13-digit unix millisecond convention. Apply `migration/5036_english_word_review.sql`
before deploying this host v61, then publish the English module that declares
`min_backend_version: 61`.
Todo 5036 also bumps 61 to 62: each English word caches a bilingual definition
(`definition_en`, `definition_zh`, `definition_generated_at_unix`; the
generated-at timestamp is a 13-digit unix millisecond value).
`POST /api/english/vocab/review/definition` with body `{word_id}` returns the
cached word DTO, or lazily generates and saves the definition through the
owner's `inline` bot (502 without writing on a missing bot, model or parse
failure); review and list word DTOs carry the three fields. Apply
`migration/5036_english_word_definition.sql` before deploying this host v62,
then publish the English module that declares `min_backend_version: 62`.
Todo 5051 bumps 62 to 63: Manager identities unify on bare registered tag
names (`@default` for the default Manager or any vocabulary tag; `general` is
an ordinary tag; module names equal their tag). For tag Manager rows
`chat_list` and `chat_get` return the same bare tag as both
`manager_identity` and `manager_tag` (the default Manager keeps `manager_tag`
empty, non-root keeps `""`), and `identity` filters all rows of that tag
identity. Every root Manager session sets `skill='manager'`; worker launches
export `Y_MANAGER_IDENTITY=@default` with no `Y_MANAGER_TAG` for the default
Manager, and both `Y_MANAGER_TAG=<tag>` and `Y_MANAGER_IDENTITY=<tag>` for tag
Managers, with runtime `tag-manager`/`module-manager` -> `manager` skill
aliases for legacy rows. Deploy this host v63 before publishing the chat/tag
modules that declare `min_backend_version: 63`.
Todo 5048 bumps 63 to 64: tag vocabulary gains a single-parent hierarchy
(`tag_vocabulary.parent_id`, migration/5048_tag_vocabulary_parent.sql).
`tag_list_vocabulary` rows add `parent` (the parent tag spelling or null).
New owner-bound `tag_set_vocabulary_parent(user_id, tag, parent=None)` sets or
clears one tag's parent (`parent=None` clears), rejecting unknown tags,
self-parenting and cycles; cross-owner parents are rejected. Exact tag reads
already expand to all descendants by default: `tag_get`,
`tag_ids_for_exact_tag`, host carrier `--tag` filters and chat/email tag
filters include child tags and de-duplicate a carrier tagged with both parent
and child; legacy `--prefix` stays unchanged. Deploy this host v64 before
publishing the tag module that declares `min_backend_version: 64`.
Todo 5068 bumps 64 to 65: `tag_get` hydrates each carrier type with the fields
its native list row needs (batch queries per type, missing rows stay bare
`{"id"}`): todo adds `status`, `priority`, `due_date`, `pinned`, `updated_at`;
note adds `updated_at`; entity adds `type`; chat adds sidebar row fields
(`role`, `skill`, `bot_name`, `trace_id`, `routine_id`, `routine_name`,
`backend`, `execution_target`, `origin`, `status`, `needs_attention`,
`created_at`, `updated_at`); calendar_event adds `start_time`, `end_time`,
`all_day`, `source`, `timezone`; reminder adds `remind_at`, `status`; routine
adds `enabled`, `last_run_status`, `last_run_at`; link adds `link_id`, `url`,
`base_url`, `timestamp`, `source`, `source_feed_id`, `download_status`,
`content_key`; email adds `from_addr`, `date`, `tags`, `snippet` (plain text,
at most 200 characters; subject stays in `title`). Deploy this host v65 before
publishing the tag module that declares `min_backend_version: 65`; roll the
tag module back before lowering the host below v65.
Todo 5084 bumps 65 to 66: `GET /api/chat/messages/snapshot` adds a
`references` map (`"<entity_type>:<id>"` -> bool) for host-DB-decidable
references extracted from user/assistant message text (note path candidates
that miss the DB are omitted for the client's batched check), and
`POST /api/reference/exists/batch` resolves up to 200 unique
`{entity_type, id}` references in one call, batching host SQL per type, one
node stat for note file candidates and one resolve per module carrier type
(ids chunked at 200). Deploy this host v66 before publishing the chat and
file modules that declare `min_backend_version: 66`; roll those modules back
before lowering the host below v66.
Todo 5116 bumps 66 to 67: `GET /api/chat/messages/snapshot` embeds a `detail`
object with the same shape as `GET /api/chat/detail`, and accepts
`include_references=false` (default true) to skip synchronous reference
extraction and resolution and return `references: {}`. Clients open with the
snapshot alone and verify references asynchronously through the batched
existence route. Deploy this host v67 before publishing the chat module that
declares `min_backend_version: 67`; roll that module back before lowering the
host below v67.
Todo 5146 bumps 67 to 68: the `/api/usage/*` window payload replaces the
derived `provider` (model vendor) with `provider` (routing provider) and
`model_vendor` (derived model vendor), adds `backend`, and keeps `source` as a
transitional alias of `provider` until the Bot module v68 is published; the
model-activity panel route and the usage sync endpoint are retired, and the
v54 `flat_subscription_monthly_usage` capability now folds the current month's
day windows instead of the removed flat snapshot table. Deploy this host v68
before publishing the Bot module that declares `min_backend_version: 68`.
Todo 5162 bumps 68 to 69: `model_pricing.flat_subscriptions.<source>` gains
optional `started_at` (`YYYY-MM-DD`, deployment-timezone local date); the v54
`flat_subscription_monthly_usage` capability only folds day windows on or after
that date, and new owner-bound `flat_subscription_starts` returns
`{source: started_at}` for configured entries so the Provider page can prorate
cost and filter speed rows. Deploy this host v69 before publishing the Bot
module that declares `min_backend_version: 69`.
Todo 5250 bumps 69 to 70: `GET /api/reference/types` adds `label` and
`label_zhs` to every type row (null for host types; the active module
version's published `label` / `label_zhs` for module carriers) so reference
surfaces share one localized display-name source. Deploy this host v70 before
publishing the chat module that declares `min_backend_version: 70`.
Todo 5267 bumps 70 to 71: owner-bound, read-only `calendar_events(user_id, *,
tag=None, from_=None, to=None, limit=200)` returns `{events, truncated}` for
the owner's active calendar events, reusing the calendar list semantics (tag
descendant expansion, `from`/`to` date filtering) with a 1..500 limit and a
whitelisted event dict without `user_id`. Deploy this host v71 before
publishing the Travel module that declares `min_backend_version: 71`; roll
Travel back before lowering the host below v71.
Todo 5274 bumps 71 to 72: `chat_list` accepts optional
`include_entry_history`; with `role="entry"` it returns every historical entry
row (ordered by updated_at desc) instead of only the latest one, while the
default stays latest-only and other roles ignore the flag. Deploy this host v72
before publishing the chat module that declares `min_backend_version: 72`.
"""

from __future__ import annotations

import asyncio
import math
import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterator, List, Optional

from sqlalchemy.orm import Session

from storage.project_key import ProjectKeyError as ProjectKeyError, normalize_project_key as normalize_project_key
from storage.util.singleflight import coalesce

if TYPE_CHECKING:
    from storage.dto.bot import BotConfig

BACKEND_CONTRACT_VERSION = 72

# Wall-clock budget for the wake="nowait" readiness check (todo 3777).
NOWAIT_BUDGET_SECONDS = 1.0

# Table.info key marking a table a module *references* but does not own — the
# host kernel tables its foreign keys point at (D4 allows `user_id -> user.id`).
# A module must declare such a table in its own MetaData or SQLAlchemy cannot
# resolve the ForeignKey (sorted_tables / CreateTable both raise), but the host
# tooling that reads `<pkg>.entities.metadata` (publish preflight,
# `y module schema-sql`) skips it: the module neither owns its schema nor may
# create it.
EXTERNAL_TABLE_INFO_KEY = "module_external"


def is_external_table(table) -> bool:
    """True when `table` is a reference stub for a table the module does not own."""
    return bool((table.info or {}).get(EXTERNAL_TABLE_INFO_KEY))


def owned_tables(metadata):
    """The tables a module actually owns, in dependency order."""
    return [table for table in metadata.sorted_tables if not is_external_table(table)]


def cli_user_id() -> int:
    """The resolved acting user for the CLI half of a module (`y <slug> …`).

    The API half reads `request.state.user_id`; the CLI half has no request, so
    the host resolves the same identity from `Y_USER_ID` / the default account.
    Kept here so module CLI code never imports a host service directly.
    """
    from storage.service.user import get_cli_user_id

    return get_cli_user_id()


class ModuleHostError(Exception):
    """Base class for host-capability failures surfaced to module code."""


class ModuleHostAuthError(ModuleHostError):
    """run_vm_command was asked to act for a user other than the authenticated
    request's owner. Module code must never steer VM execution at an arbitrary
    user-chosen identity (review finding 2)."""


class ModuleTagUnavailableError(ModuleHostError):
    """The requested module carrier has no current authorized claim."""


class ModuleVmAsleepError(ModuleHostError):
    """A no-wake command refused an EC2 VM that is not running."""


class ModuleVmWakingError(ModuleVmAsleepError):
    """A nowait command found the EC2 VM not yet SSH-ready; wake was requested."""

    def __init__(self, message: str = "the selected EC2 VM is waking up", retry_after: int = 2):
        super().__init__(message)
        self.retry_after = retry_after


class ModuleVmNotConfiguredError(ModuleHostError):
    """The authenticated owner has no VM configured, or a chat-only node was
    named on the generic default-only path, so a VM command cannot run.
    There is deliberately NO fallback to another (e.g. the global default)
    user's VM: falling back would hand that account command execution on it."""


# The user_id owning the in-flight authenticated module request. Set by the
# dispatcher for the duration of a backend-module request; run_vm_command reads
# it so a caller-chosen user_id can never pick a different owner's VM.
_request_owner: ContextVar[Optional[int]] = ContextVar(
    "module_request_owner", default=None
)


def bind_request_owner(user_id: int):
    """Bind the authenticated owner for the current request; returns the token
    to pass to reset_request_owner. Run within a request to context-vars so
    handler tasks spawned by FastAPI inherit it."""
    return _request_owner.set(user_id)


def reset_request_owner(token) -> None:
    _request_owner.reset(token)


@contextmanager
def request_owner(user_id: int) -> Iterator[None]:
    token = bind_request_owner(user_id)
    try:
        yield
    finally:
        reset_request_owner(token)


@contextmanager
def session() -> Iterator[Session]:
    """Yield a host DB session with the same commit-on-clean-exit contract as get_db().

    Nested use inside an already-open session is *not* a savepoint: each call
    opens its own session and commits on clean exit, exactly like get_db().
    """
    from storage.database.base import get_db

    with get_db() as db:
        yield db


async def run_vm_command(
    user_id: int,
    vm_name: Optional[str],
    argv: list[str],
    *,
    timeout: float = 30,
    work_dir: Optional[str] = None,
    stdin: Optional[str] = None,
    wake: bool | str = True,
    activity: bool = True,
) -> str:
    """Run argv on the authenticated owner's default VM (local when no api_token).

    argv is a list, never a shell string. The host shell-quotes each element
    on the SSH path. The user_id must equal the authenticated request's owner
    (bound by the dispatcher): a caller-chosen different id is rejected, and
    the VM is resolved strictly for that user with no default-user fallback
    (review finding 2). VM config is resolved strictly for the owner with no
    fallback to another user's VM. Generic execution is default-only: a
    chat-only node name raises ModuleVmNotConfiguredError instead of resolving
    its inherited-key row (which may have an empty api_token and must never be
    read as local execution). `work_dir` overrides the configured directory
    when provided; `stdin` is passed without placing bytes in argv. Raises a
    typed error on a non-zero local or SSH exit status (or timeout); callers
    decide how to surface it. `wake=False` probes the owner's EC2 state
    off-loop when last_up is stale and raises ModuleVmAsleepError unless running,
    then skips the wake prelude. Fresh last_up skips the probe, like the wake
    path. A default VM without an SSH key executes locally. A stop after
    confirmation still fails through the command timeout; it never falls back
    to waking. `wake="nowait"` never blocks on a wake: a stale EC2 VM that is
    stopped is started once, one that is running gets a single short SSH probe,
    and any not-ready outcome (including exceeding the 1s wall-clock budget)
    raises ModuleVmWakingError (retry_after seconds) instead of waiting.
    `activity=False` (todo 4754) skips the `vm_config.last_active_at` renewal:
    a scheduled routine is not user activity and must not hold the node awake.
    """
    if not argv:
        raise ValueError("argv must be a non-empty list")
    if not all(isinstance(part, str) for part in argv):
        raise TypeError("argv elements must be strings")

    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"run_vm_command user_id={user_id} does not match the authenticated "
            f"request owner (bound={owner}); VM execution is request-bound"
        )

    # Lazy: keeps paramiko/boto3/cryptography off the import path of this module.
    from storage.service import vm_config as vm_service

    canonical = vm_service.normalize_node_name(vm_name)
    if canonical != vm_service.DEFAULT_NODE:
        raise ModuleVmNotConfiguredError(
            f"generic VM commands run on the default node only; "
            f"node {canonical!r} is chat-only"
        )
    vm_config = vm_service.get_config(user_id, canonical)
    if vm_config is None:
        raise ModuleVmNotConfiguredError(
            f"no VM configured for owner {user_id} (vm={canonical})"
        )
    if not getattr(vm_config, "enabled", True):
        raise ModuleVmNotConfiguredError(f"default node is disabled: {canonical}")

    from agent.vm_command import execute_vm_command

    if wake == "nowait":
        from agent.ec2_wake import request_wake_or_probe
        from agent.tools.ssh_exec import _offload

        # Hard wall-clock cap: the worker thread keeps its own short EC2/SSH
        # timeouts, but the caller is answered within the budget regardless.
        try:
            ready = await asyncio.wait_for(
                _offload(request_wake_or_probe, vm_config, activity=activity),
                NOWAIT_BUDGET_SECONDS,
            )
        except asyncio.TimeoutError:
            ready = False
        if not ready:
            raise ModuleVmWakingError()
    elif not wake:
        from agent.ec2_wake import _is_stale, is_vm_asleep
        from agent.tools.ssh_exec import _offload

        if _is_stale(vm_config.last_up) and await _offload(is_vm_asleep, vm_config):
            raise ModuleVmAsleepError("the selected EC2 VM is not running")

    return await execute_vm_command(
        vm_config,
        list(argv),
        stdin=stdin,
        timeout=timeout,
        work_dir=work_dir,
        check=True,
        wake=wake,
        activity=activity,
    )


# ---------------------------------------------------------------------------
# v4 file control-plane capability
#
# The file module may ask only which of the authenticated owner's notes block a
# content-key rename. It never receives a note service or generic table access.
# ---------------------------------------------------------------------------


def note_list_at_path(user_id: int, content_key: str) -> list[dict[str, str]]:
    """Return owner-scoped note path blockers as plain dictionaries."""
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"note path lookup for user_id={user_id} does not match the "
            f"authenticated request owner (bound={owner}); note access is request-bound"
        )
    from storage.service import note as note_service

    return [
        {"content_key": note.content_key}
        for note in note_service.list_notes_at_path(user_id, content_key)
    ]


# ---------------------------------------------------------------------------
# v2 bot-config capability
#
# A narrow, request-bound store over host-owned BotConfig values (plan-3028).
# The bot module is a hybrid control-plane module: bot_config stays a host
# kernel table (the worker dispatch hot path reads it), so the module manages
# it through this capability instead of importing the host service or
# repository directly. No repositories, raw sessions, entities, or generic
# host-table access are exposed.
# ---------------------------------------------------------------------------


def user_is_admin(user_id: int) -> bool:
    """Read the authenticated request owner's admin marker."""
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError("admin marker is restricted to the authenticated request owner")
    from storage.service import user as user_service

    return user_service.is_admin(user_id)


def _require_channel_owner(user_id: int) -> None:
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError("channel operation is restricted to the authenticated request owner")


def channel_list(user_id: int) -> dict:
    _require_channel_owner(user_id)
    from storage.service.channel import list_channels

    return list_channels(user_id)


def channel_unbind(user_id: int, channel: str) -> dict:
    _require_channel_owner(user_id)
    from storage.service.channel import ChannelError, unbind

    try:
        return unbind(user_id, channel)
    except ChannelError as exc:
        if exc.status == 403:
            raise ModuleHostAuthError(exc.detail) from exc
        raise


def _require_bot_config_owner(user_id: int) -> None:
    """Refuse a bot-config operation acting for anyone but the request owner.

    Mirrors run_vm_command's review-finding-2 guard: a module must not read or
    overwrite another user's bot configuration (which carries API keys). Only
    the authenticated owner bound by the dispatcher may be passed.
    """
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"bot-config operation for user_id={user_id} does not match the "
            f"authenticated request owner (bound={owner}); bot config is request-bound"
        )


def _bot_service(user_id: int):
    """Guard the caller belongs to the request owner, then return the host
    bot-config service. Import is after the guard (like run_vm_command), so a
    rejected call never pays the import."""
    _require_bot_config_owner(user_id)
    from storage.service import bot_config as bot_service

    return bot_service


def bot_tier_pools(configs: list[BotConfig], auth_mode: str = "relay") -> dict[str, list[str]]:
    """Pure viable tier-pool projection (v29); auth-mode selection added in v31."""
    from agent.config import bot_tier_pools as project_pools

    return project_pools(configs, auth_mode=auth_mode)


def bot_config_list(user_id: int) -> list[BotConfig]:
    """All bot-config values owned by `user_id`, as plain BotConfig values."""
    return _bot_service(user_id).list_configs(user_id)


def bot_config_get(user_id: int, name: str = "default") -> Optional[BotConfig]:
    """A single bot-config value by name, or None when the owner has none by that name."""
    return _bot_service(user_id).get_config(user_id, name)


def bot_config_upsert(user_id: int, config: BotConfig) -> BotConfig:
    """Insert or fully replace a bot-config value (keyed by `config.name`).

    The caller composes the full BotConfig it wants persisted; the host
    persists it and returns the same value (matching the host service's
    add_config contract).
    """
    return _bot_service(user_id).add_config(user_id, config)


def bot_config_delete(user_id: int, name: str) -> bool:
    """Delete a bot-config value (except non-pointer "default"); returns False when it did not exist."""
    return _bot_service(user_id).delete_config(user_id, name)


def bot_config_set_enabled(user_id: int, name: str, enabled: bool) -> bool:
    """Enable or disable a bot-config value; returns False when it did not exist."""
    return _bot_service(user_id).set_enabled(user_id, name, enabled)


def bot_config_set_effort_capability(user_id: int, name: str, levels: Optional[list[str]], evidence: Optional[str]) -> bool:
    """Declare configuration-bound effort levels, or clear with levels=None (v27)."""
    return _bot_service(user_id).set_effort_capability(user_id, name, levels, evidence)


def bot_config_set_subscription_tiers(user_id: int, name: str, tiers: Optional[dict[str, Optional[float]]]) -> bool:
    """Declare subscription tier membership and weights, or clear with None (v32)."""
    return _bot_service(user_id).set_subscription_tiers(user_id, name, tiers)


def bot_config_set_sub_ref(user_id: int, name: str, target: Optional[str]) -> bool:
    """Set or clear a pointer bot's subscription ref. None clears (v33)."""
    return _bot_service(user_id).set_sub_ref(user_id, name, target)


def bot_config_rename(user_id: int, old_name: str, new_name: str) -> bool:
    """Rename a bot-config value, preserving the host's `chat.bot_name` cascade.

    Must go through the host service (not a bare repository update) so
    bot_config.ref_bot_name pointers and host-owned chat.bot_name stay in sync.
    """
    return _bot_service(user_id).rename_config(user_id, old_name, new_name)


# ---------------------------------------------------------------------------
# v3 chat control-plane capability
#
# Request-bound browsing and sharing over host-owned chat state. The worker and
# host routes keep owning chat persistence; modules receive plain dictionaries,
# never repositories, sessions, or entities.
# ---------------------------------------------------------------------------


def _require_chat_owner(user_id: int) -> None:
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"chat operation for user_id={user_id} does not match the "
            f"authenticated request owner (bound={owner}); chat access is request-bound"
        )


async def chat_list(
    user_id: int,
    *,
    limit: int = 50,
    query: Optional[str] = None,
    offset: int = 0,
    trace_id: Optional[str] = None,
    include_linked: Optional[bool] = None,
    include_entry_history: Optional[bool] = None,
    topic: Optional[str] = None,
    role: Optional[str] = None,
    skill: Optional[str] = None,
    tier: Optional[str] = None,
    bot_name: Optional[str] = None,
    status: Optional[str] = None,
    routine_id: Optional[str] = None,
    routine_name: Optional[str] = None,
    routine_only: Optional[bool] = None,
    identity: Optional[str] = None,
    tag: Optional[str] = None,
    trace_tag: Optional[str] = None,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    created_on: Optional[str] = None,
    created_from: Optional[str] = None,
    created_to: Optional[str] = None,
    updated_on: Optional[str] = None,
    updated_from: Optional[str] = None,
    updated_to: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_order: Optional[str] = None,
) -> list[dict[str, Any]]:
    """List chats owned by the authenticated request owner as plain dictionaries.

    Optional `sort_by` / `sort_order` (v7) select the closed server-side order:
    sort_by is `updated_at` or `created_at`, sort_order is `asc` or `desc`,
    defaulting to updated_at + desc. Unknown values raise ValueError.
    `tag` (v46) and `trace_tag` (v45, retained alias) both match an exact tag on
    the todo of the chat's trace or on the chat itself; one storage predicate
    backs both, so they are not separate filters. `identity` (v56, tag-unified
    in v63) filters a Manager tag identity's rows (active and historical).
    `include_linked` (v58) with `trace_id` also returns chats linked to that
    todo through `chat_todo_link`. `include_entry_history` (v72) with
    `role="entry"` returns every historical entry row instead of only the
    latest one; ignored for other roles.
    """
    _require_chat_owner(user_id)
    from storage.service import chat as chat_service
    from storage.service.resume_gate import IMPORTED_ORIGINS

    key = (
        "chat_list",
        user_id,
        limit,
        query,
        offset,
        trace_id,
        bool(include_linked),
        bool(include_entry_history),
        topic,
        role,
        skill,
        tier,
        bot_name,
        status,
        routine_id,
        routine_name,
        routine_only,
        identity,
        tag,
        trace_tag,
        on,
        from_,
        to,
        created_on,
        created_from,
        created_to,
        updated_on,
        updated_from,
        updated_to,
        sort_by,
        sort_order,
    )

    async def load() -> list[dict[str, Any]]:
        chats = await chat_service.list_chats(
            user_id,
            limit=limit,
            query=query,
            offset=offset,
            trace_id=trace_id,
            include_linked=bool(include_linked),
            include_entry_history=bool(include_entry_history),
            topic=topic,
            role=role,
            skill=skill,
            tier=tier,
            bot_name=bot_name,
            status=status,
            routine_id=routine_id,
            routine_name=routine_name,
            routine_only=routine_only,
            identity=identity,
            tag=tag,
            trace_tag=trace_tag,
            on=on,
            from_=from_,
            to=to,
            created_on=created_on,
            created_from=created_from,
            created_to=created_to,
            updated_on=updated_on,
            updated_from=updated_from,
            updated_to=updated_to,
            sort_by=sort_by,
            sort_order=sort_order,
        )
        return [
            {
                "chat_id": chat.chat_id,
                "title": chat.title,
                "created_at": chat.created_at,
                "updated_at": chat.updated_at,
                "topic": chat.topic,
                "role": chat.role,
                "skill": chat.skill,
                "trace_id": chat.trace_id,
                "routine_id": chat.routine_id,
                "routine_name": chat.routine_name,
                "backend": chat.backend,
                "bot_name": chat.bot_name,
                "tier": chat.tier,
                "execution_target": chat.execution_target,
                "status": chat.status,
                "needs_attention": chat.needs_attention,
                "manager_identity": chat.manager_identity,
                "manager_tag": chat.manager_tag,
                "origin": chat.origin,
                "read_only": chat.origin in IMPORTED_ORIGINS,
            }
            for chat in chats
        ]

    return await coalesce(key, load)


def _chat_provider_route(user_id: int, chat) -> Optional[str]:
    """Resolved provider route name for one chat, or None without routes."""
    if not chat.bot_name:
        return None
    from storage.service import bot_config as bot_service
    from storage.service.llm_routing import chat_provider_route

    config = bot_service.get_config(user_id, chat.bot_name)
    return chat_provider_route(config, chat.id, chat.provider_route, chat.backend)


async def chat_get(user_id: int, chat_id: str) -> Optional[dict[str, Any]]:
    """Get one owner-scoped chat's browser content, or None when it is absent."""
    _require_chat_owner(user_id)
    from storage.service import chat as chat_service

    async def load() -> Optional[dict[str, Any]]:
        chat = await chat_service.get_chat(user_id, chat_id)
        if chat is None:
            return None
        manager_identity = chat_service.effective_manager_identity(chat)
        provider_route = await asyncio.to_thread(_chat_provider_route, user_id, chat)
        return {
            "chat_id": chat.id,
            "messages": [message.to_dict() for message in chat.messages],
            "create_time": chat.create_time,
            "update_time": chat.update_time,
            "backend": chat.backend,
            "backend_version": chat.backend_version,
            "backend_version_launched": chat.backend_version_launched,
            "provider_route": provider_route,
            "manager_identity": manager_identity,
            "manager_tag": chat_service.manager_identity_tag(manager_identity),
        }

    return await coalesce(("chat_get", user_id, chat_id), load)


async def chat_message_bounds(
    user_id: int, chat_ids: list[str], limit: int = 200,
) -> dict[str, dict[str, Any]]:
    """Return the first and last transcript timestamps for owned chats only."""
    _require_chat_owner(user_id)
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    if not isinstance(chat_ids, (list, tuple)) or len(chat_ids) > limit:
        raise ValueError("expected a bounded list of chat IDs")
    if any(not isinstance(key, str) or not key or "\0" in key for key in chat_ids):
        raise ValueError("expected nonempty chat IDs")
    if not chat_ids:
        return {}
    from storage.service import chat as chat_service

    return await asyncio.to_thread(chat_service.chat_message_bounds, user_id, list(chat_ids))


async def chat_voice_take_links(
    user_id: int, take_ids: list[str],
) -> dict[str, dict[str, Any]]:
    """Return the inbound message each owned voice take produced, keyed by take id.

    Batched to the Voice list page size (100). A take with no message is
    absent from the result. The message body is never returned, only the chat
    id and title, the message id and its time.
    """
    _require_chat_owner(user_id)
    if not isinstance(take_ids, (list, tuple)) or len(take_ids) > 100:
        raise ValueError("expected a bounded list of take IDs")
    if any(not isinstance(key, str) or not key or "\0" in key for key in take_ids):
        raise ValueError("expected nonempty take IDs")
    if not take_ids:
        return {}
    from storage.service import chat as chat_service

    return await asyncio.to_thread(chat_service.voice_take_links, user_id, list(take_ids))


async def chat_create_share(
    user_id: int,
    chat_id: str,
    *,
    message_id: Optional[str] = None,
    password: Optional[str] = None,
    generate_password: bool = False,
) -> dict[str, str]:
    """Create an owner-scoped chat share and optionally protect it with a password."""
    _require_chat_owner(user_id)
    from storage import share_password as sp
    from storage.service import chat as chat_service

    generated_password, password_hash = sp.resolve_password(password, generate_password)

    share_id = await chat_service.create_share(
        user_id, chat_id, message_id, password_hash=password_hash
    )
    result = {"share_id": share_id}
    if generated_password is not None:
        result["password"] = generated_password
    return result


# ---------------------------------------------------------------------------
# v5 note control-plane capability
#
# Request-bound browsing and authoring over host-owned note /
# note_todo_relation state (plan-3071). Share routes, S3 snapshots, and the
# content-path authority stay host-only; modules receive plain dictionaries
# and never repositories, sessions, or entities. content_key writes enforce
# the home-escape invariant here so a module cannot store an escaping key.
# ---------------------------------------------------------------------------


class ModuleHostValidationError(ModuleHostError):
    """A module capability rejected caller input that violates a host invariant."""


def _require_note_owner(user_id: int) -> None:
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"note operation for user_id={user_id} does not match the "
            f"authenticated request owner (bound={owner}); note access is request-bound"
        )


def _agent_home() -> Path:
    return Path(os.environ.get("Y_AGENT_HOME", str(Path.home()))).resolve()


def _validate_content_key(content_key: str) -> None:
    """Reject a content_key that escapes Y_AGENT_HOME (todo 3041 / plan-3071 D2)."""
    home = _agent_home()
    path = (home / content_key).resolve()
    if home != path and home not in path.parents:
        raise ModuleHostValidationError("Invalid content key")


def _note_to_dict(note) -> dict[str, Any]:
    return note.to_dict()


def note_list(
    user_id: int,
    *,
    limit: int = 50,
    offset: int = 0,
    include_deleted: bool = False,
    tag: Optional[str] = None,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    created_on: Optional[str] = None,
    created_from: Optional[str] = None,
    created_to: Optional[str] = None,
    updated_on: Optional[str] = None,
    updated_from: Optional[str] = None,
    updated_to: Optional[str] = None,
) -> list[dict[str, Any]]:
    """List notes owned by the authenticated request owner as plain dictionaries."""
    _require_note_owner(user_id)
    from storage.service import note as note_service

    notes = note_service.list_notes(
        user_id,
        limit=limit,
        offset=offset,
        include_deleted=include_deleted,
        tag=tag,
        on=on,
        from_=from_,
        to=to,
        created_on=created_on,
        created_from=created_from,
        created_to=created_to,
        updated_on=updated_on,
        updated_from=updated_from,
        updated_to=updated_to,
    )
    return [_note_to_dict(note) for note in notes]


def note_get(
    user_id: int,
    note_id: str,
    *,
    include_deleted: bool = False,
) -> Optional[dict[str, Any]]:
    """Get one owner-scoped note, or None when it is absent."""
    _require_note_owner(user_id)
    from storage.service import note as note_service

    note = note_service.get_note(user_id, note_id, include_deleted=include_deleted)
    if note is None:
        return None
    return _note_to_dict(note)


def note_create(
    user_id: int,
    content_key: str,
    *,
    front_matter: Optional[Dict] = None,
) -> dict[str, Any]:
    """Create an owner-scoped note; rejects a home-escaping content_key."""
    _require_note_owner(user_id)
    _validate_content_key(content_key)
    from storage.service import note as note_service

    try:
        return _note_to_dict(note_service.create_note(user_id, content_key, front_matter=front_matter))
    except ValueError as exc:
        raise ModuleHostValidationError(str(exc)) from exc


def note_import(
    user_id: int,
    content_key: str,
    *,
    front_matter: Optional[Dict] = None,
) -> dict[str, Any]:
    """Import or refresh an owner-scoped note by content_key."""
    _require_note_owner(user_id)
    _validate_content_key(content_key)
    from storage.service import note as note_service

    try:
        return _note_to_dict(note_service.import_note(user_id, content_key, front_matter=front_matter))
    except ValueError as exc:
        raise ModuleHostValidationError(str(exc)) from exc


def note_update(
    user_id: int,
    note_id: str,
    *,
    content_key: Optional[str] = None,
    front_matter: Optional[Dict] = None,
) -> Optional[dict[str, Any]]:
    """Update an owner-scoped note; rejects a home-escaping content_key when provided."""
    _require_note_owner(user_id)
    if content_key is not None:
        _validate_content_key(content_key)
    from storage.service import note as note_service

    try:
        note = note_service.update_note(
            user_id, note_id, content_key=content_key, front_matter=front_matter
        )
    except ValueError as exc:
        raise ModuleHostValidationError(str(exc)) from exc
    if note is None:
        return None
    return _note_to_dict(note)


def note_delete(
    user_id: int,
    note_id: str,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Soft-delete an owner-scoped note; returns the host service's structured result.

    Callers map `{ok: False, ...}` to HTTP 409 themselves. The capability never
    raises for a guarded delete: the relation counts are the module's response body.
    """
    _require_note_owner(user_id)
    from storage.service import note as note_service

    return note_service.delete_note(user_id, note_id, force=force)


def note_list_by_todo(
    user_id: int,
    todo_id: str,
    *,
    include_deleted: bool = False,
) -> list[dict[str, Any]]:
    """List owner-scoped notes linked to a todo as plain dictionaries.

    Redundant relations (covered by an associated directory or a duplicate
    normalized key) are filtered out.
    """
    _require_note_owner(user_id)
    from storage.service import note as note_service
    from storage.service import note_todo_relation as relation_service

    note_ids = relation_service.list_visible_note_ids(user_id, todo_id)
    if not note_ids:
        return []
    notes = note_service.get_notes_by_ids(
        user_id, note_ids, include_deleted=include_deleted
    )
    return [_note_to_dict(note) for note in notes]


def note_relation_create(
    user_id: int,
    note_id: str,
    todo_id: str,
    prune: bool = False,
) -> dict[str, Any]:
    """Create an owner-scoped note↔todo relation; returns the structured result.

    `ok` is False for a `covered_by_dir` or `duplicate_key` rejection with
    `covering_key` naming the directory or kept key. A directory that covers
    existing file relations succeeds with them in `covered`; `prune=True`
    removes those covered relations in the same transaction.
    """
    _require_note_owner(user_id)
    from storage.service import note_todo_relation as relation_service

    return relation_service.create_relation_checked(
        user_id, note_id, todo_id, prune=prune
    )


def note_relation_check(
    user_id: int,
    todo_id: str,
    content_key: Optional[str] = None,
    note_id: Optional[str] = None,
) -> dict[str, Any]:
    """Preflight a relation without writing; accepts `content_key` or `note_id`."""
    _require_note_owner(user_id)
    from storage.service import note_todo_relation as relation_service

    try:
        return relation_service.check_relation(
            user_id, todo_id, content_key=content_key, note_id=note_id
        )
    except ValueError as exc:
        raise ModuleHostValidationError(str(exc)) from exc


def note_relation_prune(
    user_id: int,
    todo_id: Optional[str] = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Report redundant note-todo relations; deletes only when `apply=True`."""
    _require_note_owner(user_id)
    from storage.service import note_todo_relation as relation_service

    return relation_service.prune_redundant(user_id, todo_id=todo_id, apply=apply)


def note_relation_delete(user_id: int, note_id: str, todo_id: str) -> bool:
    """Delete an owner-scoped note↔todo relation; returns True when a row was removed."""
    _require_note_owner(user_id)
    from storage.service import note_todo_relation as relation_service

    return relation_service.delete_relation(user_id, note_id, todo_id)


def note_relations_by_todo(user_id: int, todo_id: str) -> list[str]:
    """Return the owner-scoped non-redundant note_ids linked to a todo."""
    _require_note_owner(user_id)
    from storage.service import note_todo_relation as relation_service

    return list(relation_service.list_visible_note_ids(user_id, todo_id))


def note_relations_by_note(user_id: int, note_id: str) -> list[str]:
    """Return the owner-scoped todo_ids linked to a note."""
    _require_note_owner(user_id)
    from storage.service import note_todo_relation as relation_service

    return list(relation_service.list_by_note(user_id, note_id))


# ---------------------------------------------------------------------------
# v8 tag control-plane capability (v9 enriches tag_get todo rows)
#
# Request-bound vocabulary, lookup, generic projection writes, and authoring-
# surface backfill over host-owned entity_tag state (plan-3164). The kernel
# keeps normalization, resolvers, hydration, and carrier filters; modules only
# receive plain JSON-safe dictionaries and never repositories or sessions.
# v9 (todo 3169) adds `updated_at_unix` on hydrated todo rows from tag_get so
# the tag module can sort by recency without imposing host display policy.
# ---------------------------------------------------------------------------


def _require_tag_owner(user_id: int) -> None:
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"tag operation for user_id={user_id} does not match the "
            f"authenticated request owner (bound={owner}); tag access is request-bound"
        )


def tag_list_vocabulary(user_id: int) -> list[dict[str, Any]]:
    """Owner-scoped vocabulary rows with direct usage counts.

    A durably created but never-attached tag (todo 3290) appears here with
    count 0, so this is no longer just distinct entity_tag values. Each row is
    {"tag", "count", "parent"}; count stays the direct usage count and parent
    is the single parent tag spelling or None (todo 5048).
    """
    _require_tag_owner(user_id)
    from storage.service import tag as tag_service

    return tag_service.list_vocabulary(user_id)


def tag_get(
    user_id: int,
    tag: str,
    *,
    prefix: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Hydrated owner-scoped tag lookup grouped by entity_type.

    Exact lookup expands the tag family to descendants and de-duplicates
    (todo 5048); prefix=True keeps the legacy prefix behavior.
    """
    _require_tag_owner(user_id)
    from storage.service import tag as tag_service

    return tag_service.get_by_tag(user_id, tag, prefix=prefix)


def tag_add(
    user_id: int,
    entity_type: str,
    entity_id: str,
    tags: List[str],
    *,
    require_existing: bool = True,
) -> dict[str, list[str]]:
    """Atomically add registered tags; False cannot enable implicit creation."""
    _require_tag_owner(user_id)
    from storage.service import tag as tag_service

    return {"added": tag_service.add_tags(user_id, entity_type, entity_id, tags)}


def tag_remove(
    user_id: int,
    entity_type: str,
    entity_id: str,
    tags: List[str],
) -> dict[str, list[str]]:
    """Remove projection tags for one owner-scoped entity; email entity IDs are thread keys."""
    _require_tag_owner(user_id)
    from storage.service import tag as tag_service

    removed = [
        tag
        for tag in tags
        if tag_service.remove_tag(user_id, entity_type, entity_id, tag)
    ]
    return {"removed": removed}


def tag_backfill(
    user_id: int,
    *,
    dry_run: bool = False,
    entity_types: Optional[List[str]] = None,
    limit: Optional[int] = None,
) -> dict[str, Any]:
    """Project pre-existing note/entity/todo authoring tags into entity_tag.

    The storage service envelope includes the internal integer user_id; strip it
    so the capability (and any module API that forwards it) never exposes a
    private DB identifier across the host boundary.
    """
    _require_tag_owner(user_id)
    from storage.service import tag as tag_service

    result = tag_service.backfill_tags(
        user_id,
        dry_run=dry_run,
        entity_types=entity_types,
        limit=limit,
    )
    return {
        "dry_run": result["dry_run"],
        "by_type": result["by_type"],
        "total_synced": result["total_synced"],
        "total_tag_rows": result["total_tag_rows"],
    }


# ---------------------------------------------------------------------------
# v11 tag rename/merge capability (todo 3219)
#
# Owner-bound plan + apply over coordinated authoring-field and entity_tag
# rewrites. The host owns the DB half; the module CLI owns on-disk front matter
# and confirmation. plan_hash is the fail-closed drift gate: the CLI echoes the
# hash from plan, and apply refuses on mismatch (409).
# ---------------------------------------------------------------------------


def tag_rename_plan(user_id: int, source: str, target: str) -> dict[str, Any]:
    """Compute an owner-scoped rename/merge plan; does not mutate."""
    _require_tag_owner(user_id)
    from storage.service import tag as tag_service

    return tag_service.plan_rename(user_id, source, target)


def tag_rename_apply(
    user_id: int,
    source: str,
    target: str,
    *,
    plan_hash: str,
) -> dict[str, Any]:
    """Apply an owner-scoped rename/merge; refuses on plan_hash mismatch."""
    _require_tag_owner(user_id)
    from storage.service import tag as tag_service

    return tag_service.apply_rename(
        user_id, source, target, plan_hash=plan_hash
    )


# ---------------------------------------------------------------------------
# v10 API latency monitoring capability
#
# The host owns request-bound capture and maintenance of its telemetry tables.
# Monitor receives only these fixed JSON-safe queries, never a session or a
# generic metrics/SQL interface.
# ---------------------------------------------------------------------------


def _api_latency_service(user_id: int):
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"API latency operation for user_id={user_id} does not match the "
            f"authenticated request owner (bound={owner}); monitoring is request-bound"
        )
    from storage.service.user import get_module_maintainer_user_id

    maintainer_id = get_module_maintainer_user_id()
    if maintainer_id is None or owner != maintainer_id:
        raise ModuleHostAuthError(
            "API latency monitoring is restricted to the configured module maintainer"
        )
    from storage.service import api_latency as latency_service

    return latency_service


def api_latency_summary(
    user_id: int,
    range_name: str = "24h",
    *,
    route: Optional[str] = None,
    method: Optional[str] = None,
    status_class: Optional[str] = None,
    completion: Optional[str] = None,
    module_slug: Optional[str] = None,
) -> dict[str, Any]:
    """Summary, exact/merged percentiles, and series for one closed range."""
    return _api_latency_service(user_id).summary(
        range_name,
        route=route,
        method=method,
        status_class=status_class,
        completion=completion,
        module_slug=module_slug,
    )


def api_latency_routes(
    user_id: int,
    range_name: str = "24h",
    *,
    min_samples: int = 20,
    limit: int = 50,
    method: Optional[str] = None,
    status_class: Optional[str] = None,
    completion: Optional[str] = None,
    module_slug: Optional[str] = None,
    sort_by: str = "p95_ms",
    sort_dir: str = "desc",
) -> dict[str, Any]:
    """Bounded route ranking for one closed range and allowlisted filters."""
    return _api_latency_service(user_id).routes(
        range_name,
        min_samples=min_samples,
        limit=limit,
        method=method,
        status_class=status_class,
        completion=completion,
        module_slug=module_slug,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )


def api_latency_events(
    user_id: int,
    range_name: str = "24h",
    *,
    route: Optional[str] = None,
    order: str = "recent",
    limit: int = 100,
    method: Optional[str] = None,
    status_class: Optional[str] = None,
    completion: Optional[str] = None,
    module_slug: Optional[str] = None,
) -> dict[str, Any]:
    """At most 100 sparse raw rows, only for raw-backed ranges."""
    return _api_latency_service(user_id).events(
        range_name,
        route=route,
        order=order,
        limit=limit,
        method=method,
        status_class=status_class,
        completion=completion,
        module_slug=module_slug,
    )


def api_latency_meta(user_id: int) -> dict[str, Any]:
    """Collection bounds, row volume, route cardinality, and rollup freshness."""
    return _api_latency_service(user_id).meta()


# ---------------------------------------------------------------------------
# v13 tag vocabulary-creation capability (todo 3290)
#
# Owner-bound durable registration of a canonical tag that can exist with zero
# entity_tag uses. The host owns normalization, syntax validation, and the
# idempotent/race-safe create; the module only forwards raw input and renders
# the returned canonical spelling.
# ---------------------------------------------------------------------------


def tag_create_vocabulary(user_id: int, tag: str, *, allow_unusual: bool = False) -> dict[str, Any]:
    """Normalize, validate, and idempotently register a canonical vocabulary tag.

    Returns {"tag": canonical, "created": bool}. Raises ValueError (a
    storage.service.tag.TagVocabularyError) on blank or syntactically invalid
    input; callers map that to HTTP 400.
    """
    _require_tag_owner(user_id)
    from storage.service import tag as tag_service

    return tag_service.create_vocabulary(user_id, tag, allow_unusual=allow_unusual)


def tag_delete_vocabulary(user_id: int, tag: str) -> dict[str, Any]:
    """Retire an exact, unused owner vocabulary spelling (backend contract v16).

    Returns {"tag": tag, "deleted": True}. Map TagVocabularyConflict to 409,
    other ValueError to 400, LookupError to 404, and PermissionError to 403.
    No membership or authored content is removed. A tag that still has child
    tags (todo 5048) raises TagVocabularyConflict (409).
    """
    _require_tag_owner(user_id)
    from storage.service import tag as tag_service

    return tag_service.delete_vocabulary(user_id, tag)


def tag_set_vocabulary_parent(
    user_id: int,
    tag: str,
    parent: Optional[str] = None,
) -> dict[str, Any]:
    """Set or clear (parent=None) one owner vocabulary tag's single parent.

    Backend contract v64 (todo 5048). Returns {"tag": canonical, "parent":
    parent_tag_or_None}; the parent must belong to the same owner. Raises
    ValueError on blank input, LookupError when either tag is not in the
    owner's vocabulary, and TagVocabularyConflict for a self-parent or cycle
    (map by class name without importing storage.*).
    """
    _require_tag_owner(user_id)
    from storage.service import tag as tag_service

    return tag_service.set_vocabulary_parent(user_id, tag, parent)


# ---------------------------------------------------------------------------
# v21 MCP connector capability (todo 3796)
#
# The host owns connector state, credential custody, OAuth, discovery and
# launch enforcement. The mcp module receives only these owner-bound and
# configured-maintainer-bound adapters, so a misconfigured module dispatch
# scope still cannot reach another owner's connectors. Inputs are public ids
# and closed typed values; outputs are sanitized dicts that never carry a
# token, secret, header value, grant or provider error text.
#
# Failures: a request owner / maintainer mismatch raises ModuleHostAuthError.
# A closed failure raises ValueError whose only argument is one of
# MCP_ERROR_CODES; the host's own message is never passed through.
# ---------------------------------------------------------------------------

MCP_ERROR_CODES = (
    "not_found", "stale_revision", "stale_discovery", "not_ready", "unsupported",
    "conflict", "invalid",
)
_MCP_INVALID = frozenset({"invalid_input", "oauth_state_invalid", "oauth_state_expired"})
_MCP_UNSUPPORTED = frozenset({"unsupported_oauth", "network_blocked"})


def _require_mcp_owner(user_id: int) -> None:
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"MCP operation for user_id={user_id} does not match the authenticated "
            f"request owner (bound={owner}); MCP connectors are request-bound"
        )
    from storage.service.user import get_module_maintainer_user_id

    maintainer_id = get_module_maintainer_user_id()
    if maintainer_id is None or owner != maintainer_id:
        raise ModuleHostAuthError(
            "MCP connectors are restricted to the configured module maintainer"
        )


def _mcp_code(err) -> str:
    if err.code == "not_found":
        return "not_found"
    if err.code == "conflict":
        return err.reason if err.reason in ("stale_revision", "stale_discovery") else "conflict"
    if err.code in _MCP_INVALID:
        return "invalid"
    if err.code in _MCP_UNSUPPORTED:
        return "unsupported"
    # Authorization, key and provider-side failures: the connector cannot do
    # this now; the recorded last-test / auth state carries the closed reason.
    return "not_ready"


def _mcp_call(user_id: int, fn, *args, **kwargs):
    _require_mcp_owner(user_id)
    from storage.service.mcp import McpError

    try:
        return fn(*args, **kwargs)
    except McpError as err:
        if err.code == "forbidden":
            raise ModuleHostAuthError(
                "MCP connectors are restricted to the configured module maintainer"
            ) from None
        raise ValueError(_mcp_code(err)) from None


def _mcp_connector(raw: dict[str, Any]) -> dict[str, Any]:
    """Host connector projection in the v21 capability shape."""
    out = dict(raw)
    last = out.pop("last_test", None) or {}
    out["last_test_status"] = last.get("status")
    out["last_test_error_code"] = last.get("error_code")
    out["last_test_at_unix"] = last.get("at_unix")
    out["catalog"] = out.pop("tools", [])
    # A string token, and only while the catalog belongs to the current identity.
    out["discovery_revision"] = str(raw["discovery_revision"]) if raw.get("validated") else None
    out["has_static_headers"] = raw.get("auth_mode") == "static" and bool(raw.get("auth_ready"))
    out["has_oauth_client"] = (raw.get("oauth") or {}).get("client_mode") == "manual"
    return out


def _mcp_discovery_revision(value: Any) -> int:
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 18:
        return int(value)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    raise ValueError("invalid")


def mcp_list(user_id: int) -> dict[str, Any]:
    """{"connectors": [...]}: every live connector of the owner."""
    from storage.service import mcp as svc

    rows = _mcp_call(user_id, svc.list_connectors, user_id)
    return {"connectors": [_mcp_connector(row) for row in rows]}


def mcp_get(user_id: int, connector_id: str) -> dict[str, Any]:
    from storage.service import mcp as svc

    return _mcp_connector(_mcp_call(user_id, svc.get_connector, user_id, connector_id))


def mcp_create(
    user_id: int,
    *,
    name: str,
    endpoint: Optional[str],
    auth_mode: Optional[str],
    preset: Optional[str],
) -> dict[str, Any]:
    """Create a disabled connector. preset "alphavantage" forces its endpoint."""
    from storage.service import mcp as svc

    return _mcp_connector(_mcp_call(
        user_id, svc.create_connector, user_id,
        name=name, endpoint=endpoint, auth_mode=auth_mode, preset=preset,
    ))


def mcp_update(
    user_id: int,
    connector_id: str,
    *,
    expected_config_revision: int,
    name: Optional[str] = None,
    endpoint: Optional[str] = None,
    auth_mode: Optional[str] = None,
) -> dict[str, Any]:
    """Rename, or change endpoint / auth mode (an identity change clears
    validation, approval, enablement and credentials)."""
    from storage.service import mcp as svc

    return _mcp_connector(_mcp_call(
        user_id, svc.update_connector, user_id, connector_id,
        expected_revision=expected_config_revision,
        name=name, endpoint=endpoint, auth_mode=auth_mode,
    ))


def mcp_set_enabled(
    user_id: int, connector_id: str, *, enabled: bool, expected_config_revision: int
) -> dict[str, Any]:
    """Desired state only; applies at the next process launch."""
    from storage.service import mcp as svc

    return _mcp_connector(_mcp_call(
        user_id, svc.set_enabled, user_id, connector_id,
        expected_revision=expected_config_revision, enabled=enabled,
    ))


def mcp_set_static_headers(
    user_id: int,
    connector_id: str,
    *,
    expected_config_revision: int,
    headers: Optional[dict[str, str]],
    clear: bool,
) -> dict[str, Any]:
    """Replace (headers, clear=False) or clear (headers=None, clear=True) the
    write-only static header credential."""
    _require_mcp_owner(user_id)
    if not isinstance(clear, bool) or clear != (headers is None):
        raise ValueError("invalid")
    from storage.service import mcp as svc

    return _mcp_connector(_mcp_call(
        user_id, svc.set_static_headers, user_id, connector_id,
        expected_revision=expected_config_revision, headers=headers,
    ))


def mcp_set_oauth_client(
    user_id: int,
    connector_id: str,
    *,
    expected_config_revision: int,
    client_id: Optional[str],
    client_secret: Optional[str],
    clear: bool,
) -> dict[str, Any]:
    """Store a manually registered OAuth client, or clear it (clear=True, both
    None) to use dynamic client registration. Either replaces the identity."""
    _require_mcp_owner(user_id)
    if not isinstance(clear, bool):
        raise ValueError("invalid")
    if clear and (client_id is not None or client_secret is not None):
        raise ValueError("invalid")
    if not clear and client_id is None:
        raise ValueError("invalid")
    from storage.service import mcp as svc

    return _mcp_connector(_mcp_call(
        user_id, svc.set_oauth_client, user_id, connector_id,
        expected_revision=expected_config_revision,
        client_id=client_id, client_secret=client_secret,
    ))


def mcp_connect(user_id: int, connector_id: str, *, redirect_uri: str) -> dict[str, Any]:
    """Start an OAuth authorization redirecting to the caller's loopback
    listener; `redirect_uri` must be exactly `http://127.0.0.1:<port>/callback`
    (port 1024..65535), else ValueError("invalid") before any network call.

    Returns {"authorization_url", "transaction_id", "expires_at_unix",
    "redirect_uri"}; never a token. Performs provider metadata discovery /
    registration over the network, so it blocks for up to the host egress
    deadline.
    """
    from agent.mcp import manager

    return dict(_mcp_call(user_id, manager.connect, user_id, connector_id, redirect_uri=redirect_uri))


def mcp_oauth_complete(
    user_id: int,
    connector_id: str,
    *,
    transaction_id: str,
    redirect_uri: str,
    state: Optional[str],
    code: Optional[str] = None,
    error: Optional[str] = None,
    iss: Optional[str] = None,
) -> dict[str, Any]:
    """Finish an authorization with the query the loopback listener received.

    Pass `state` / `code` / `error` / `iss` through unchanged (None when
    absent); never forward error descriptions. The host consumes the state
    (single use) bound to this owner, connector, transaction and redirect, and
    exchanges the code centrally. Returns {"outcome", "transaction_id",
    "connector_id"}; outcome is connected / denied / expired / invalid /
    failed / superseded. Blocks on the token exchange.
    """
    _require_mcp_owner(user_id)
    fields = {"state": state, "code": code, "error": error, "iss": iss}
    if not isinstance(transaction_id, str) or any(
            value is not None and not isinstance(value, str) for value in fields.values()):
        raise ValueError("invalid")
    from agent.mcp import manager
    from storage.service import mcp as svc

    _mcp_call(user_id, svc.validate_loopback_redirect, redirect_uri)
    _mcp_call(user_id, svc.connector_binding, user_id, connector_id)  # not_found before the state
    params = {key: value for key, value in fields.items() if value is not None}
    return dict(_mcp_call(user_id, manager.complete, user_id, connector_id, params,
                          transaction_id=transaction_id, redirect_uri=redirect_uri))


def mcp_oauth_status(user_id: int, connector_id: str, transaction_id: str) -> dict[str, Any]:
    """{"transaction_id", "connector_id", "status", "error_code",
    "expires_at_unix"}; status is pending / exchanging / succeeded / denied /
    failed / expired / superseded."""
    from storage.service import mcp as svc

    status = _mcp_call(user_id, svc.get_oauth_status, user_id, transaction_id)
    if status.get("connector_id") != connector_id:
        raise ValueError("not_found")
    return status


def mcp_discover_tools(user_id: int, connector_id: str) -> dict[str, Any]:
    """Authenticated tools/list only (never a tool call); records the catalog
    and last test, and returns the connector. Blocks on the network."""
    from agent.mcp import manager

    return _mcp_connector(_mcp_call(user_id, manager.discover_tools, user_id, connector_id))


def mcp_set_approved_tools(
    user_id: int,
    connector_id: str,
    *,
    expected_config_revision: int,
    discovery_revision: str,
    tool_names: List[str],
) -> dict[str, Any]:
    """Approve an explicit (possibly empty) list against the discovery
    snapshot the caller saw. There is no wildcard."""
    _require_mcp_owner(user_id)
    if not isinstance(tool_names, list):
        raise ValueError("invalid")
    revision = _mcp_discovery_revision(discovery_revision)
    from storage.service import mcp as svc

    return _mcp_connector(_mcp_call(
        user_id, svc.set_approved_tools, user_id, connector_id,
        expected_revision=expected_config_revision, discovery_revision=revision,
        tools=list(tool_names),
    ))


def mcp_disconnect(user_id: int, connector_id: str, *, expected_config_revision: int) -> dict[str, Any]:
    """Destroy every reusable credential locally, then revoke at the provider
    best effort; `revocation` reports that outcome honestly."""
    from agent.mcp import manager

    raw = _mcp_call(user_id, manager.disconnect, user_id, connector_id,
                    expected_revision=expected_config_revision)
    revocation = raw.pop("revocation", None)
    out = _mcp_connector(raw)
    out["revocation"] = revocation
    return out


def mcp_delete(user_id: int, connector_id: str, *, expected_config_revision: int) -> dict[str, Any]:
    """{"connector_id", "deleted": True, "revocation"}."""
    from agent.mcp import manager

    return dict(_mcp_call(user_id, manager.delete, user_id, connector_id,
                          expected_revision=expected_config_revision))


def mcp_launch_status(user_id: int, connector_id: Optional[str] = None) -> dict[str, Any]:
    """{"connectors": [{"connector_id", "name", "desired_enabled",
    "desired_config_revision", "applied": [{"launch_id", "chat_id",
    "applied_config_revision", "identity_generation", "status",
    "error_code"}]}]}; applied rows are live launches, newest first."""
    from storage.service import mcp as svc

    return _mcp_call(user_id, svc.connector_launch_status, user_id, connector_id)


# ---------------------------------------------------------------------------
# v23 photo object store, published-module JSON, tag carrier helpers (todo 3838,
# local default-node store and signed file-service routes since todo 5103)
#
# Photo bytes and pins live on the default node's local photo store and are
# served by HMAC-signed file-service routes. These functions take an owner and
# an opaque id, never a store path, key or URL. Tag helpers stay on the
# projection; module hydration is a published JSON route, not a process-global
# resolver.
# ---------------------------------------------------------------------------


def _require_photo_owner(user_id: int) -> None:
    _require_tag_owner(user_id)


def photo_authorize_upload(
    user_id: int,
    upload_id: str,
    *,
    sha256_b64: str,
    byte_count: int,
    filename: str,
    file_mtime: str,
) -> dict[str, Any]:
    """Sign a 300s file-service POST for one original. Checksum and length are pinned."""
    _require_photo_owner(user_id)
    from storage.service import photo_store

    return photo_store.authorize_upload(
        user_id,
        upload_id,
        sha256_b64=sha256_b64,
        byte_count=byte_count,
        filename=filename,
        file_mtime=file_mtime,
    )


def photo_authorize_derived_upload(
    user_id: int,
    photo_id: str,
    *,
    variant: str,
    sha256_b64: str,
    byte_count: int,
) -> dict[str, Any]:
    """Sign a 300s file-service POST for thumb or display after the original is pinned."""
    _require_photo_owner(user_id)
    from storage.service import photo_store

    return photo_store.authorize_derived_upload(
        user_id,
        photo_id,
        variant=variant,
        sha256_b64=sha256_b64,
        byte_count=byte_count,
    )


def photo_verify_and_pin(
    user_id: int,
    object_id: str,
    *,
    variant: str = "original",
    sha256_b64: str,
    byte_count: int,
) -> dict[str, Any]:
    """Verify the local object and pin its matching version. A different version conflicts."""
    _require_photo_owner(user_id)
    from storage.service import photo_store

    return photo_store.verify_and_pin(
        user_id,
        object_id,
        variant=variant,
        sha256_b64=sha256_b64,
        byte_count=byte_count,
    )


def photo_authorize_get(user_id: int, photo_id: str, *, variant: str) -> dict[str, Any]:
    """Sign a 300s file-service GET for the pinned version only."""
    _require_photo_owner(user_id)
    from storage.service import photo_store

    return photo_store.authorize_get(user_id, photo_id, variant=variant)


def photo_authorize_get_batch(
    user_id: int,
    photo_ids: list[str],
    *,
    variant: str,
    filenames: Optional[Dict[str, str]] = None,
) -> dict[str, Any]:
    """Sign 300s GETs for up to 100 distinct ids with one pin lookup.

    Returns {data: [{photo_id, variant, url, expires_in, cache_control}],
    missing: [photo_id]} in input order; only an absent pin is missing.
    `filenames` ({photo_id: stored name}, original only, exactly the ids) signs
    a response-content-disposition attachment header into each URL.
    """
    _require_photo_owner(user_id)
    from storage.service import photo_store

    return photo_store.authorize_get_batch(user_id, photo_ids, variant=variant, filenames=filenames)


def photo_delete_objects(user_id: int, photo_id: str) -> dict[str, Any]:
    """Delete the stored photo directory for this id. Idempotent."""
    _require_photo_owner(user_id)
    from storage.service import photo_store

    return photo_store.delete_all_versions(user_id, photo_id)


# v30 private voice objects in Y_AGENT_S3_BUCKET (todo 4165). Each call is
# bound to the request owner and the voice store accepts any admitted owner,
# so every take stays under the caller's own prefix (todo 4484). Callers never
# supply keys.


def voice_put_part(
    user_id: int, take_id: str, index: int, offset: int, *, data: bytes, audio_format: str,
) -> dict[str, Any]:
    """Store one ordered part (1 MB maximum); identical retries do not write."""
    _require_tag_owner(user_id)
    from storage.service import voice_store

    return voice_store.put_part(user_id, take_id, index, offset, data=data, audio_format=audio_format)


def voice_finalize_parts(
    user_id: int, take_id: str, *, part_count: int, audio_format: str, duration_ms: int,
) -> dict[str, Any]:
    """Commit PCM16 mono 16 kHz or WAV parts as WAV (4 MB, 120s); replay is pinned.

    A fresh commit also carries `data`, the assembled WAV bytes, for in-process
    transcription (todo 4700). Replay and a lost race omit it, so the module
    reads its pinned version through `voice_get_object`.
    """
    _require_tag_owner(user_id)
    from storage.service import voice_store

    return voice_store.finalize_parts(
        user_id, take_id, part_count=part_count, audio_format=audio_format, duration_ms=duration_ms,
    )


def voice_delete_parts(user_id: int, take_id: str) -> dict[str, Any]:
    """Cancel an upload by deleting every transient part version and marker."""
    _require_tag_owner(user_id)
    from storage.service import voice_store

    return voice_store.delete_parts(user_id, take_id)


def voice_get_object(user_id: int, take_id: str, *, version_id: str) -> bytes:
    """Read bytes from the exact version pinned by the module's take row."""
    _require_tag_owner(user_id)
    from storage.service import voice_store

    return voice_store.get_object(user_id, take_id, version_id=version_id)


def voice_delete_objects(user_id: int, take_id: str) -> dict[str, Any]:
    """Delete every version and delete marker for this take. Idempotent."""
    _require_tag_owner(user_id)
    from storage.service import voice_store

    return voice_store.delete_all_versions(user_id, take_id)


def voice_put_speech(
    user_id: int, speech_id: str, *, data: bytes, content_type: str,
) -> dict[str, Any]:
    """Store one immutable speech object (16 MB maximum); identical retries do not write."""
    _require_tag_owner(user_id)
    from storage.service import voice_store

    return voice_store.put_speech(user_id, speech_id, data=data, content_type=content_type)


def voice_get_speech(user_id: int, speech_id: str, *, version_id: str) -> bytes:
    """Read bytes from the exact version pinned by the module's speech row."""
    _require_tag_owner(user_id)
    from storage.service import voice_store

    return voice_store.get_speech(user_id, speech_id, version_id=version_id)


def _require_json_caller(user_id: int) -> Optional[int]:
    """Bound request owner, or the CLI identity when no request is bound."""
    owner = _request_owner.get()
    if owner is not None:
        if owner != user_id:
            raise ModuleHostAuthError(
                f"module JSON call for user_id={user_id} does not match the "
                f"authenticated request owner (bound={owner})"
            )
        return owner
    from storage.service.user import get_cli_user_id

    cli_owner = get_cli_user_id()
    if cli_owner != user_id:
        raise ModuleHostAuthError(
            f"module JSON call for user_id={user_id} does not match the CLI identity"
        )
    return None


def _require_json_maintainer(user_id: int) -> None:
    from storage.service.user import get_module_maintainer_user_id

    maintainer = get_module_maintainer_user_id()
    if maintainer is None or maintainer != user_id:
        raise ModuleHostAuthError("module JSON calls are restricted to the configured maintainer")


def published_module_json(
    user_id: int,
    slug: str,
    method: str,
    path: str,
    *,
    body: Optional[dict] = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Synchronous JSON call for sync routes, workers and the CLI.

    With a bound request owner it dispatches in-process; FastAPI runs sync
    (`def`) routes in a worker thread with the request context copied, so no
    loop is running there. On a running event loop it refuses: await
    `published_module_json_async` instead. Without a bound owner it uses the
    existing `y` credentials (`Y_API_BASE`, `Y_USER_ID` + `JWT_SECRET_KEY`,
    or stored auth.json) over bounded streaming HTTP. Identity is checked
    before any transport; the server authenticates the token independently.
    """
    import asyncio

    bound = _require_json_caller(user_id)
    _require_json_maintainer(user_id)
    from agent.module_json import validate_request

    payload = validate_request(user_id, method, path, body, timeout)
    if bound is not None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            from api.module_runtime.json_call import call_published_module

            return asyncio.run(call_published_module(
                user_id, slug, method, path, body, timeout=timeout
            ))
        raise ModuleHostError(
            "published_module_json cannot run on an event loop; await published_module_json_async"
        )
    try:
        from yagent.api_client import api_request_json
    except ImportError as exc:
        raise ModuleHostError(
            "published_module_json needs a bound request owner or the y CLI transport"
        ) from exc
    return api_request_json(method, f"/api/module/{slug}{path}", payload=payload, timeout=timeout)


async def published_module_json_async(
    user_id: int,
    slug: str,
    method: str,
    path: str,
    *,
    body: Optional[dict] = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Async JSON call for module handlers already running on the event loop."""
    bound = _require_json_caller(user_id)
    if bound is None:
        raise ModuleHostError("published_module_json_async requires a bound request owner")
    _require_json_maintainer(user_id)
    from api.module_runtime.json_call import call_published_module

    return await call_published_module(user_id, slug, method, path, body, timeout=timeout)


def tag_memberships(user_id: int, entity_type: str, entity_ids: List[str]) -> dict[str, list[str]]:
    """Owner-scoped tags for one declared module carrier type (at most 200 ids)."""
    _require_tag_owner(user_id)
    from storage.service import tag as tag_service

    return tag_service.memberships_for(user_id, entity_type, entity_ids)


def tag_ids_for_exact_tag(
    user_id: int,
    entity_type: str,
    tag: str,
    *,
    cursor: Optional[str] = None,
    limit: int = 200,
) -> dict[str, Any]:
    """One page of ids of a declared module carrier type holding this tag.

    Includes descendants of `tag` and de-duplicates (todo 5048). Returns
    `{"ids": [...], "next_cursor": str | None}` ordered by id; pass
    `next_cursor` back until it is None. `limit` is 1..200.
    """
    _require_tag_owner(user_id)
    from storage.service import tag as tag_service

    return tag_service.ids_for_exact_tag(user_id, entity_type, tag, cursor=cursor, limit=limit)


def tag_delete_memberships(user_id: int, entity_type: str, entity_id: str) -> dict[str, Any]:
    """Remove every membership for one declared module carrier under the owner lock.

    For a carrier deletion that must be atomic with the module's own rows,
    use `module_tag_transaction` instead.
    """
    _require_tag_owner(user_id)
    from storage.service import tag as tag_service

    deleted = tag_service.delete_module_memberships(user_id, entity_type, entity_id)
    return {"entity_type": entity_type, "entity_id": entity_id, "deleted": deleted}


@contextmanager
def module_tag_transaction(user_id: int, entity_type: str) -> Iterator[Any]:
    """One owner-locked transaction for deleting a declared module carrier.

    Yields a handle with `session` (the same host session contract as
    `session()`, for the module's own rows only) and
    `delete_memberships(entity_id) -> int`. The owner tag lock is taken
    before anything else, so a concurrent `tag_add` either commits first
    (and its membership is deleted here) or waits and then sees the carrier
    gone. Commits on clean exit; any exception rolls back the module rows
    and the memberships together. Do not open another host session for
    these writes inside the block, and make no HTTP or module JSON call
    while it is open.
    """
    _require_tag_owner(user_id)
    from storage.service import tag as tag_service

    with tag_service.module_tag_transaction(user_id, entity_type) as handle:
        yield handle


# ---------------------------------------------------------------------------
# v26 dev-worktree capability (todo 3941)
#
# The dev module manages worktree rows through this surface. The table stays a
# host kernel table because resume advice reads it. No repository, entity, or
# integer owner id crosses the boundary. Callers pass the authenticated owner;
# payloads cannot choose a different owner or rewrite internal ids.
# ---------------------------------------------------------------------------

_DEV_WORKTREE_MUTABLE = frozenset({
    "name", "project_path", "worktree_path", "branch", "status", "todo_id", "server_state",
})
_DEV_WORKTREE_STRINGS = frozenset({
    "name", "project_path", "worktree_path", "branch", "status", "todo_id",
})


def _require_dev_worktree_owner(user_id: int) -> None:
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"dev worktree operation for user_id={user_id} does not match the "
            f"authenticated request owner (bound={owner}); dev worktree access is request-bound"
        )


def _dev_worktree_service():
    from storage.service import dev_worktree as wt_service

    return wt_service


def _dev_worktree_public(wt) -> dict[str, Any]:
    if wt is None:
        from storage.service.dev_worktree import DevWorktreeRequestError

        raise DevWorktreeRequestError(404, "Worktree not found")
    body = wt.to_dict()
    body.pop("id", None)
    body.pop("user_id", None)
    return body


def dev_worktree_list(
    user_id: int,
    status: Optional[str] = None,
    limit: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Owner-scoped worktree rows. Omitted limit follows the shared service policy."""
    _require_dev_worktree_owner(user_id)
    rows = _dev_worktree_service().list_worktrees(user_id, status=status, limit=limit)
    return [_dev_worktree_public(row) for row in rows]


def dev_worktree_get(user_id: int, worktree_id: str) -> dict[str, Any]:
    _require_dev_worktree_owner(user_id)
    return _dev_worktree_public(_dev_worktree_service().get_worktree(user_id, worktree_id))


def dev_worktree_by_name(user_id: int, name: str) -> dict[str, Any]:
    _require_dev_worktree_owner(user_id)
    return _dev_worktree_public(_dev_worktree_service().get_worktree_by_name(user_id, name))


def dev_worktree_create(
    user_id: int,
    /,
    *,
    name: str,
    project_path: str,
    worktree_path: str,
    branch: str,
    todo_id: Optional[str] = None,
    **rejected: Any,
) -> dict[str, Any]:
    """Create one active row. user_id, id and worktree_id are not payload fields."""
    _require_dev_worktree_owner(user_id)
    from storage.service.dev_worktree import DevWorktreeRequestError

    if rejected:
        raise DevWorktreeRequestError(422, "ownership and internal ids are not accepted")
    for label, value in (
        ("name", name),
        ("project_path", project_path),
        ("worktree_path", worktree_path),
        ("branch", branch),
    ):
        if not isinstance(value, str) or not value:
            raise DevWorktreeRequestError(422, f"{label} must be a non-empty string")
    if todo_id is not None and not isinstance(todo_id, str):
        raise DevWorktreeRequestError(422, "todo_id must be a string")
    created = _dev_worktree_service().create_worktree(
        user_id,
        name,
        project_path=project_path,
        worktree_path=worktree_path,
        branch=branch,
        todo_id=todo_id,
    )
    return _dev_worktree_public(created)


def dev_worktree_update(user_id: int, worktree_id: str, /, **fields: Any) -> dict[str, Any]:
    """Update mutable public fields. Empty updates and unknown keys are rejected."""
    _require_dev_worktree_owner(user_id)
    from storage.service.dev_worktree import DevWorktreeRequestError

    unknown = set(fields) - _DEV_WORKTREE_MUTABLE
    if unknown:
        raise DevWorktreeRequestError(422, "ownership and internal ids are not accepted")
    present = {key: value for key, value in fields.items() if value is not None}
    if not present:
        raise DevWorktreeRequestError(400, "No fields to update")
    for key, value in present.items():
        if key in _DEV_WORKTREE_STRINGS and not isinstance(value, str):
            raise DevWorktreeRequestError(422, f"{key} must be a string")
        if key == "server_state" and not isinstance(value, dict):
            raise DevWorktreeRequestError(422, "server_state must be an object")
    updated = _dev_worktree_service().update_worktree(user_id, worktree_id, **present)
    return _dev_worktree_public(updated)


def dev_worktree_remove(user_id: int, worktree_id: str) -> dict[str, Any]:
    _require_dev_worktree_owner(user_id)
    return _dev_worktree_public(_dev_worktree_service().remove_worktree(user_id, worktree_id))


# ---------------------------------------------------------------------------
# Subscription usage snapshot (v51, todo 4906)
# ---------------------------------------------------------------------------


def usage_limits_snapshot(user_id: int) -> list[dict[str, Any]]:
    """Owner-bound normalized subscription-limit items for every backend.

    Returns the same item shape as `read_snapshot` providers (backend,
    provider, account_id, observed_at, source, availability, freshness, error,
    windows, and optional plan / limit_reached). Includes opencode and vercel
    from their newest persisted observation in any attempt, so a sleeping VM
    does not hide them; one deterministic item per backend, newest
    `observed_at` wins.
    """
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"usage limits snapshot for user_id={user_id} does not match the "
            f"authenticated request owner (bound={owner}); snapshot access is request-bound"
        )
    from storage.service import model_usage_limits as limits_service

    return limits_service.read_all_backends_snapshot(user_id)


def flat_subscription_fees(user_id: int) -> dict[str, float]:
    """Owner-bound configured monthly fees for flat-fee subscription sources.

    Returns `{source: monthly_fee_usd}` from the owner's validated
    `model_pricing.flat_subscriptions` preference (for example `opencode`,
    `vercel`). Bad configuration is ignored and yields an empty mapping; only
    finite non-negative numeric fees are returned.
    """
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"flat subscription fees for user_id={user_id} does not match the "
            f"authenticated request owner (bound={owner}); fee access is request-bound"
        )
    from storage.service import model_pricing

    overrides = model_pricing.load_overrides(user_id)
    flat = overrides.get("flat_subscriptions") or {}
    fees: dict[str, float] = {}
    for source, entry in flat.items():
        if not isinstance(source, str) or not isinstance(entry, dict):
            continue
        fee = entry.get("monthly_fee_usd")
        if isinstance(fee, bool) or not isinstance(fee, (int, float)):
            continue
        fee_value = float(fee)
        if math.isfinite(fee_value) and fee_value >= 0:
            fees[source] = fee_value
    return fees


def flat_subscription_starts(user_id: int) -> dict[str, str]:
    """Owner-bound configured start dates for flat-fee subscription sources (v69, todo 5162).

    Returns `{source: started_at}` (`YYYY-MM-DD` deployment-timezone local
    date) from the owner's validated `model_pricing.flat_subscriptions`
    preference, omitting sources without a configured `started_at`.
    """
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"flat subscription starts for user_id={user_id} does not match the "
            f"authenticated request owner (bound={owner}); start access is request-bound"
        )
    from datetime import date

    from storage.service import model_pricing

    overrides = model_pricing.load_overrides(user_id)
    flat = overrides.get("flat_subscriptions") or {}
    starts: dict[str, str] = {}
    for source, entry in flat.items():
        if not isinstance(source, str) or not isinstance(entry, dict):
            continue
        started_at = entry.get("started_at")
        if not isinstance(started_at, str) or len(started_at) != 10:
            continue
        if started_at[4] != "-" or started_at[7] != "-":
            continue
        try:
            date.fromisoformat(started_at)
        except ValueError:
            continue
        starts[source] = started_at
    return starts


def flat_subscription_monthly_usage(user_id: int) -> dict[str, int]:
    """Owner-bound current-month subscription usage per provider (v54, todos 4918, 5146).

    Returns `{provider: total_tokens}` from the current deployment-timezone
    calendar month's day windows for subscription providers (all four token
    counters summed). A provider with no window row for this month is absent,
    never 0.
    """
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"flat subscription monthly usage for user_id={user_id} does not "
            f"match the authenticated request owner (bound={owner}); usage "
            "access is request-bound"
        )
    from storage.service import subscription_usage as subscription_service

    return subscription_service.monthly_tokens(user_id)


# ---------------------------------------------------------------------------
# English vocabulary capture (v49, todo 4833)
# ---------------------------------------------------------------------------


def english_vocab_capture(
    user_id: int,
    *,
    source: str,
    source_ref: str,
    source_text: str,
    result_text: str = "",
    source_created_at_unix: Optional[int] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Capture one translate/lookup candidate into the owner's vocabulary queue.

    `source` is `translate` or `lookup`; `source_ref` is the idempotent source
    identity (for example `english_translation:<id>`). A non-candidate
    selection returns `candidate=False, reason="not_candidate"`. With
    `dry_run=True` nothing is written and `state` is `new`, `existing`,
    `ignored`, or `duplicate`.
    """
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"english vocabulary capture user_id={user_id} does not match the "
            f"authenticated request owner (bound={owner}); capture is request-bound"
        )
    from storage.service import english_word as vocab_service

    return vocab_service.capture_word(
        user_id,
        source=source,
        source_ref=source_ref,
        source_text=source_text,
        result_text=result_text,
        source_created_at_unix=source_created_at_unix,
        dry_run=dry_run,
    )


# ---------------------------------------------------------------------------
# dsh launch overrides (v43, todo 4598; v44 adds image_input, todo 4590)
# ---------------------------------------------------------------------------

# The closed launch parameters `dsh_patch_render` accepts. Anything else in a
# caller's `params` is refused rather than ignored: a module must not be able
# to silently ask for a route the host does not render.
DSH_PATCH_PARAMS = frozenset({"model", "effort", "openrouter", "chat_id", "image_input"})


def dsh_patch_render(
    manifest: Any,
    params: Optional[Dict[str, Any]] = None,
) -> dict[str, Any]:
    """Render one dsh launch patch from a module-authored override bundle.

    Pure: plain data in, plain data out. There is deliberately no `user_id`
    and no request owner — the bundle is the module's own resource, not any
    user's state, so no owner check exists to bypass.

    `manifest` is the same transport document the worker loads: a JSON object
    (or string) with `launch` (the template text), `plugins` (the manifest
    rows) and `sources` (each plugin file's source text). `params` carries
    closed launch values (`model`, `effort`, `openrouter`, `chat_id`); the
    route rows and the tool-scope rows are always host-generated, never taken
    from the template.

    Returns `{"valid": bool, "codes": [...], "patch": str, "source": str}`.
    `patch` is only filled when `valid`; an invalid bundle never yields a
    launchable patch, and the host route rows are rejected like any other
    route override.
    """
    from agent import dsh_overrides

    codes: List[str] = []
    options = params if params is not None else {}
    if not isinstance(options, dict):
        return {"valid": False, "codes": ["params_invalid"], "patch": "", "source": ""}
    unknown = sorted(set(options) - DSH_PATCH_PARAMS)
    if unknown:
        codes.append("params_not_allowed:" + ",".join(unknown))
    model = options.get("model")
    effort = options.get("effort")
    chat_id = options.get("chat_id")
    openrouter = options.get("openrouter", False)
    image_input = options.get("image_input", False)
    for label, value in (("model", model), ("effort", effort), ("chat_id", chat_id)):
        if value is not None and not isinstance(value, str):
            codes.append(f"params_invalid:{label}")
    if not isinstance(openrouter, bool):
        codes.append("params_invalid:openrouter")
    if not isinstance(image_input, bool):
        codes.append("params_invalid:image_input")
    if codes:
        return {"valid": False, "codes": codes, "patch": "", "source": ""}

    document = manifest
    sources = None
    if isinstance(document, dict):
        sources = document.get("sources")
        document = {key: value for key, value in document.items() if key != "sources"}
    bundle, build_codes = dsh_overrides.bundle_from_json(document, sources)
    if bundle is None:
        return {"valid": False, "codes": build_codes, "patch": "", "source": ""}
    codes.extend(build_codes)
    codes.extend(dsh_overrides.schema_check(bundle))
    if codes:
        return {"valid": False, "codes": codes, "patch": "", "source": ""}
    patch = dsh_overrides.render(
        bundle, model=model, effort=effort, openrouter=openrouter, chat_id=chat_id,
        image_input=image_input,
    )
    return {"valid": True, "codes": [], "patch": patch, "source": bundle.source}


def dsh_patch_validate(manifest: Any) -> dict[str, Any]:
    """Validate one override bundle without rendering it.

    Same pure contract as `dsh_patch_render`: no `user_id`, no owner, no
    database. Returns `{"valid": bool, "codes": [...]}` with every violation
    code the host's schema check reports.
    """
    from agent import dsh_overrides

    document = manifest
    sources = None
    if isinstance(document, dict):
        sources = document.get("sources")
        document = {key: value for key, value in document.items() if key != "sources"}
    bundle, codes = dsh_overrides.bundle_from_json(document, sources)
    if bundle is None:
        return {"valid": False, "codes": codes}
    codes = codes + dsh_overrides.schema_check(bundle)
    return {"valid": not codes, "codes": codes}


# ---------------------------------------------------------------------------
# Gateway delivery (v55, todo 4610)
#
# Owner-bound notification delivery for the checkin module. `gateway_send`
# forces `message_type="checkin"` on the durable delivery ledger so check-in
# pushes stay distinguishable from reminders and routine notices;
# `gateway_delivery_status` reads one owner-scoped ledger row so the module
# can reconcile its own idempotent steps without importing host repositories.
# ---------------------------------------------------------------------------


def _require_gateway_owner(user_id: int, action: str) -> None:
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"{action} for user_id={user_id} does not match the "
            f"authenticated request owner (bound={owner}); gateway access is request-bound"
        )


def gateway_send(user_id: int, text: str, reply_chat: Optional[str] = None) -> dict[str, Any]:
    """Send one owner-bound gateway message tagged `message_type="checkin"`.

    `text` must be a non-empty string. `reply_chat` optionally routes the
    message into one of the owner's existing chats (same contract as
    `y gateway send --reply-chat`). Returns the gateway result as a plain
    dict (`ok`, `channel`, `delivery_id`, `status`, `error`, `deferred`, ...);
    `ok=False` still carries the recorded failed `delivery_id` when a channel
    was tried, and an owner with no available channel returns `ok=False`.
    """
    _require_gateway_owner(user_id, "gateway send")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("gateway_send text must be a non-empty string")
    if reply_chat is not None and not isinstance(reply_chat, str):
        raise ValueError("gateway_send reply_chat must be a string or None")
    from storage.service import gateway as gateway_service

    return gateway_service.send(
        user_id, text, reply_chat, message_type="checkin", chat_id=reply_chat,
    ).to_dict()


def gateway_delivery_status(user_id: int, delivery_id: str) -> Optional[dict[str, Any]]:
    """Owned `gateway_delivery` row for one `gateway_send` delivery id.

    Returns `None` when the id is unknown or belongs to another user, so a
    module can never read or probe someone else's delivery ledger. The dict
    shape matches `storage.service.gateway_delivery.delivery_to_dict`.
    """
    _require_gateway_owner(user_id, "gateway delivery status")
    if not isinstance(delivery_id, str) or not delivery_id.strip():
        raise ValueError("gateway_delivery_status delivery_id must be a non-empty string")
    from storage.service import gateway_delivery as delivery_service

    return delivery_service.get_delivery(user_id, delivery_id.strip())



# ---------------------------------------------------------------------------
# Calendar event read surface (v71, todo 5267)
#
# Owner-bound, read-only projection of host calendar events for modules that
# render related schedules (Travel daily plans). Reuses the calendar service
# list query; never writes and never exposes `user_id` or internal columns.
# ---------------------------------------------------------------------------


CALENDAR_EVENTS_DEFAULT_LIMIT = 200
CALENDAR_EVENTS_MAX_LIMIT = 500

CALENDAR_EVENT_FIELDS = (
    "event_id",
    "summary",
    "description",
    "start_time",
    "end_time",
    "timezone",
    "all_day",
    "status",
    "source",
    "todo_id",
)


def _require_calendar_owner(user_id: int) -> None:
    owner = _request_owner.get()
    if owner is None or owner != user_id:
        raise ModuleHostAuthError(
            f"calendar event read for user_id={user_id} does not match the "
            f"authenticated request owner (bound={owner}); calendar access is request-bound"
        )


def calendar_events(
    user_id: int,
    *,
    tag: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    limit: int = CALENDAR_EVENTS_DEFAULT_LIMIT,
) -> dict[str, Any]:
    """Read one owner's active calendar events as plain dictionaries.

    `tag` expands to descendant tags (same semantics as the calendar list
    route); `from_` / `to` filter the event `start_time` by the configured
    timezone date boundary. `limit` must be an int in 1..500. Returns
    `{"events": [...], "truncated": bool}`; each event carries only the
    public fields (`event_id`, `summary`, `description`, `start_time`,
    `end_time`, `timezone`, `all_day`, `status`, `source`, `todo_id`).
    """
    _require_calendar_owner(user_id)
    if type(limit) is not int or not 1 <= limit <= CALENDAR_EVENTS_MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {CALENDAR_EVENTS_MAX_LIMIT}")
    for label, value in (("tag", tag), ("from_", from_), ("to", to)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"{label} must be a non-empty string or None")
    from storage.service import calendar_event as calendar_service

    rows = calendar_service.list_events(
        user_id, tag=tag, from_=from_, to=to, limit=limit + 1,
    )
    return {
        "events": [
            {field: getattr(event, field) for field in CALENDAR_EVENT_FIELDS}
            for event in rows[:limit]
        ],
        "truncated": len(rows) > limit,
    }
