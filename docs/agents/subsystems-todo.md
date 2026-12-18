# Todo, Notes, Knowledge and Routines

Read this before touching todos (SLA, sharing, awaiting, hold, claims), notes, the knowledge graph, tags, English vocabulary, reminders, routines or learning notes.

Behavior authority: [todo-admission-sla.md](../prd/todo-admission-sla.md), [todo-awaiting-inbox.md](../prd/todo-awaiting-inbox.md), [todo-detail-view.md](../prd/todo-detail-view.md), [english-vocabulary.md](../prd/english-vocabulary.md), [learning.md](../prd/learning.md), [user-language-preference.md](../prd/user-language-preference.md), [module-system.md](../prd/module-system.md).

## Todo Completion SLA (todo 4279)

`todo.sla_due_at` is a nullable ISO date interpreted in the deployment timezone. Non-pinned creation defaults to high 3d, medium/none 7d, low 14d, capped at 14 days. Pin means long-term and clears the promise; pending preserves the pin, closed statuses clear it. Unpin and `y todo renew` assign a fresh promise; priority edits do not. The authenticated list supports `open`, `overdue`, and `sort=sla_due_at`; payloads derive `overdue`. `y todo audit` and the admin `todo_sla_digest` daily schedule share read-only audit data. Backfill is separate, approval-gated SQL, never automatic. See [todo-admission-sla.md](../prd/todo-admission-sla.md).

## Todo Sharing and Global ID (todos 4422 / 4478 / 4467)

An owner grants one todo to one admitted user, read-only, with an explicit selection of related notes, chats, and links (default empty). Note bodies are sealed snapshots; chats are read live with tool results removed; links use the existing content helper. A private grant is a `todo_share` row with `recipient_user_id` set; a public `/t/:share_id` link is a `todo_share` row with it NULL. CLI routes: `y todo share|unshare|shares|public`, `y todo shared` and `y todo shared open <share_id> [--summary|--full]` over `/api/todo/share|shares|shared|shared/detail|share/summary|visit|public`. A recipient reads one selected note or chat through `y note get <note_id>` / `y chat get <chat_id>`: their own route wins and, on 404, `GET /api/todo/shared/item` resolves `kind` + `ref_id` (no `share_id`) over their live incoming grants. The `share_id` form stays for the Web UI; `y todo get <todo_id>` stays owner-scoped and a shared todo opens by `share_id`.

A todo also carries a globally unique opaque `todo.global_id` (6 lowercase hex). Owner routes and `--todo` references accept either the per-user numeric `todo_id` or the `global_id` (exact `todo_id` wins), while stored references (note/link relations, reminder, calendar, dev worktree/delivery/release, share grants) stay numeric. Shared reads resolve a live `share_id` first, then the granted todo's `global_id`; the shared payload and `y todo get` expose it.

Both audiences select through `todo_share_item` under `todo_share.selection_mode` (`all` = every related item, no rows; `items` = closed allowlist, 0 rows = none; NULL reads as `all` on public and `items` on private rows). Note bodies are sealed per-share snapshots built by `share_note_object_key`; public `GET /api/trace/share/note` serves one note with the payload's password gate, falling back to a legacy `note_share` snapshot. The owner share popover manages both audiences; missing public selection lists include all related items, empty lists include none. A logged-in load of a public todo share records a visit (newest 200).

An `items`-mode share reads its notes from the stored share items rather than current todo relations, so a note whose artifact file relation moved stays visible; re-sharing without a new selection reuses stored items after checking each item still exists, while a new explicit selection resolves only current related items. Apply `migration/4422_todo_share.sql`, `migration/4467_todo_global_id.sql` (additive, guarded unique constraint; the separate backfill needs user approval), `migration/4478_todo_share_merge.sql` and `migration/4478_followup_share_selection.sql` before deploy; apply `migration/4478_drop_trace_share.sql` and `migration/4478_followup_drop_selection.sql` only after the deployed public read is smoke-verified.

## Awaiting Inbox and Declared Machine Wait

The trace-level "waiting on Roy" state is todo `status=awaiting` with `y todo status <id> awaiting|active` and one conversation pointer `handle_chat`. Every explicit pair among the five statuses is legal; the dedicated await/resume commands are retired. An awaiting `--chat` write moves `handle_chat`, resume keeps it, and completed/deleted clear it. There is no reason enum and no `external`; human messages auto-resume, and the rate-limit class widens automatic resume. Errored and timed-out turns are delivered non-silently (Telegram, parent chat, or inbox). The CLI/API/web inbox is `status=awaiting`, and the scheduled liveness watchdog moves a not-running, not-declared active trace to awaiting once. Follow the waiting-on-user action in the work-state rules; see [todo-awaiting-inbox.md](../prd/todo-awaiting-inbox.md).

`y todo hold <id> --on <dependency> --chat <id> [--until +6h]` (with `wait` retained as a hidden alias) stores bounded `todo.machine_wait` on active work and suppresses automatic awaiting claims until lapse, except when the shared idle recheck proves no live work and finds an idle same-trace `chat.needs_attention` checkpoint (todo 4278). That checkpoint enters awaiting with the chat pointer and a reply notice; running work, unknown runtime, release waiters and wakeups still suppress. The declaration clears on a real status change, a new accepted message into the declaring chat, or `--clear`.

## Note

`note`, `note_todo_relation`, and `note_share` are host-kernel tables. A note has a `content_key` file pointer (relative to `Y_AGENT_HOME`) plus JSON `front_matter`; it is used for plan / requirement / decision / journal context tied to todos. The host retains all five share routes, the public trace-note renderer, `y assoc note`, and the todo 3041 content-path authority. Authenticated note browsing/CRUD is the `note` module; see `/Users/roy/luohy15/code/y-module/note/README.md`. File rename refuses a path while any live note's `content_key` still points at it (via the backend contract's `note_list_at_path`); `content_key` is never auto-fixed. A todo note row can point at a file or directory; directory associations cover file links on the same todo under the redundancy rule (`y assoc file --prune`, `y assoc prune`), and directory rows are not shareable bodies (todo 4778 / 4792).

## Entity (Knowledge Graph)

Host owns `entity`, `entity_note_relation`, `entity_rss_relation`, `entity_link_relation`, API routes and `y entity`; the UI-only `entity` module supplies the Entities panel and detail (`/Users/roy/luohy15/code/y-module/entity/README.md`).

## Tag

The `tag` module owns `/api/module/tag/*`, the lazy `y tag` CLI, and the `artifact:tag` panel. The host retains the `entity_tag` projection, normalization, carrier sync and cleanup, resolver hydration (todo rows carry `updated_at_unix` for client sorting), exact-tag filters, coordinated `tag_rename_plan` / `tag_rename_apply` (todo 3219), the durable owner-scoped `tag_vocabulary` table and `tag_create_vocabulary` (todo 3290), empty-only exact-spelling `tag_delete_vocabulary` and vocabulary-aware rename (todo 3397), and the `tag.open` navigation adapter. Vocabulary retirement and membership writers share a transaction-scoped PostgreSQL owner advisory lock (namespace 3397). `y chat list --tag` and `y chat search --tag` filter on an exact tag on the todo of the chat's trace (one predicate; `trace_tag` remains a backend capability alias). Per-module ownership, routes, CLI and rollback hazards: `/Users/roy/luohy15/code/y-module/tag/README.md`. Contract: [module-system.md](../prd/module-system.md).

## English Correction and Vocabulary

**English correction** was retired by todo 4839 and merged into the English module's polish history: non-dismissed `english_correction` rows were copied into `english_polish` with `entry_point='chat'` by the module's migration, and the host correction routes, CLI subcommands, scan service/watermark, storage entity/DTO/repository/service and the `english.open` web command are removed. The physical `english_correction` table and its migration stay in place; the `english` module owns the Translate / Polish / Vocabulary detail.

**English vocabulary** is a host-owned `english_word` inventory of a frequency-ranked top-10k list plus captured translate/lookup words and short phrases (1-4 English tokens, normalized key, nullable rank, original-casing `display_word`). `y english vocab seed` inserts per-user rows from the packaged `storage/src/storage/data/english_words_10k.txt`; scan-and-mark (`unseen` / `known` / `unknown`) lives in the English module Vocabulary sub-tab and `y english vocab` (`seed` / `list` / `mark` / `ignore` / `import` / `stats`). Captures go to `english_word_capture` (unique `(user_id, source, source_ref)`), keep source, original selection, result and time, and re-queue the word as `unknown` unless it is soft-ignored (`ignored_at` blocks recapture and hides it from list/stats). `/api/inline` takes an optional yovy action manifest id, stores it in nullable `chat.inline_action`, and captures translate/lookup by that action (legacy clients with no action fall back to the preset instruction text); the module translate path uses the owner-bound `english_vocab_capture` capability; `y english vocab import --dry-run|--apply` previews/applies inline history (module translate history has its own route). Tiers 3k/5k/10k are derived from rank. Apply `migration/4833_english_word_capture.sql` and `migration/4833_2_chat_inline_action.sql` before deploy. See [english-vocabulary.md](../prd/english-vocabulary.md).

## Reminder

`reminder` table, `/api/reminder`, `y reminder` CLI. Admin Lambda runs `check_reminders` on a schedule and pushes matches through the gateway.

## Routine

Scheduled routines (`routine` table, `/api/routine`, `y routine add|list|get|update|enable|disable|delete|run`) are cron-style auto-fired chats or `vm_command` jobs. The admin `tick_routines` schedule fires due routines; a routine's target can be a role, a skill, or a `vm_command`, and `wake_vm` decides whether a stopped node is started or skipped. A scheduled `vm_command` routine never renews `vm_config.last_active_at` (todo 4754). Deterministic work belongs in a `vm_command` routine; judgment stays chat dispatch. The module owns the panel and its API/CLI detail (`/Users/roy/luohy15/code/y-module/routine/README.md`). Routine failures and death notices go through the gateway.

## Learning

The `learning` module owns the standardized "learn this" workflow for posts, articles, repositories and videos: one note contract separating source facts, interpretation and actionable takeaways with provenance, reuse of todo/link/note/entity/asset carriers, and a read-mostly Learning list and detail view with takeaway revisit. See [learning.md](../prd/learning.md).
