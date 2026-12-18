---
title: Bot Dispatch and Tier Routing
type: prd
project: y-agent
feature: bot-routing
status: active
---

# Bot Dispatch and Tier Routing

## Motivation

Every chat in the session tree runs on a bot: a named configuration binding a model, backend and endpoint. Bots differ widely in capability and cost. Before this feature, choosing which bot ran which session was ad hoc: a dispatching agent either hardcoded a bot name into instructions or let everything fall to the global default. Static topic-to-bot bindings ignore task shape: the same topic handles judgment-heavy planning and mechanical follow-up work. Routing semantics also drifted between prose and code; at one point every bot was labelled the same tier, so requesting a tier silently fell through to the default bot. Users and agents need routing that is predictable, inspectable as data, and principled about where expensive models go.

## Decisions

### Dispatch resolver (todos 4588 / 4593 / 4643 / 4727)

- A new chat's bot is chosen explicitly by its dispatcher, not implicitly at creation. The dispatcher runs `y bot resolve` describing the target chat and trace and passes the printed name as `--bot`, omitting `--tier`; an empty answer means omit `--bot`. Creation paths run no resolution; the worker runs the stored bot or the default pool. Existing chats keep their stored bot.
- The owner preference `bot_resolution` holds exactly three pairwise-different bot names: `default`, `fast` and `slow`. Any other row (missing/extra key, duplicate, legacy two- or five-key form) reads as policy off. `y bot policy show|set|clear` manages it; clearing is the kill switch.
- Routing input is the trace alone: a new chat on a trace whose open todo (pending / active / awaiting) carries the reserved tag `urgent` resolves to `fast`, `not-urgent` to `slow`, otherwise `default`; `urgent` wins when both tags are present. No tag, no trace, a closed todo or an unreadable todo resolves to `default`. Only the user's explicit instruction adds either tag; an agent never guesses urgency.
- The resolver is clock-independent: there is no peak window and no speed/nitro route split. The chat class (`manager` / `leader` / interactive) no longer selects a bot and remains diagnostic only (`class` in JSON output), so a tagless manager also gets `default`.
- It always names a bot: the policy bot (`source=policy`) when the policy is valid and its bot is enabled and runnable, otherwise `deepseek` (`source=default`) when the policy is absent, legacy, malformed, cleared, or its bot is missing, disabled or behind a broken pointer chain. `source=none` is returned on a subscription node; the resolver also returns no answer when a stored bot/backend or an explicit tier/effort/backend already decides the chat, or when an explicit bot differs from the policy answer (an explicit bot equal to the policy answer keeps `policy`).
- Only the user's explicit `--bot`, `--tier`, `--effort`, `--backend` or a capability pin (the search bots `px` / `grok-web` / `grok-x` with `--wait`) changes the resolved bot. Agents never choose a tier or effort by task shape; the earlier planning/review-to-tier1 and routines-to-tier3 policy is retired. Dispatch guidance lives in agent instructions, not code.

### Tier ladder and pool resolution

- Bots carry a nonempty set of capability tiers with independent nonnegative finite route weights: a four-level ladder from `tier0` (strongest, most expensive, frontier flagship), `tier1` (strong general model), `tier2` (capable mid-range, system default) to `tier3` (baseline, default for an unlabeled bot). The ladder is per-user data maintained through the bot CLI; the PRD fixes its semantics, not its membership. `tier0` is explicit user escalation only (bot pin or tier request).
- No filter given, or filters that yield no candidates, resolve again as a tier2 request, with a logged warning for an empty intersection; an empty tier2 pool falls back to the user's own global default bot, then a hard error. A user without bot configs has an empty universe and never inherits another user's bots or credentials. Pointer bots are excluded from candidacy; a name or backend pin can reach model-type inline configs that automatic tier pools exclude.
- One candidate is used directly regardless of weight. Multiple candidates draw by route weight: smooth weighted round-robin inside a tier pool, weighted random selection in any other pool. Unset weight counts as zero, a zero-weight bot never wins against weighted peers, and an all-zero pool counts as empty. Weight gates the new-chat draw, not membership: it does not equalize turns, tokens, requests or cost, and old or pinned chats consume no draw. Each tier membership's weight is independent and its round-robin state is isolated by owner, tier and member set, so editing one tier cannot disturb another.
- The chat records one tier: the requested tier when the bot serves it, else tier2 when served, else its strongest tier. Existing chats retain their persisted tier.
- Pool viability is guarded: create, update, delete and disable refuse making a previously viable tier non-viable (409) unless an explicit empty-pool flag is given. A viable pool needs one enabled, agent-type, non-pointer member and either one candidate or a positive-weight candidate. Existing empty pools do not block unrelated edits; the internal enabled-bit capability bypasses this guard, and usage refresh no longer drives enable/disable.
- Skills are never statically bound to tiers or bots; the phase-0 static allowlist was removed. A dispatch's bot comes from `y bot resolve` or an explicit user choice, never from the skill. New bots are graded onto the ladder empirically through the standardized onboarding exam, never by model reputation.

### Chat bot changes and backends

- An existing chat keeps its bot unless a later message names a different one; naming a bot on the same backend switches it (new name and tier persisted) and the rest of the conversation runs on it. The chat's backend stays fixed. A bot change takes effect on the chat's next run; a message into a running chat steers the turn in flight and that turn stays on the bot it started with.
- A re-bot requires an affirmative pin that resolves to a runnable config; an unknown name, disabled bot, wrong backend or broken alias chain keeps the chat on its current bot (logged) rather than falling back to tier2 and silently moving the conversation. A cross-backend pin on a non-running chat is rejected with 409 before the message is stored; a worker that still reaches an internal sender logs and keeps the current bot. The refusal exists because inline query backends have no session and each agentic backend resumes a different native session.
- A stored bot that resolves to nothing (deleted or disabled) is the one allowed substitution, drawn only from that chat's own same-backend pool (requested tier, otherwise tier2), never the global default. A later turn whose stored bot no longer has an entry for the pinned backend fails with a backend mismatch (409 before write; worker abort with the error text). No synthetic fallback and no chat-row rewrite. A chat with no stored backend uses the unfiltered resolver and never infers a backend from its session id.
- Connection entries: a bot may list an ordered array of `{backend, base_url, model?}` entries; the first is preferred and mirrored into row columns for legacy readers. Only `claude_code`, `codex`, `pi` and `dsh` may appear, at most three, with unique backend values; a malformed array falls back to the single derived entry and never broadens support. `agy` and inline bots are row-only; the API key stays row-level. Subscription auth is `claude_code` only, so codex/pi/dsh entries and subscription tiers cannot coexist. A new chat may pass a backend; a later send that includes it is rejected.
- Re-bot continuity within `claude_code` is free because model and provider credentials are per-invocation while the session lives in the CLI's own store keyed by session id and work dir. The three-model chain smoke test used one provider host, so host independence is argued rather than measured (resume state is a local file, while base URL, key and model are rebuilt each invocation). No context-window guard stops re-botting a long chat onto a smaller-context model.

### Resume context limit

- `resume_context_limit` on a bot is nullable: null inherits the global `Y_AGENT_RESUME_CONTEXT_LIMIT` (default 100000) that applies to every agentic bot (`claude_code`, `codex`, `pi`, `dsh`). `agy` is not gated because its usage totals the conversation rather than measuring a final request. Zero disables the gate for that bot; a positive value overrides the global limit. This does not change routing weights or tiers.
- Only a complete measured final request can trigger the gate (Claude main request, Codex rollout final request, Pi assistant usage, dsh final observed step; dsh is approximate because a retried step reads high). Launch averages, turn deltas and cumulative spend remain display-only. Admission checks the persisted bot first, so a requested bot switch cannot unlock an already-gated chat. The gate refuses only when the trusted measurement is at or above the effective limit and strictly older than the warm window (`Y_AGENT_RESUME_WARM_WINDOW_SECONDS`, default 300; 0 disables the grace period).

### Reasoning effort

- Reasoning effort is a per-launch explicit override: the newest explicit value among the launch inputs, not a sticky chat setting, and it cannot change while a process is already running. Carrying effort into a running chat (including closeout) is refused before append with a conflict error; a message without effort still steers. `y chat --at` with `--effort` is a CLI usage error because a wakeup payload carries no effort.
- Effort is gated by a capability declaration on the bot: allowed levels (a nonempty subset of low, medium, high, xhigh, max), evidence, and a binding of backend/type, model and base URL that excludes key, tier and weight. The declaration is effective only while the stored binding matches the row; a model, base URL or backend change makes it stale. A name pin to another bot uses the target row's declaration. Only the dedicated capability writer changes these fields; a full bot-config update does not touch them. Evidence is required when levels are set; clearing removes the declaration.
- Codex and agy accept low..xhigh; `claude_code` and `dsh` also accept max, so `max` on Codex or agy fails the launch. Pi supports no reasoning effort. agy receives effort as a separate flag next to the plain model id (a suffixed id conflicts); dsh maps the level into its launch patch (official DeepSeek route maps medium to high and xhigh to max; OpenRouter sends adaptive thinking).
- The gate runs only when effort is explicit, before routing is persisted, and again at admission before any append or chat creation (422 with the check detail, nothing written). A fresh chat without a bot pin filters the pool by the level; an empty pool is an error with no tier2 or default fallback. An existing chat bot, a bot pin or a re-bot target is checked on its own; if it does not declare the level or the re-bot target does not resolve, the launch fails without switching bots or keeping the previous bot running with the effort. An unsupported backend given effort also errors. An unsupported level is never mapped to a nearby level or another bot.
- Seeds are conservative and owner-scoped: they stamp only rows whose model matches the 2026-10-28 client/wire scan, are not provider confirmation, and omit xhigh, max and fable, so `--effort xhigh` fails closed until recorded with evidence. Effort is not passed by default on dispatches. The one self-escalation exception is a reasoning failure on a bot that declares `xhigh`: one step per sub-task, inside the review round cap, without resetting the repair budget. Tool, credential and VM errors do not escalate; `max` and `low` are user-only. Client-applied effort is filled from the transcript's assistant effort only when the recorded column is null. Launch history is not recorded (the table was dropped, todo 4086).

## Out of Scope

- Per-topic or per-skill bot bindings, and any skill-to-tier mapping, static or learned.
- Populating tier pools; an explicit tier3 request with an empty pool falls back to tier2.
- Automatic escalation or retry to a higher tier after a failed run.
- Cost- or budget-aware routing and load balancing beyond static per-bot weights.
- In-code enforcement of dispatch policy: `y bot resolve` remains an advisory preview, creation runs no resolution, and the worker honors explicit requests.
- Cross-backend chat continuity; a bot change is honored only within the chat's own backend.
- A web backend picker and per-entry API keys; distinct credentials per harness are a separate bot.
- xAI web/X request construction, parsing, citations, retries and inline worker lifecycle: owned by [xai-inline-search](xai-inline-search.md).
- A context-window guard on re-bot.
- Image input as a routing input; the dsh backend delivers attached images through its own tool (todo 4590).
