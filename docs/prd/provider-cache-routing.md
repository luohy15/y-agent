---
title: Provider Cache Routing
type: prd
project: y-agent
feature: provider-cache-routing
status: active
---

# Provider Cache Routing: Observation, Aggregation, Routing and Exclusion

## Problem Statement

y-agent's dsh traffic is almost entirely repeated-prefix prompt tokens: an
agentic chat resends its system prompt, rules, tool schemas and growing
conversation on every request. The 8-day production baseline (2026-12-07..14,
53,435 requests) shows a 94.82% cache share overall and 94.70% on dsh, but that
figure hides a regression: the steady state was 96.7-97.7% on 12-06..09, then
fell to 85.99% and 86.03% on 12-13/14. The same baseline shows the shape an
optimization must respect: a chat has a median of 46 requests over 1.4 rounds,
in-flight concurrency averages 1.93 (peak 12), the prompt is p50 72k / p99 238k
against a 1M window, and the median round gap is 15-60 minutes, which is
roughly the lifetime of a cross-round prefix on one upstream.

The share lost on a round's first request is 19.8% of all uncached input.
Within a round, cache reuse is already 95-97%, so the recoverable loss is
concentrated at the round boundary and at new chats. Two causes were possible
and could not be separated without request-level data: the prefix has expired
(time) or the request landed on a different upstream (rotation). OpenRouter
rotation is real. The Analytics provider dimension from todo 4751 attributed
Morph at 67.6%, BaseTen at 68-71%, Together at 47-49% and Makora at 17.4%,
against Nebius at 94.8-95.8% and Ionstream at 97-98.6%; dropping the three
worst providers is estimated to return the aggregate to about 90-91%.

The ledger could not answer which upstream actually served a request, so the
exclusion effect could not be measured per request, and any routing change
would have been a guess. The user's requirement is to make cache reuse as high
as it can be in the real usage shape, not merely to blacklist a bad provider.

## Solution

Three joined pieces, none of which changes a routing default:

1. **Observe** the upstream provider on each OpenRouter-routed dsh request. The
   module-owned OpenRouter plugin asks OpenRouter for response metadata and
   appends the selected endpoint to the per-chat observation spool it already
   writes the reported cost to. Worker closeout pairs each observation with the
   dsh step it belongs to and writes it on that step's ledger row.

2. **Aggregate** read-time over the ledger: provider x local hour requests and
   cache share, the same share metric the cache-share-monitor routine uses,
   plus a coverage block and an exclusion review whose counterfactual is
   computed from the same rows. A read-only OpenRouter Analytics pull
   reconciles one day without writing any usage window.

3. **Exclude** providers through a routing edit on the OpenRouter preset the
   bot's model string pins (`<vendor>/<model>@preset/<slug>`), behind a dry run,
   a three-provider floor, a 14-day review deadline, an append-only audit trail
   and a one-line restore. The recommendation is a proposal the owner confirms;
   nothing enables an exclusion by itself.

The bot table's `openrouter_config` column is dropped (todo 4762,
`migration/4762_drop_bot_openrouter_config.sql`) and is not a write target:
provider routing, `service_tier` and generation parameters are
maintained in the preset, so one model string routes the same way on every
backend and skin. Until the preset write path lands, `exclude`/`clear` refuse
rather than writing a routing object.

Session affinity and `service_tier` changes are deliberately out of this round:
the shape says per-chat affinity is affordable (low concurrency, one long burst
per chat), but its gain cannot be separated from the provider effect until
request-level provider data exists. A `service_tier` is preset data, so this
feature never chooses one.

## User Stories

### Observation

1. As the owner, I want the provider that actually served a request recorded on
   that request, so that a cache miss can be attributed to rotation or expiry
   instead of being inferred from account-level analytics.
2. As the owner, I want the observation to be the provider's own selection
   (`openrouter_metadata.endpoints.available[selected]`, the endpoint tag when
   present, else the provider name), so that one request maps to one upstream
   even when a fallback served it.
3. As the owner, I want the observation to ride the existing per-chat spool, so
   that no new node file, API route or dashboard write is introduced.
4. As the owner, I want a request whose response carries no metadata to record
   no provider rather than a guess, so that coverage is honest and aggregation
   never invents an upstream.
5. As the owner, I want the official DeepSeek route and every non-OpenRouter
   launch to keep byte-identical requests, so that observation cannot change
   routing or cache behavior.
6. As the owner, I want a retried request to record the upstream that finally
   served it, so that the row describes the response rather than the attempt.

### Aggregation

7. As the owner, I want provider x local hour request counts and cache share,
   so that a regression can be read per upstream and per day without a new
   provider dimension table.
8. As the owner, I want the cache-share denominator to be
   `cache_read / (input + cache_read + cache_write)` with `input` as fresh
   uncached prompt tokens, so that the number matches cache-share-monitor and
   the existing usage report.
9. As the owner, I want an endpoint tag such as `morph/fp8` folded to its first
   segment, case-folded, so that one provider is one bucket across tag and name
   variants.
10. As the owner, I want a coverage block that says how many ledger rows and
    how many dsh rows carry a provider, so that a share computed from a subset
    is never read as the whole.
11. As the owner, I want `--review` to add a per-provider "share without this
    provider" counterfactual and a bounded greedy recommendation, so that a
    candidate exclusion has a quantified expected gain before it is applied.
12. As the owner, I want a read-only reconciliation of one day against
    OpenRouter's own provider dimension, so that the ledger's attribution can
    be checked against the provider's numbers without a second writer.
13. As the owner, I want to inspect one chat's provider mix, so that a specific
    session's rotation can be diagnosed directly.

### Routing and exclusion

14. As the owner, I want the exclusion list to live in the OpenRouter preset the
    model string already pins, so that the exclusion reaches every backend and
    API skin through one pointer rather than a bot row only dsh can read.
15. As the owner, I want `exclude --dry-run` to show the exact resulting config
    and provider count before anything is written, so that a routing change is
    previewable.
16. As the owner, I want an unknown or non-serving provider slug refused, and
    fewer than three remaining usable provider families refused, so that an
    exclusion cannot hard-fail the bot.
17. As the owner, I want `--recommended` to read the aggregation review and
    propose its candidates, so that the data informs the list but only my
    explicit command applies it.
18. As the owner, I want every apply to record a 14-day review deadline and an
    append-only before/after row, so that a stale exclusion is visible and every
    change is auditable.
19. As the owner, I want `clear` to restore the list that stood before the
    current exclude series, refusing when the list changed outside the module,
    so that rollback cannot overwrite a manual list.
20. As the owner, I want a bot that pins no preset to be refused by
    `exclude`/`clear` instead of silently written elsewhere, so that an
    exclusion never lands in a place a launch ignores.

### Acceptance

21. As the owner, I want a real launch's spool to carry a non-empty provider on
    every request, so that observation is proven end to end and not only by a
    replayed stream.
22. As the owner, I want provider-annotated rows to appear in the ledger for a
    deployed chat at 95% or better dsh coverage, so that aggregation rests on
    real traffic.
23. As the owner, I want one completed day's provider reconciliation to differ
    from Analytics by at most 5% in total requests and 3 percentage points in
    each provider's share, so that the ledger's attribution is trustworthy.
24. As the owner, I want a no-write launch's staged patch, request bytes and
    `y bot get` output unchanged, and the usage API's existing payload to stay
    provider-free, so that observation adds no behavior or schema surprise.
25. As the owner, I want the additive migration to add one nullable column with
    no backfill and no row rewrite, so that 180-day retention and existing
    reports are untouched.
26. As the owner, I want a restore command and a recorded rollback for every
    exclusion, so that a routing experiment is reversible in one line.

## Implementation Decisions

### Observation on the dsh OpenRouter route

The `dsh-openrouter-usage` plugin (module bundle `agent`, staged as
`cc-<chat_id>-openrouter.mjs`; a host fallback copy exists for a missing or
invalid bundle) is the only observation point. It adds
`X-OpenRouter-Metadata: enabled` to both OpenRouter mounts (the direct mount and
the Cloudflare AI Gateway mount) and leaves the request body, model and route
bytes alone. A live probe of the production gateway confirmed that the header
is forwarded and that the terminal event carries `openrouter_metadata`.

From the SSE `data:` payload it reads the top-level
`openrouter_metadata.endpoints.available` array, selects the entry with
`selected: true`, and records its `tag` when present, else its `provider`. The
production responses observed so far carry a `provider` but no `tag`, so the
name fallback is the live path and the tag-first rule is future-proofing. The
plugin appends `{at, provider, generation_id}` to the same per-chat spool as
the cost line; `generation_id` comes from the `x-generation-id` response header
and is diagnostic only. No metadata, no selected endpoint or no spool path
means no line, never a fabricated one. Non-streaming responses are not
observed; dsh is always streamed. The official DeepSeek route does not mount
the plugin, so its requests are unchanged.

### Per-step attribution

The spool is truncated at every launch (`dsh_openrouter.install`), so all lines
belong to that turn. Worker closeout reads the spool once and pairs provider
lines with the turn's steps: a line belongs to the step with the latest start
at or before the line's time, provided the line falls inside that step's own
span plus a 2-second tolerance. Within one step the last line wins, because a
retried request's final line is the upstream that served it. A line outside
every step's span is dropped instead of guessed onto a neighbor.

The line's `at` is the node's `Date.now()` and a step start is the worker's
`time.time()` when it reads `step_start`, so the comparison treats both as
near-true NTP-synced clocks. The tolerance extends only past the step's end:
if the worker's step start is read later than the line, the line can be missed
or stay with the previous step. That direction under-covers; it never
misattributes a line to a later step. If a deployed turn's coverage is low,
the first thing to extend is a small tolerance before the step's start, not the
attribution heuristic.

### Ledger column

`model_request_usage.provider` is a nullable `TEXT` column (migration
`4758_provider_observation.sql`), added expand-only. One row exists per
measured request already; this adds one observation to it rather than a second
ledger. Existing rows stay NULL, there is no backfill, no row is rewritten, and
the 180-day retention is unchanged. The write path stores the observed label
after stripping whitespace and drops a non-string or an over-64-character value
to NULL rather than truncating it, so aggregation never groups on a mangled
name. Only dsh closeout supplies the value today; every other source records
NULL because it cannot see the upstream. The column is written by the existing
`build_row` / `record_steps` path (`step_providers` is positionally aligned
with `steps`, short lists leave later steps NULL, and a non-dict step cannot
shift positions).

### Read-time aggregation

`y usage provider` is the surface:

```bash
y usage provider                      # provider x local hour, last 1 day
y usage provider --days 7 --review    # counterfactual and recommendation
y usage provider --day 2026-12-13 --analytics
y usage provider --chat <chat_id>
y usage provider --json
```

The hourly view folds `(provider, local hour)` from the provider columns only,
and returns requests, input / cache-read / cache-write / prompt counters,
`cache_share` per bucket, an all-row `totals`, and a `coverage` block with
`requests`, `annotated_requests`, `unannotated_requests`, `dsh_requests`,
`dsh_annotated` and `dsh_coverage`. The share is
`cache_read / (input + cache_read + cache_write)`, matching cache-share-monitor.

Provider identity is `canonical_provider`: trim, take the first `/` segment,
case-fold. `morph/fp8` and `Morph` therefore land in one bucket. An empty or
non-string value is NULL and is counted in coverage, not in a provider bucket:
an unknown upstream is not one provider. Provider names differ only by case
folding and first-segment normalization across sources; a per-provider ledger
count of zero during reconciliation should first be checked for a spacing or
spelling variant, not assumed to be data loss.

`--review` reuses the same rows with one denominator: `overall` covers only
annotated rows, each provider gets `without_share` for a counterfactual that
removes exactly that provider's traffic, and `recommended` greedily removes the
worst-share provider while the aggregate gain is at least 0.5 percentage
points and more than three providers remain. A provider needs at least 50
requests in the window to be a candidate, the same floor cache-share-monitor
uses per model/hour. The floor counts every observed provider, and the
recommendation is bounded by the observed rows: it estimates the direction and
size of an exclusion, not the exact result after a real routing change.

`y usage provider --review --json` is the machine interface the bot module's
`exclude --recommended` consumes. `--analytics` requires `--day` and no
`--chat`; giving `--days` together with `--day` is a parameter conflict, never
a silent preference for one.

### Analytics reconciliation

`analytics_day(day)` pulls OpenRouter's provider dimension for one local day
through `model_usage_analytics.provider_dimension_totals(days=1, day=day)`:
hour grain, `dimensions=["provider"]`, re-bucketed into the local day, then
folded with the same canonical rule and share formula. It is a read-only
second reading used only for reconciliation; it writes no
`model_usage_window` row and the sync path never calls it, so the ledger stays
the only aggregation input.

### Exclusion list, floor, review deadline and audit

The bot module owns the read (`y bot provider status` and `GET /provider`) and
keeps the retired write routes mounted (`y bot provider exclude|clear`,
`POST /provider/exclude`, `POST /provider/clear`) so an older caller reaches a
refusal instead of a missing route. The write target, when it exists, is the
OpenRouter preset referenced by the bot's model string, never the bot row: the
`bot_config.openrouter_config` column is dropped (todo 4762). There is no write
path to the preset yet (S4 waits for the provider-attributed data), so both
write routes refuse with a 409 that names the preset and write nothing,
`--dry-run` included. A bot whose model string pins no `@preset/<slug>` is
refused with a message that asks for the pin first, because there is no routing
object to edit.

`status` reads the ignore list from the preset the model string pins
(`GET /api/v1/presets/{slug}`, the same management-key read as
`y bot preset check`): the preset's state, version, own `config.model` and
`provider.ignore`, plus the kept provider families from the catalog minus that
list. Failures fail closed as facts: a preset that could not be read
(`unchecked`, `missing`, `auth_error`, `unavailable`, ...) or a bad pointer
reports the ignore list and the kept count as unknown instead of empty, a model
string with no preset says explicitly that routing is not preset-managed, and a
catalog pull failure degrades to `catalog.status = unavailable` instead of
failing the status read. The `bot_provider_audit` rows and the 14-day review
deadline are shown as the history of the retired row writes that S4 reuses, not
as a list the module maintains.

The provider set comes from the public endpoints catalog
(`/api/v1/models/<model>/endpoints`, module-level 10-minute cache); endpoint
tags are folded to their first segment, and `@preset/` and `:nitro` prefixes
resolve to the base model id. An unknown slug is refused. At least three usable
provider families must remain after exclusion (`--keep`, floor 3); a
`--keep` below 3 or a non-integer is rejected in the planner. `exclude` fails
closed when the catalog is unavailable, because it will not write a guessed
provider set.

Once the S4 write path exists, `dry-run` will return the composed plan without
writing and every apply will record a `bot_provider_audit` row (append-only:
bot name, action, model, providers before/after, catalog size, kept count,
floor, `review_due_on` 14 days out, note); the migration
`bot/migration/001_bot_provider_audit.sql` creates that table additively.
`clear` will restore `providers_before` from the first exclude in the current
series (an earlier clear closes a series) and refuse with 409 if the bot's list
changed outside the module; it is the one-line rollback. No update or delete
exists on the audit table. `--recommended` shells out to
`y usage provider --review --json`; its candidates are proposals, it writes
nothing, and a named apply is still required.

Enabling an exclusion on a production bot is the owner's explicit action. The
module never applies one on its own, and no default routing changes: the preset
keeps every field the exclusion does not touch, including its `provider.sort`.

### What routing does not change this round

Observation adds one request header, not a route row, sort, service tier or
fallback policy, and no launch path reads or renders bot-table routing any more
(todo 4762): the patch and request bytes of every bot are the same with the
column set or empty. Session affinity and a single-upstream pin are not
implemented; both need the provider-attributed round-boundary data this feature
produces. A `service_tier` is preset data, so it is not a launch input. The only
production routing edit this feature enables is a confirmed provider exclusion
on the preset, and it is reversible with `clear`.

## Acceptance

The feature is accepted when all of the following hold. C1-C8 are the check
contract used by the implementation and review notes; the deployed-only items
are explicitly marked.

| ID | Check | Expected |
|---|---|---|
| C1 | `node --check` on the module plugin; `y agent overrides check --dir <module>/overrides` | exit 0; plugin valid |
| C2 | One real launch, then read the node's `/tmp/cc-<chat>-openrouter-cost.jsonl` | every request has a non-empty provider line; if metadata is absent, stop and report the observed shape |
| C3 | After deployment, `y usage provider --days 1 --json` and `y usage provider --chat <id>` | provider appears in the aggregation; the chat's dsh rows carry a provider at 95% or better |
| C4 | One completed day: `y usage provider --day <d>` against `--analytics` | total requests within 5%, each provider share within 3 percentage points, dsh coverage printed |
| C5 | Bot module, deferred to S4: `--dry-run` leaving one provider must exit non-zero; a four-provider apply writes an audit row; `clear` restores and appends a clear row | deferred until the preset write path exists; today `exclude`/`clear` refuse with a 409 and nothing is written |
| C6 | Diff a staged launch patch for a bot with no explicit config against the pre-change patch; write `openrouter_config` on a bot | route/config bytes unchanged; the write is refused with a 422 naming the preset; `y bot get deepseek` stays N/A |
| C7 | `GET /api/usage/daily` before and after deployment on the same day | tokens and requests agree within the sync jitter; no new provider dimension row |
| C8 | `information_schema.columns` for the new column; `uv run ruff check` on changed Python | column nullable, no default; ruff passes |

C1 and C8 are green in the implementation round. C5 is deferred to S4: the
preset write path does not exist yet, so every write route refuses with a 409
and there is nothing to apply, audit or clear; only the read (preset pointer,
preset `provider.ignore`, catalog health, review history) is testable now, plus
the planner's floor tests. C2, the second half of C3, the per-provider part of
C4, C6 and C7 are post-deployment checks: C2 needs the agent module published,
C3/C4 need one deployed day of traffic, and C6/C7 verify the no-change claims
against the deployed build. None of them is a substitute for the others; a green replayed
stream does not prove a green live launch.

## Out of Scope

- Request-level provider observation for the `claude_code` path; it has no
  plugin hook, so only the Analytics provider dimension can describe it.
- Implementing session affinity, a single-upstream pin, `service_tier` changes
  or a per-bot routing experiment beyond the confirmed exclusion list.
- Provider price or cache-cost trade-offs and upstream capacity selection.
- Cleaning up the `inline` `:nitro` and `deepseek-slow` throughput presets.
- A recurring provider watch (routine or skill); candidate monitoring stays
  a manual read of `y usage provider --review`.
- A web panel for providers or exclusions. The surfaces are the CLI and the
  existing bot module APIs; no UI change is part of this feature.
