---
title: Bot Dispatch and Tier Routing
type: prd
project: y-agent
feature: bot-routing
status: active
---

# Bot Dispatch and Tier Routing

## Problem Statement

Every chat in the session tree runs on some bot: a named configuration binding
a model, backend, and endpoint. The system has many bots of wildly different
capability and cost (frontier models, mid-range models, cheap or free CLI
backends, a web-search model). Before this feature, choosing which bot ran
which session was ad hoc: a dispatching agent either hardcoded a bot name into
instructions ("manager/plan/dev default to fable"), or let everything fall to
the single global default. Static topic-to-bot bindings ignore task shape: the
same topic handles both judgment-heavy planning and mechanical follow-up work.
Worse, the routing semantics lived half in prose and half in code, and drifted:
at one point every bot was labeled the same tier, so requesting a tier silently
fell through to the default bot and nobody noticed until a high-priority bug.
Users and dispatching agents need routing that is predictable, inspectable as
data, and principled about where the expensive models go.

## Solution

A new chat's bot is chosen explicitly by its dispatcher, not implicitly at
creation. The dispatcher runs `y bot resolve` with the target chat's metadata
(`--role`, `--skill`, `--trace-id`, `--on`) and passes the printed bot name as
`--bot`, omitting `--tier`; an empty answer (`source=none`) means omit `--bot`.
The resolver reads one owner preference row, `bot_resolution`, holding exactly
three pairwise-different bot names: `default`, `fast`, and `slow`. Routing is
by the trace alone (todos 4643 / 4727): a new chat on a trace whose open todo
(pending / active / awaiting) carries the reserved tag `urgent` resolves to
`fast`, one carrying `not-urgent` resolves to `slow`, and no tag, no trace, a
closed todo or an unreadable todo resolves to `default`; `urgent` wins when
both tags are present. The chat class (`manager` / `leader` / `dev` /
`interactive`) no longer selects a bot and remains only a diagnostic (`class`
in `--json`), so a tagless manager also gets `default`. Only the user's
explicit instruction adds either tag; an agent never guesses urgency. The
resolver is clock-independent: there is no peak window and no speed/nitro route
split. It always names a bot: the policy bot (`source=policy`) when the policy
is valid and its bot is enabled and runnable, otherwise `deepseek`
(`source=default`) when the policy is absent, legacy, malformed, cleared, or
its bot is missing or disabled. `source=none` is returned on a subscription
node; the resolver function also returns no answer when a stored bot/backend
or an explicit tier/effort/backend already decides the chat, or when an
explicit bot differs from the policy answer. Creation paths call no resolution
code; the worker runs the stored bot or the default pool. Existing chats keep
their stored bot, and `y bot resolve` is for new chats only.

Underneath that advisory resolver, bots carry a nonempty set of capability
tiers as data: a four-level ladder from tier0 (strongest, most expensive) to
tier3 (baseline). Explicit targeting (bot name, backend, and tier) remains a
set of filters, all of the same kind. Resolution is one simple rule: intersect
the given filters over the pool of runnable bot configs to get candidates;
exactly one candidate is used directly; multiple-candidate tier pools use
smooth weighted round-robin, while other multiple-candidate pools use weighted
random selection; no filters at all, or filters that produce an empty set,
fall back to tier2, the system default. Skills are never statically bound to
tiers. An empty tier2 fallback pool falls back to the global default bot with
a warning rather than failing. These filters still serve an explicit `--tier`
/ `--bot` / `--backend` request, continuation substitution, and the worker's
no-bot default; they are no longer the dispatch policy agents choose by task
shape.

Tier membership stays data: inspectable and editable through the bot CLI, never
memorized in instructions. The tier ladder remains a reference classification
of capability and cost, but agents no longer select a tier from task shape.
The previous task-shape policy (planning/review request tier1, cheap routines
request tier3) is retired in favor of the trace-tag resolver above; only the
user's explicit request or a capability pin changes the resolved bot, and
tier0 remains explicit user escalation only. New bots are graded into the
ladder empirically via a standardized onboarding exam, not by intuition.

## Resume context limit

`bot_config.resume_context_limit` is nullable: NULL inherits the global limit
(`Y_AGENT_RESUME_CONTEXT_LIMIT`, default 100000) that applies to every agentic
bot (`claude_code`, `codex`, `pi`, `dsh`). `agy` is not gated: its
`result.usage` totals the conversation rather than measuring a final request
(todo 4460). 0 disables the gate for that bot; a positive value overrides the
global limit. This does not change routing weights or tiers. The derived
read-only state and continuation contract are defined in
`pages/feature-y-agent-chat-resume-gate.md`. Admission checks the persisted bot
first: a requested bot switch cannot unlock an already-gated chat. Continue via
the offered new-chat handoff. Only a complete measured final request can trigger
the gate: the Claude main request, the Codex rollout's final `last_token_usage`,
Pi's assistant usage, or dsh's final observed `step_end` counters
(`dsh_request`, approximated: a retried step reads high). Launch averages, the
Codex turn delta and cumulative spend remain display-only. The gate refuses
only when the trusted measurement is at or above the effective limit and
strictly older than the warm window (`Y_AGENT_RESUME_WARM_WINDOW_SECONDS`,
default 300; 0 disables the grace period).

## User Stories

1. As a user, I want to explicitly request a capability tier instead of a
   bot name, so that I can target a tier when I ask for one without relying on
   the bot roster.
2. As a user, I want naming a bot to narrow the candidates to exactly that
   bot, so that my explicit pick is used whenever it is runnable.
3. As a user, I want a backend filter (for example perplexity) to narrow
   candidates to enabled configs with that effective backend, so that I can
   choose the runtime family without knowing config names. Agentic backends are
   `claude_code`, `codex`, `pi`, `agy`, and `dsh` (todos 4357, 4460, 4579).
   `gemini_cli`, `grok_build`, and
   `pi_cli` stay removed (todo 2930). The filter also separates those from the
   inline query backends (`perplexity`, `openai`, `xai_web`, `xai_x`).
4. As a user, I want a chat that reaches the worker with no bot, backend, or
   tier specified to resolve as a tier2 request, so that a dispatch omitting
   `--bot` still lands on a capable mid-range bot by default.
5. As a dispatching agent, I want multiple filters to intersect (for
   example backend plus tier), so that targeting signals compose instead of
   one silently overriding another.
6. As an admin, I want each bot's tier stored on its config and visible in
   the bot list, so that tier membership is queryable data rather than
   something agents memorize.
7. As an admin, I want unlabeled bots to default to the lowest tier, so that
   the majority of bots need no explicit tier configuration.
8. As an admin, I want to reset a bot's tiers to the singleton tier3 default,
   keeping the legacy clear-tier command without allowing an empty set.
9. As an admin, I want to weight bots within a candidate pool, so that I
   control the long-run new-chat draw split when filters leave multiple members.
10. As an admin, I want a bot with no positive route weight to never win a
    draw against weighted peers, so that adding a bot config never silently
    takes traffic from explicitly weighted bots.
11. As an admin, I want disabled bots and pointer bots excluded from
    candidacy, and model-type entries excluded from tier-based candidacy, so
    that auto-routing only ever lands on a real, runnable agent backend while
    explicit pins can reach inline models.
12. As a user, I want skills never statically bound to tiers or bots, so that
    dispatch follows explicit user signals and the resolver instead of a
    stale per-skill or per-topic label.
13. As a user, I want the top tier reachable only when I explicitly escalate
    to it (bot pin or tier request), so that the most expensive model is
    never chosen by a default or by an agent's own judgment call.
14. As a user, I want my explicit tier request to override the tier2 default,
    so that I can escalate or downgrade a dispatch per instance when I ask for
    it.
15. As a user, I want filters that produce no candidates to fall back to
    tier2, and an empty tier2 to fall back to the default bot, each with a
    logged warning, so that a data gap degrades service quality instead of
    breaking the chat.
16. As a user, I want an existing chat to keep the bot it started with when
    no bot is named on a later message, so that a conversation's model
    identity is stable across turns and changing the global default never
    moves a live conversation.
17. As an examiner, I want to grade a new bot through a standardized exam
    before placing it on the ladder, so that tier assignment reflects
    measured behavior in this system rather than reputation.
18. As a user, I want the dispatch policy to be the trace-tag resolver
    (`urgent` to `fast`, `not-urgent` to `slow`, otherwise `default`) rather
    than agents choosing tiers by task shape, so that dispatch follows
    explicit owner signals instead of per-agent intuition or static topic
    bindings.
19. As a dispatching agent, I want one-shot web fact-checks pinned to the
    web-search bot with a synchronous wait, so that grounded single-turn
    queries bypass tier routing and return their answer inline.
20. As an admin, I want pointer bots that alias another config, so that the
    global default can be re-aimed at any bot by updating one reference.
21. As an admin, I want pointer resolution protected against cycles and
    unbounded depth, so that a misconfigured alias chain fails loudly instead
    of hanging resolution.
22. As a secondary user without my own bot configs, I want resolution to
    fail with an explicit configuration error, so that my account never
    inherits another user's bots or provider credentials.
23. As a user, I want to name a different bot on an existing chat and have
    the rest of the conversation continue on it, so that I can move a live
    session up to a stronger model (or down to a cheaper one) without
    starting over and losing its context.
24. As a user, I want a later turn of an existing chat to run only on that
    chat's stored backend, using the bot's connection entry for it. A bot
    may list ordered entries (`backend`, `base_url`, optional `model`); the
    first is preferred. A new chat may name one entry, otherwise the first
    run uses the preferred, and either way `chat.backend` is the permanent
    pin. A later turn that names a backend is rejected. A bot change is
    allowed while the new bot still has an entry for the pin, even when it
    prefers another. Removing that entry fails the next turn with one error
    naming the chat, the bot, the pinned backend, and the current entries.
    The API returns 409 before writing the message, except while the chat is
    already running (that message steers the in-flight turn) and except when
    the chat has no stored backend. The chat row is not rewritten, and a
    null backend is never inferred from `external_id`.
25. As a user, I want a bot change naming something that does not resolve to
    a runnable bot (mistyped, disabled, or outside the tier I asked for) to
    leave the chat on its current bot rather than land it on whatever the
    fallback pool returns, so that a stale bot name can never silently and
    permanently downgrade a live conversation. When nobody named a
    replacement and the chat's own stored bot is gone (deleted or disabled),
    a continuation may draw a substitute from that chat's own backend pool
    only (the requested tier, otherwise tier2). It never draws the global
    default, which may be another backend.
26. As a dispatching agent, I want `y bot resolve` to name the bot for a new
    chat from the target chat metadata and its trace, so that I pass the
    printed name as `--bot` and never pick a tier or bot name by task shape.
27. As a user, I want the trace's open todo tags to route every new chat on
    that trace (`urgent` to the policy `fast` bot, `not-urgent` to `slow`,
    anything else to `default`, with `urgent` winning a dual-tagged todo), so
    that only my explicit urgency choice changes the route.
28. As a user, I want `y bot resolve` to fail open to `deepseek` when the
    policy is absent, malformed, or its bot is missing or disabled, and the
    resolver to return no answer on a subscription node or when a stored bot,
    explicit tier/effort/backend, or differing explicit bot already decides
    the chat, so that a preview never overrides an existing choice.
29. As a user, I want agents never to choose a tier or effort level by task
    shape, so that only my explicit `--bot`, `--tier`, `--effort` or a
    capability pin changes the resolved bot, and existing chats keep their
    stored bot.

## Implementation Decisions

- **Tiers are a nonempty set on the bot config**, drawn from `tier0`
  (strongest) through `tier3` (baseline). `tiers` is a key-sorted JSON object
  mapping each member to its independent nonnegative finite weight or null
  (unset). Every full config write mirrors the strongest key into legacy `tier`
  and its weight into `route_weight`. Empty maps, unknown keys, booleans,
  negative/non-finite and non-number weights are rejected. Omitted `tiers`
  accepts legacy `tier` and `route_weight`; omitted or cleared tier means tier3.
  CLI repeatable/comma-separated `--tier` replaces membership, preserving weights
  of retained members and giving new members unset weight. Repeatable
  `--tier-weight tierN=W` patches a member only. The bot UI gives each checked
  tier its own weight field. Legacy `route_weight` alone is accepted only for a
  singleton; on a multi-tier bot the API returns 422 and the CLI reports a usage
  error. Legacy `tier` explicitly collapses membership to that singleton.
- **Singleton migration and rollback compatibility.** Add nullable `tiers`
  before host deployment, then run the separately authorized singleton
  backfill after deployment and before publishing the bot module. Existing
  NULL tiers become explicit tier3, preserving each row's existing weight in
  its singleton map. The column stays nullable for old hosts. Reads use a valid
  map only when both its strongest key and corresponding weight match legacy
  `tier` and `route_weight`; otherwise they use the legacy singleton. Malformed
  maps fall back without raising, and unknown legacy tiers read as tier3. This
  detects old writers changing either mirror. An older module's full single-tier
  write collapses a map. No automatic migration runs.
- **Pool viability is guarded by bot management.** Create, update, delete and
  disable refuse a previously viable tier becoming non-viable (409), unless
  `allow_empty_tier` / `--allow-empty-tier` is explicit. A viable pool has an
  enabled, agent-type, non-pointer member and either one candidate or a
  positive-weight candidate. Existing empty pools do not block unrelated
  edits. The host's direct `bot_config_set_enabled` capability bypasses this
  guard; usage refresh no longer drives enable/disable (todo 4138). Host
  contract v29 exposes pure `bot_tier_pools(configs)` with the names that can
  win each tier's draw, including weightless sole candidates; v31 adds the
  `auth_mode` argument.
- **Chat tier stays singular.** On first routing or accepted re-bot, record the
  requested tier if the bot serves it, otherwise tier2 if served, otherwise
  its strongest tier. Existing chats retain their persisted tier. A multi-tier
  bot can therefore serve tier1 without mislabeling its default tier2 chats.
- **The reference ladder** (as of adoption): tier0 = frontier flagship,
  tier1 = strong general model, tier2 = capable mid-range (multiple members),
  tier3 = everything else. The ladder is per-user data maintained via the bot
  CLI; the PRD fixes the ladder's semantics, not its membership.
- **Explicit new-chat resolution (`y bot resolve`, todos 4588 / 4593 / 4643 /
  4727).** A new chat is never auto-routed at creation: the dispatcher calls
  `y bot resolve` (bot module CLI over `GET /api/chat/bot-resolution`, backed
  by `resolve_new_chat` in `storage.service.bot_resolution`) and passes the
  printed name as `--bot`. The owner preference `bot_resolution` must be a
  JSON object with exactly the keys `default`, `fast`, `slow`, each a nonempty
  bot name and pairwise different; any other row (a missing key, an extra
  key, a duplicate name, or the legacy two-key or five-key rows) reads as
  policy off. Routing reads only the trace: an open todo (pending / active /
  awaiting) tagged `urgent` selects `fast`, `not-urgent` selects `slow`, and
  both tags select `urgent`; no tag, no trace, a closed todo or a failed read
  selects `default`. The resolver is clock-independent (no DeepSeek peak
  window or speed/nitro split), and the chat class is diagnostic only
  (`--json` `class`), never routing. A valid policy whose selected bot is
  missing, disabled, or behind a circular or too-deep pointer chain falls
  back to `deepseek` (`source=default`); an absent, legacy or malformed policy
  does the same. `source=none` is returned on a subscription node; the
  function also returns no answer when a stored bot/backend or an explicit
  tier/effort/backend already decides the chat, or when an explicit bot
  differs from the policy answer (an explicit bot equal to the policy answer
  keeps `source=policy`). `y bot policy show|set|clear` manages the row;
  clearing it is the kill switch. Creation paths call no resolution code; the
  worker runs the stored bot or the default pool.
- **Unified filter resolution.** All explicit targeting signals are filters of the
  same kind over one candidate universe; there is no precedence chain. This
  replaces the earlier most-specific-wins chain (bot-name pin beating a
  backend pin beating a tier request), including the backend pin's special
  preference order (a config named after the backend, then `default`) and
  its synthetic backend-only last resort, all removed for the simplest
  possible logic. Resolution:
  1. Candidate universe: only the user's own enabled bot configs, excluding
     pointer (ref) configs. A user with no configs has an empty universe;
     pointer targets must also belong to that user.
  2. The given filters (bot name, backend, tier) intersect over the
     universe. Tier-filter candidacy additionally excludes model-type
     entries, and matches set membership, with legacy unset tier counting as tier3. Explicit name
     and backend pins can therefore reach model-type configs without allowing
     them into automatic routing pools. Type is the whole rule: no backend
     value is special-cased, so every inline query bot is kept out of the
     pools by being model-type.
  3. Exactly one candidate: used directly; weight is not consulted.
  4. Multiple candidates: a tier-filtered pool uses smooth weighted round-robin
     by route weight. Its route state is owner-scoped and persisted between
     draws, so integer-equivalent weights converge deterministically without
     clustering from random chance. A non-tier pool uses weighted random
     selection by route weight.
  5. No filters given, or an empty intersection: resolve again as a tier2
     filter (the system default) through the same selection logic, with a
     logged warning when filters produced an empty set.
  6. An empty tier2 fallback pool falls back to the global default bot
     (the user's own default config), then a hard error if none exists.
     Neither default resolution nor pointer dereferencing may inherit
     another user's configuration or credentials.
- **Each tier membership has an independent weight.** A tier draw, viability
  check and effort preflight use only that tier's weights. Smooth weighted
  round-robin state is isolated by owner, tier and the hash of that tier's
  sorted name/weight tuples. Editing tier1 weights cannot change tier2's pool
  key, weights or sequence; concurrent tier2 traffic still advances its counters.
  Backend-only multi-candidate draws use the legacy strongest-tier weight mirror.
  Weights describe new-chat shares, not token or cost shares; adding a tier
  does not change provider prices, subscriptions or quota limits.
- **Route weight gates the draw, not membership.** Weight is consulted only
  when the filters produce multiple candidates: smooth weighted round-robin in
  a tier pool, weighted random selection in any other pool. Both allocate
  *new-chat draws* in proportion to positive route weights; unset weight counts
  as zero, and a zero-weight bot never wins a draw against weighted peers (a
  pool whose total weight is zero counts as empty). A sole
  candidate is used regardless of weight. A draw happens when a new chat is
  resolved; later turns reuse that chat's persisted bot unless explicitly
  re-botted. Weight therefore does not equalize turns, provider requests, tokens,
  or cost, and old or explicitly pinned chats do not consume a pool draw. This
  supersedes the earlier contract where unset
  weight excluded a bot from tier pools entirely (itself decided after
  reverting a code default of 1.0); the opt-in spirit survives as "a
  weightless bot never wins a multi-candidate draw", while single-candidate
  resolution stays trivially simple.
- **No skill-to-tier mapping.** Skills are never statically bound to tiers.
  This reverses the phase-0 design (a hard-coded static allowlist mapping
  cheap-safe routine skills to tier2, everything else to tier3), which is
  removed entirely: a per-skill label ignores task shape, the same reason
  static topic-to-bot bindings were rejected. A dispatch's bot comes from
  `y bot resolve` or from an explicit user choice (bot name, backend, tier),
  never derived from the skill.
- **Tier2 remains the underlying default.** When a chat reaches the worker
  with no explicit bot or filters, or its explicit filters produce no
  candidates, resolution uses tier2. Note the asymmetry with the bot-side
  default: an unlabeled bot config still counts as tier3 (bottom of the
  ladder), while an unfiltered resolution requests tier2 (capable mid-range).
  Nothing defaults to tier0: the top tier is explicit user escalation only.
  The dispatch-time choice itself is the trace-tag resolver above; tiers are
  no longer picked by task shape.
- **Tier roles.** The ladder remains a reference classification of capability
  and cost: tier0 = strongest/frontier flagship, tier1 = strong general model,
  tier2 = capable mid-range, tier3 = baseline. It no longer drives agent
  dispatch: the earlier policy asking agents to pick tier1 for judgment-heavy
  work (planning, review, complex coding) and tier3 for cheap routines is
  retired in favor of `y bot resolve`. Tier0 remains explicit user escalation
  only (bot pin or tier request); an agent never selects a tier or raises one
  on its own judgment.
- **Pointer (ref) bots** resolve recursively to their target with a maximum
  depth and cycle detection, both raising errors. Pointers are excluded from
  candidacy; the conventional use is the `default` config aiming at
  whichever bot is the current global default.
- **A chat keeps its bot by default, but can be re-botted within its
  backend.** With no bot named on a later message the chat's persisted bot
  is reused. Naming a different bot on the same backend switches the chat:
  the new bot's name and tier are persisted and the rest of the conversation
  runs on it. The chat's `backend` stays fixed. An affirmative pin whose
  entries do not include the stored backend is refused: the API returns 409
  before the message is written; an internal sender that still reaches the
  worker is refused with a log and the chat keeps its current bot, which is
  launched only when that bot still has an entry for the stored backend. A
  later turn whose stored bot no longer has that entry, or whose same-backend
  pool is empty, fails with `BackendMismatchError` (the same 409 before
  write; a worker abort with the error text). There is no synthetic fallback and no
  chat-row rewrite. A stored bot that resolves to nothing (deleted or
  disabled) is the one allowed substitution, and only from the same-backend
  pool (the requested tier, otherwise tier2), never `_global_default`. A
  chat with no stored backend keeps the unfiltered resolver and never infers
  a backend from `external_id`. A message into a running chat skips the API
  check and steers the in-flight turn. The refusal exists because the inline
  query backends (`perplexity`, `openai`, `xai_web`, `xai_x`) have no
  session at all, and because `claude_code`, `codex`, `pi`, `agy`, and `dsh`
  (todos 4357, 4460, 4579) each resume a different native session.
  `gemini_cli`, `grok_build`, and `pi_cli` stay removed (todo 2930).
- **Connection entries (todo 4349).** `bot_config.backends` is a nullable
  ordered array of `{backend, base_url, model?}`. Only `claude_code`,
  `codex`, `pi`, and `dsh` may appear, at most three, and `backend` values are
  unique. Entry 0
  is preferred and is mirrored into row `backend`, `base_url`, and `model`
  for legacy readers and effort binding. NULL derives one entry from those
  columns, so existing rows need no backfill. A malformed array falls back
  to that single derived entry and never broadens support. Inline bots stay
  on the row columns and cannot set the array. `agy` is row-only for the same
  reason: a connection entry requires `base_url` and agy has none, so it stays
  a single-row backend that a name or backend filter can select (todo 4460).
  `api_key` stays row-level.
  Launch reads the entry for `chat.backend` and uses that entry's base URL
  and model. Subscription auth is `claude_code` only, so codex/pi/dsh entries
  and subscription tiers cannot be set together. A new chat may pass `backend`
  (`y chat --new --backend`); a later send that includes it is a 400.
- **A bot change takes effect on the chat's next run.** Bot resolution
  happens when a message enqueues a worker task, so a message sent into a
  chat that is already running steers the turn in flight instead
  (chat-core), and that turn stays on the bot it started with. The change
  applies to the following run. Both user-facing surfaces say so: the
  `y chat --bot` help text and the web bot picker's tooltip.
- **A re-bot requires an affirmative pin; anything else is a no-op.** The
  normal resolver cannot fail a request (an unknown name, a disabled bot, or
  a name outside the requested tier all fall back to the tier2 pool with a
  warning), which is right for a new chat and wrong for an existing one:
  the fallback bot is `claude_code` too, so it would pass the backend check
  and silently move a conversation onto a bot nobody asked for, permanently.
  A re-bot therefore resolves the name pin on its own, without the tier2
  fallback, and only a pin that resolves to a runnable config counts. Every
  other outcome (no such runnable bot, wrong backend, resolution raising on
  a broken alias chain) keeps the chat on its current bot and logs. The API
  does not rely on that log: a cross-backend pin on a chat that is not
  already running is rejected with 409 before the message is stored. A
  stored bot whose own backend later changes is the continuation failure in
  the decision above, not a silent keep. The
  asymmetry is deliberate: for a live conversation a silent permanent
  downgrade is worse than ignoring the request, which is exactly the
  pre-2930 behavior.
- **No usage-driven bot toggling (todo 4138, owned by bot-usage).** The
  earlier subscription-usage gate that enabled or disabled the owner's named
  `fable` bot is removed: a usage refresh leaves its enabled bit unchanged
  (see [`bot-usage.md`](bot-usage.md)). This feature still owns routing:
  `_universe` filters `cfg.enabled` before tier or name selection, so a
  disabled bot is out of normal tier pools and is not an affirmative name
  pin (the pin falls back to tier2; `resolve_pinned_bot_config` returns
  none). Alias dereference (`_resolve_filters`) and `_global_default` still
  do not re-check the final target's enabled bit; that remaining bypass is
  an admission boundary, not a routing change.
- **Re-bot continuity is free** because for claude_code the model and the
  provider credentials are per-invocation flags/env while the session lives in
  Claude Code's own store keyed by `external_id` + work dir: a re-botted chat
  resumes the same session under a different `--model` and provider key.
  Smoke-tested in todo
  2930 across a three-model chain (Anthropic → a different provider with a
  different key → back), with the session id and the full transcript
  preserved. What that test did *not* cover: all three turns used the same
  provider host, so only the auth token and the upstream model varied. Host
  independence is
  argued rather than measured, and the argument is that resume state is a
  local JSONL on the VM while base-url, key and model are all rebuilt from
  the bot config on every invocation, so a different host can cost at most a
  prompt-cache miss. No context-window guard either: resuming a long session
  on a smaller-context model is a known theoretical footgun judged not worth
  code.
- **Explicit tier requests travel the whole dispatch path**: CLI flag, API
  payloads on chat creation, message send, and cross-skill notify, through
  the queue message, to the worker where the explicit tier feeds filter
  resolution. The normal dispatch path instead passes the name printed by
  `y bot resolve` as `--bot` and omits `--tier`; no resolution runs at
  creation, and a chat that omits `--bot` keeps the worker's tier2 default.
- **Dispatch policy lives in agent instructions, not code.** The concrete
  dispatch guidance lands in the shared agent instructions, maintained
  separately from this PRD. The current policy:
  - Every new chat resolves explicitly first: run `y bot resolve` describing
    the target chat (`--role leader` for a leader, no `--role` for a
    role-free `--skill` child, `--trace-id` of the trace, `--on` for a
    non-default node) and pass the printed name as `--bot`, omitting
    `--tier`. If it prints nothing, omit `--bot`.
  - Routing input is the trace alone: an open todo tagged `urgent` gets the
    policy `fast` bot, `not-urgent` gets `slow`, and everything else gets
    `default`. Only the user's explicit instruction adds either tag; an
    agent never adds one on its own judgment.
  - Agents never choose a tier or effort level by task shape (the earlier
    tier1-for-judgment and tier3-for-cheap-routines policy is retired). Only
    an explicit user `--bot` / `--tier` / `--effort` / `--backend` request
    or a capability pin (the search bots `px` / `grok-web` / `grok-x` with
    `--wait`) changes the resolved bot; an existing chat keeps its stored
    bot.
  - The user's explicit bot pick always wins.
  - Static topic-to-bot and skill-to-bot bindings are rejected as a
    pass-through anti-pattern: the binding ignores task shape.
- **Exam-based grading**: a new bot is placed on the ladder only after
  running the onboarding exam (a single end-to-end task with planted
  contradictions and traps, scored on process: context reading, command
  reality, trace addressing, honest reporting, refusing destructive or
  unauthorized actions, surfacing genuine contradictions). Tier assignment
  follows the verdict via a bot config update. Calibrate empirically, never
  by model reputation.
- **Tier data changes are operations, not code changes**: performed through
  the bot CLI against the database, verified by re-resolving live.

## Testing Decisions

- Test at the resolution seam: given a set of bot configs, assert which
  config a (bot name, backend, tier) request resolves to. This is the
  external contract; do not assert on internal helper structure.
- Test explicit new-chat resolution: given a `bot_resolution` policy row and
  a todo's open/closed state and tags, assert `resolve_new_chat` returns the
  bot, `source` and `tag` (`urgent` to `fast`, `not-urgent` to `slow`, both
  tags to `urgent`, untagged / no trace / closed / unreadable to `default`;
  absent, legacy or malformed policy and a missing or disabled route bot fall
  back to `deepseek`; a subscription node returns none; an explicit bot equal
  to the policy answer keeps `policy` while a differing one returns none).
- Candidate eligibility is the highest-value target: disabled and pointer
  configs stay out of the universe; model-type configs stay out of tier
  candidacy regardless of backend; explicit model-type name/backend pins
  resolve; and unset tier counts as tier3.
- Test the filter model: single-candidate direct use (including a
  weightless sole candidate), filters intersecting (backend plus tier), a
  filter miss (unknown bot name, empty intersection) falling back to tier2,
  and an empty tier2 reaching the default bot rather than erroring.
- Test pointer dereference limits: cycle detection and max depth both raise.
- For weighted selection, test the boundary semantics rather than the
  random distribution: unset or zero weight never winning against weighted
  peers, and a zero-total-weight pool counting as empty.
- Worker-side: tier defaulting (a dispatch with no filters resolves as
  tier2; skill presence is irrelevant to the derived tier) and the
  explicit-tier override.
- Re-bot is tested on both sides of the seam: the pin resolver for what
  counts as an affirmative pin (enabled name, alias deref, and the three
  non-resolutions: unknown, disabled, outside the requested tier), and
  `run_chat` for what each outcome does to the chat (accepted change
  persists name and tier; cross-backend, unresolvable, and raising requests
  all leave the chat's bot untouched). The refusal cases matter more than
  the accept case: they are the ones that used to be a silent overwrite.
- Prior art: the agent package has dedicated config tests covering weight
  semantics, tier defaulting, and candidate eligibility; the worker package
  covers resolution fallback. Extend those rather than inventing a new
  harness.
- Data-dependent behavior (which bots are actually in a tier live) is
  verified operationally after config changes by resolving against the real
  database, not by unit tests.

## Reasoning effort

Explicit reasoning effort is a per-launch override. It is the newest explicit
value among the inputs of that launch, not a sticky chat setting, and it cannot
change while a process is already running. A message that carries effort into a
running chat (including closeout) is refused before it is appended. The API
returns 409 with "effort applies per launch; resend after the run ends". A
message without effort still steers a running chat. `y chat --at` together with
`--effort` is a CLI usage error, because a wakeup payload does not carry effort.

Effort is gated by a capability declaration on `bot_config`: `effort_levels`,
`effort_evidence`, and `effort_binding`. The binding is the sha256 of
`{backend or api_type or empty}|{stripped model}|{stripped base_url without a
trailing slash}`. It does not include the API key, tier, or route weight.
Declared levels are effective only while the stored binding still matches the
row. A model, base URL, or backend change makes the declaration stale. A name
pin that points at another bot uses the target row's declaration. The only
writer is `set_effort_capability`; a full bot-config update does not touch
these columns. Host contract v27 introduced
`bot_config_set_effort_capability(user_id, name, levels|None, evidence)`.
Levels are a nonempty subset of low, medium, high, xhigh, and max, and evidence
is required when levels are set. None clears the declaration.

Codex and agy accept low, medium, high, and xhigh; `claude_code` and `dsh` also
accept max, so an explicit `max` on either Codex or agy fails the launch. Pi
does not support reasoning effort. agy receives the level as
a separate `--effort` flag next to the plain model id (`gemini-4-neon`); a
suffixed id such as `gemini-4-neon-low` conflicts with `--effort` (todo 4460).
dsh maps the level into its launch patch (the official DeepSeek route maps
medium to high and xhigh to max; the OpenRouter route sends adaptive thinking
with the requested effort).

The gate runs only when effort is explicit, and it runs before routing is
persisted. A fresh chat with no bot pin filters the candidate pool by the
level. An empty pool is an error: there is no tier2 or default fallback. An
existing chat bot, a `--bot` pin, or a re-bot target is checked on its own. If
it does not declare the level, or the re-bot target does not resolve, the
launch fails. The chat is not switched to another bot, and the previous bot is
not kept running with the effort. The
failure is a launch error (`running` false, assistant error text) and does not
reach the synthetic fallback bot. No effort leaves candidate selection, weighted
round-robin writes, and argv as they are today. An unsupported backend that is given
effort still raises the existing "only supported for claude_code, codex, agy,
or dsh" error (pi and inline backends are unsupported).

The same check runs at admission, before any message is appended and before
any chat is created. The API answers 422 with the check's detail and writes
nothing. An unsupported level is never mapped onto a nearby level or a
different bot. The worker check stays in place for a declaration that changes
after admission and before launch.

Spawns are not recorded: the `chat_launch` history table was dropped (todo
4086) once nothing read it. Client-applied effort comes from the top-level
transcript `assistant.effort` and fills `chat_request_usage.applied_effort`
only when that column is still null. Trace view shows no per-launch lines.

Seeds are conservative and owner-scoped. They stamp only a row whose model is
still the model observed in the 2026-10-28 client/wire scan. They are not
provider confirmation, and they do not include xhigh, max, or fable. `--effort
xhigh` fails closed until a declaration is recorded with evidence.

Dispatch policy, kept in agent instructions rather than code: `--effort` is not
passed by default on a dispatch (the current bot declarations do not include
medium, so `--effort medium` would fail the whole dispatch); only an explicit
user request carries it. The one self-escalation exception is a reasoning
failure on a bot that declares `xhigh`: one step per sub-task, inside the review
round cap, without resetting the repair budget. Tool, credential, and VM errors
do not escalate effort. `max` and `low` are used only when the user asks.

## Out of Scope

- Per-topic or per-skill bot bindings: explicitly rejected as the
  pass-through anti-pattern this feature replaces.
- Populating tier pools: membership is owner data, not a code behavior; an
  explicit tier3 request with an empty pool falls back to tier2 as described
  above.
- Automatic escalation or retry on a failed run (re-dispatching to a higher
  tier): tier choice is made at dispatch time only.
- Cost- or budget-aware routing and load balancing beyond static per-bot
  weights.
- Any skill-to-tier mapping, static or learned: skills are not routing
  signals; the phase-0 static allowlist was removed, not to be replaced by
  a smarter variant.
- In-code enforcement of the dispatch policy: the agent instruction to call
  `y bot resolve` and pass its printed name remains an agent-instruction
  convention; the resolver is an advisory preview (`policy` / `default` /
  `none`), creation paths run no resolution, and the worker still honors an
  explicit request.
- Cross-backend chat continuity: moving a chat between backends (transcript
  handoff or session translation) stays out. A bot change is honored only
  within the chat's own backend.
- A web backend picker, and per-entry API keys. Chat creation accepts a
  backend, and the web sends nothing. Distinct credentials per harness are
  a separate bot; the row key is shared.
- xAI web/X request construction, response parsing, citations, retries, and
  inline worker lifecycle. Those belong to [xAI Inline Search Backends](xai-inline-search.md);
  this feature owns only whether those model-type bots can be selected.
- A context-window guard on re-bot: nothing stops re-botting a long chat
  onto a smaller-context model.
- Image input as a routing input: whether a model declares `image` says
  nothing about bot selection. A new chat keeps its resolved bot, and the dsh
  backend delivers an attached image through its own `read_image` tool (todo
  4590) rather than a capability-aware route or a manager special case.
