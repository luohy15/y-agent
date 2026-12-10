---
title: User Language Preference
type: prd
project: y-agent
feature: user-language-preference
status: active
---

# User Language Preference

## Problem Statement

The kernel hardcoded two opposite language rules for text the agent writes on
a person's behalf. Agent-authored awaiting notices and fault sentences were
written in Chinese, while stored todo `name` / `desc` / `--progress` and
cross-session dispatch callbacks were required to stay English. Both were
always-on rules in the always-loaded instructions, so every session paid for
them and every user got the same output regardless of who owned the work.

A preference made the language an explicit, per-user setting that other sessions
and worker processes can read, while leaving existing rows and existing
behavior unchanged until someone opts in. Two gaps remained. The value was the
ambiguous `zh` rather than a specific Simplified Chinese code, and the setting
only reached stored todo text plus the awaiting/fault path: the web app kept its
English chrome and the other user-facing notices (handoff, share, reminder,
routine failure, inbound route and media placeholders) stayed hardcoded per
path, so a Chinese reader saw a half-localized product.

## Solution

Store one preference, `user_preference.language`, as a plain string
(`en` or `zhs`; missing or invalid reads `en`). `zhs` is the ISO 639-3 code for
Simplified Chinese. `zh` is the legacy alias written by the first release: it is
normalized to `zhs` on read and write, so an existing row keeps working without a
row rewrite. The generic authenticated `/api/user-preference` route already
reads and writes any key, so there is no new table and no schema change.
`y preference get|set language` is the CLI set surface: `get` prints the
effective value, `set language en|zhs` stores it, and `set language default`
clears the row back to `en`.

The preference is a closed set on purpose. Every localized sentence is a
maintained catalog entry, so a free-form value could not be rendered. The
renderers fall back to `en` on read instead of failing, so a row written by a
newer release never breaks a notice or a page.

One host-owned i18n runtime renders the web app. Flat `en` / `zhs` catalogs and
the `LanguageProvider` / `useI18n` hook are exported from `@y/host`, so modules
consume the host language instead of shipping their own catalogs. The lookup
chain is `zhs -> en -> key`: a missing translation renders the English sentence,
and any key missing from both catalogs renders the key itself, is collected once
in `window.__y_i18n_missing`, and warns in the console. The signed-in user's
`user_preference.language` is the only language source.

Stored todo `name` / `desc` / `progress` follow the owner's language at write
time. A preference change never rewrites existing rows, so historical todos stay
as they are. Agent-authored notices follow the language of the person receiving
them: the todo owner for worker faults, and the authenticated user the writing
session runs as elsewhere. A share reader still sees the owner's stored text
unchanged; any new summary they write follows the reader.

Commit messages and committed repository documentation stay English, because
they follow the repository convention rather than a personal preference. The
parent-chat death dispatch also stays English: it is agent-to-agent evidence,
not user-facing text.

A todo may also carry its own language, `todo.language` (`en|zhs`, NULL =
inherit), so one task can be written in a different language than the account
without a global switch. The order is stated once, in
`storage.service.user_preference.resolve_language`: the todo's own language,
else the owner's `user_preference.language`, else `en`; `resolve_trace_language`
adds the todo lookup so every launch, notice and CLI/UI surface uses the same
function. Inheritance is a launch-boundary act: the worker resolves the todo
behind the chat's trace and exports it as `Y_AGENT_LANGUAGE` with the usual
directive on every launch, fresh or resume, so a dispatched child inherits
without a dispatch flag. A change never rewrites stored text and applies only
to text written after it.

## User Stories

1. As a user, I want my stored todo fields written in the language I read, so
   that `y todo get` and cross-session handoff are not needlessly English.
2. As a user, I want to opt into Simplified Chinese or stay on the English
   default with one command, so that the choice does not require editing
   configuration.
3. As a user, I want my awaiting DMs, watchdog and death fault sentences in my
   language, so that the one message that asks me to act is readable at a
   glance.
4. As a user, I want raw error excerpts and outcome tokens left verbatim, so
   that the evidence stays searchable and is never mistranslated.
5. As a user, I want a preference change not to rewrite or translate existing
   todos, so that history and shared views stay stable.
6. As a user, I want an unset or invalid preference to behave exactly like the
   English default, so that a missing setting can never fail a write or a
   notice.
7. As a share recipient, I want the owner's stored todo text shown unchanged,
   so that I read what the owner actually wrote.
8. As a session, I want to read the preference through `y preference get`, so
   that dispatch text and callbacks match the acting user.
9. As a maintainer, I want commit messages and repository docs to stay English,
   so that the repository convention does not depend on who ran the session.
10. As a parent session, I want a child death dispatched to me in English, so
    that agent-to-agent evidence stays in one language.
11. As a user, I want the app's navigation, tabs, settings, and the todo and
    chat surfaces rendered in my language, so that the signed-in product matches
    the language of my work.
12. As a user, I want to switch language in Settings and see the open page
    change without a reload, so that the choice is a single in-app action.
13. As a user, I want any untranslated string to fall back to readable English
    instead of breaking or showing a key, so that a partial catalog degrades
    safely.
14. As a user, I want reminders, routine failures, share notices, handoff,
    inbound route and media placeholder messages in my language too, so that
    every message addressed to me follows one preference.
15. As a maintainer, I want module UI to consume one host i18n hook, so that
    catalogs are not duplicated per module and the fallback stays consistent.
16. As a user, I want one task written in a different language than my account,
    so that I do not have to switch the global preference for a single piece of
    work.
17. As a user, I want to see a todo's effective language and where it came from,
    so that I can tell whether it inherits or overrides my account preference.
18. As a session dispatched on a task, I want the task's language at launch, so
    that my new text matches the task without a dispatch-side flag.

## Implementation Decisions

- **Storage**: `user_preference` key `language`, values `en|zhs`, same shape as
  `notify_channel`. No schema change. `get_language` treats a missing row, a
  non-string value, or an unknown value as `en`; the legacy `zh` normalizes to
  `zhs`; `set_language(None|'default')` deletes the row. `normalize_language` is
  the one closed-set mapping used by both read and write (`zh -> zhs`, anything
  else unknown -> `en`), and it is deliberately case-sensitive: `ZH` is not an
  alias.
- **Read/write surfaces**: `storage.service.user_preference` owns
  `LANGUAGE_KEY`, `LANGUAGES`, `DEFAULT_LANGUAGE`, `normalize_language`,
  `get_language`, `set_language`. The CLI imports those constants and uses the
  existing authenticated `/api/user-preference` route. No dedicated API route
  and no server-side rejection are added: the CLI enforces `en|zhs|default`, and
  the read path already normalizes, so a direct free-form write is inert.
- **Resolution actor**: the authenticated user the session runs as. Owner work
  resolves the todo owner; a share recipient writing a summary resolves the
  recipient. Worker fault notices resolve the owner's internal user id because
  that is who receives the DM.
- **Launch injection**: the preference is resolved once at the kernel launch
  boundary, not in skill prose. `worker.runner._start_detached` reads
  `session_language(chat.user_id)` and applies it with
  `apply_session_language`, so all five backends (`claude_code`, `codex`, `pi`,
  `agy`, `dsh`) inherit it. Each launch exports the normalized value as
  `Y_AGENT_LANGUAGE` and prepends one `[y-agent]` directive to the launch prompt
  naming new todo `name` / `desc` / `--progress`, chat replies, awaiting
  `--note`, notes and dispatch callbacks, plus the no-translate and
  English-repository-docs clause. It is applied on every launch, fresh or
  resume, because compaction may drop an earlier turn. The read is defensive: a
  preference fault logs and falls back to `DEFAULT_LANGUAGE`, so it never fails
  a launch. `y preference get language` prefers `$Y_AGENT_LANGUAGE` (normalized)
  and falls back to the authenticated API read, so the always-loaded rule stays
  correct on a node whose login is not the chat owner.
- **Web i18n runtime**: one host-owned runtime in `web/src/i18n/` with flat
  `en.json` / `zhs.json` catalogs and a `LanguageProvider` wrapping the
  authenticated app. `<LanguageProvider>` reads the signed-in user's
  `useUserPreference` language and re-renders the tree on change, so an in-app
  switch is instant. A CLI-set language is read on the next page load; the
  Settings control states that. No new npm dependency is added for i18n. The
  fallback chain is `zhs -> en -> key`, and a key/placeholder parity diff
  between the two catalogs is a required check. Public and logged-out chrome
  stays English.
- **Browser contract v36**: `@y/host` exports `LanguageProvider` and `useI18n`
  (`t(key, params)` plus the active language). Modules must consume the host
  hook and never ship their own catalogs. The loader keeps the English fallback
  for a module built against an older host, so a version skew degrades to
  English rather than failing to mount.
- **Module Chinese names (`label_zhs`)**: a module may declare an optional
  `module.json` `label_zhs`. `y module publish` carries it (with a
  `--label-zhs` override) into the immutable `module_version.label_zhs` column,
  a nullable additive field applied by `migration/4653_module_label_zhs.sql`
  before deploy, and `/api/module/list` and `/api/module/versions` return it in
  the version payload (the non-maintainer projection includes it too). The web
  shell resolves a module label as `label_zhs` under `zhs`, then the host
  `module.<slug>` catalog entry, then the published English `label`, then the
  slug. That chain covers the activity-bar nav and tooltips, centre-mode tab
  titles, right-panel and module pickers, panel/detail titles, and the command
  palette. Older or unknown metadata keeps working: a missing column value,
  absent field, blank string, or English-only version all fall through, the
  publish request omits `label_zhs` when the metadata has none, and a published
  English label is never replaced for `en`. The restored-tab label cache stores
  `{label, label_zhs}` per slug and still reads the earlier bare-string entries.
- **Date/time formatter (contract v37)**: the host i18n layer owns the only
  date/time formatter, exported on `@y/host` as `formatDate`, `formatTime` and
  `formatDateTime` (optionally `style: "short"`, `seconds`, `timeZone`). `en`
  keeps the compact numeric form the shell has always rendered
  (`12/07/2026 21:07:56`); `zhs` formats through the `zh-CN` Intl locale
  (`2026年12月7日 21:07:56`) and both use a 24-hour clock. The active language
  from `useI18n()` is the only input, so a browser locale can no longer leak
  into the chrome. Host shell surfaces (chat list and message timestamps, trace
  list and waterfall, todo detail dates and history, calendar-event ranges,
  share grant dates, and the host range label modules use) call these instead
  of formatting inline. A missing or invalid value renders as an empty string.
  Vanilla option-shape differences stay documented as remaining coverage, not
  silent mixed language.
- **Coverage boundary**: fully localized in this pass are the host shell (nav,
  centre tabs, menus, settings, login, list states, status/priority/action
  labels) plus the `todo` and `chat` modules. The remaining module panels
  (finance, rss, note, dev, english, and the others) keep their English strings
  until a later pass and are reported as remaining coverage, not silently
  half-translated.
- **Notices**: `storage.service.todo_notice` holds the awaiting heading and
  fault catalogs plus the moved `validate_notice` / `notice_excerpt` helpers.
  Heading is `[Progress] <id>` for `en` and `【进度】<id>` for `zhs`, with no name
  and no reply instruction. Fault sentences are `idle`, `backstop`,
  `session_end`, `attention`, lapsed `machine_wait`, and the death prefix. The
  newest-chat suffix exists only when a chat id is known.
  `storage.service.notice_text` is the second catalog for the handoff crossing,
  todo-share notice, reminder, routine failure, inbound `chat` route-not-found,
  captionless media placeholders, and the todo SLA digest. Both catalogs fall
  back to English per sentence when a language or key is unknown.
- **Untranslated evidence**: raw error excerpts, exit outcome tokens
  (`completed|error|timeout|unknown`), chat and todo ids, and command text are
  printed as-is.
- **Notice length**: `validate_notice` stays 200 Unicode codepoints; a CJK
  character counts as one, and no byte slicing exists on the notice path.
- **Worker paths**: the trace-liveness watchdog and session-end reconcile
  resolve the owner's language once per claim and pass it into the fault
  builder; the death delivery resolves it once and uses the localized prefix
  for the owner DM and inbox notice, while the parent-chat dispatch is built
  from the English catalog entry.
- **Writer-supplied text**: `--note` / `notice` is accepted in any language; it
  follows the same length and credential-shape validation as before and is
  folded into the same history entry.
- **Config text is not part of the host repository**: the always-loaded
  instruction wording that tells sessions to read the preference belongs to the
  deployment configuration repository and is updated there, uncommitted, after
  the host deploy is verified. The host code only names `y preference` and keeps
  an English fallback for an older installed CLI.
- **Rollout order**: ship the host web first so browser contract v36 is live
  (`deploy-web`), then publish the `todo` and `chat` modules with
  `min_host_version 36`. The reverse order shows a version skew between module
  UI and host, which is why the module publish is gated on the deployed host.
  A module that ships `label_zhs` needs the host build that accepts the field
  deployed first; against an older host the extra publish field is ignored and
  the shell falls back to the catalog or the English label.
- **Task language (todo 4687)**: `todo.language` is a nullable plaintext column
  (`en|zhs`, NULL = inherit), added by the additive
  `migration/4687_todo_language.sql`. It is not in the
  `storage/crypto/fields.py` `TodoEntity` field tuple, because the worker and
  the notice path read it without the owner's key, like `status` / `priority`.
  `normalize_task_language` accepts the closed set plus the legacy `zh`, turns
  `default` / empty / NULL into inherit, and rejects an unknown write; an
  unknown stored value reads as inherit (inert). `resolve_language`,
  `describe_language`, `resolve_trace_language` and `normalize_task_language`
  are the only home for the resolution order; no surface re-implements it or
  reads the account preference beside them. The launch boundary resolves the
  trace's todo, so an inherited value reaches every backend and a dispatched
  child with no dispatch-side change. The notice path follows the mutated row:
  the awaiting notice, `claim_fault` callers (the liveness watchdog and death
  delivery) and the handoff DM resolve the task language of their trace, while
  notices to a different recipient keep their own account resolution (share,
  Telegram/WeChat route, reminder, routine failure, SLA digest). Boundaries: a
  running turn and the `name` / `desc` typed in the same write stay as written;
  other todos and other recipients are unaffected; the web chrome follows the
  signed-in viewer's account preference and only generated text follows the
  task.
- **Task-language entry points**: `y todo add|update --language
  en|zhs|default` (write), `y todo get` prints `Language: <effective>
  (<source>)`, and the host-owned todo detail select offers an inherit option
  plus a source hint. `/api/todo` create/update accept `language`;
  `/api/todo/detail` and `/api/trace/chats` emit `language`,
  `effective_language` and `language_source`.

## Testing Decisions

- Pure renderer checks: heading and fault catalogs return the expected literal
  per language and never raise for a known key; an unknown language returns the
  English sentence.
- Preference resolution checks exercise `normalize_language` with `None`, `en`,
  `zhs`, the legacy `zh`, `ZH` and an unknown value: `en`, `en`, `zhs`, `zhs`,
  `en`, `en`. `set_language('zh')` stores `zhs`; `set_language('fr')` raises.
- Notice checks: `validate_notice('中' * 200)` accepts 200 characters and
  `'中' * 201` raises, so the limit is codepoints, not bytes. The notice catalog
  has identical key and placeholder sets in both languages.
- CLI help exposes `language` with the choices `en|zhs|default`.
- Launch injection checks: `language_directive('zhs')` contains `简体中文` plus
  the todo fields, replies, `--note` and the no-translate clause;
  `language_directive('en')` is English-only; `apply_session_language({"prompt":
  "hi", "env": {}}, 'zhs')` prefixes the prompt with the directive and sets
  `env['Y_AGENT_LANGUAGE'] == 'zhs'`; `session_language(126) == 'zhs'`,
  `session_language(85) == 'en'` and an unknown user id reads `en` against the
  deployed database (read-only).
- CLI env check: `Y_AGENT_LANGUAGE=zh` and `Y_AGENT_LANGUAGE=zhs` both print
  `zhs` without a network read; with the variable unset the authenticated API
  value is printed.
- Web checks: `tsc --noEmit`, the existing test suite, and `npm run build` pass;
  a parity script asserts that `en.json` and `zhs.json` have identical key sets
  and identical `{param}` sets, and that every referenced key exists in
  `en.json`.
- Deployed checks: `y preference get language` returns `en`; setting `zh`
  (legacy) or `zhs` yields `zhs`, and setting `en`/`default` returns `en`;
  a new awaiting DM uses `【进度】`; a 200-CJK-character `--note` arrives whole.
- Module checks: `y module publish todo` and `y module publish chat` succeed
  against the live v36 host and report `min_host_version 36`.
- Task-language checks: pure assertions cover the resolution order and the
  notice heading (`resolve_language` with a task value, with NULL, and with an
  unknown stored value; `describe_language` source), and launch inheritance
  (`apply_session_language` with `zhs`; `session_language` returns the resolved
  trace value and `en` when the read raises). One real dispatch per value is the
  deployment check: a new child on a `zhs` task reports `zhs`, and after
  clearing the task language it reports `en`. Web checks stay the typecheck /
  test suite plus catalog key and placeholder parity between `en` and `zhs`.

## Manual Acceptance

1. `y preference set language zhs`, reload the web app: nav labels, centre tabs,
   todo status/priority labels, todo list/detail buttons, empty/error/loading
   text, the settings dialog and chat system notices are Chinese, with no
   half-Chinese half-English page on those surfaces.
2. Switch back to `en` in Settings: the same surfaces return to English without
   a reload.
3. Set the language from the CLI while the page is open: the page keeps the old
   language until reload.
4. Report covered versus uncovered surfaces and confirm the English fallback
   renders for any missing key.

## Out of Scope

- Localizing the remaining module panels (finance, rss, note, dev, english and
  the others), skills' own hardcoded text, and public or logged-out chrome.
- Inline backends (`perplexity`, `openai`, `xai_web`, `xai_x`): they have no
  launch env and return search results, not session text.
- A task-level language for the web chrome itself: the chrome follows the
  signed-in viewer's account preference, and only generated text follows the
  task language.
- Translating stored todo text, other users' rows, or shared content.
- A schema or migration change, a second record/notice language key, free-form
  language values, or an i18n npm dependency with its own runtime.
- Rewriting or translating historical todos.
