---
title: Provider Cache Routing
type: prd
project: y-agent
feature: provider-cache-routing
status: active
---

# Provider Cache Routing: Observation, Aggregation, Routing and Exclusion

## Motivation

y-agent's dsh traffic is almost entirely repeated-prefix prompt tokens. The 8-day production baseline (2026-12-07..14, 53,435 requests) showed 94.82% cache share overall and 94.70% on dsh, but that hid a regression: steady state was 96.7-97.7% on 12-06..09, then fell to 85.99% and 86.03% on 12-13/14. The same baseline shows the shape an optimization must respect: a chat has a median of 46 requests over 1.4 rounds, in-flight concurrency averages 1.93 (peak 12), the prompt is p50 72k / p99 238k against a 1M window, and the median round gap is 15-60 minutes, roughly the lifetime of a cross-round prefix.

The share lost on a round's first request is 19.8% of all uncached input; within a round cache reuse is already 95-97%, so the recoverable loss is concentrated at the round boundary and at new chats. Two causes could not be separated without request-level data: prefix expiry (time) or landing on a different upstream (rotation). OpenRouter rotation is real: the Analytics provider dimension (todo 4751) attributed Morph at 67.6%, BaseTen at 68-71%, Together at 47-49% and Makora at 17.4%, against Nebius at 94.8-95.8% and Ionstream at 97-98.6%; dropping the three worst providers was estimated to return the aggregate to about 90-91%. The ledger could not say which upstream served a request, so any routing change would have been a guess. The requirement is to make cache reuse as high as it can be in the real usage shape, not merely to blacklist a bad provider.

## Decisions

- Three joined pieces, none changing a routing default: observe the upstream provider on each OpenRouter-routed dsh request; aggregate read-time over the ledger; exclude providers through a routing edit on the OpenRouter preset the bot's model string pins (`<vendor>/<model>@preset/<slug>`).
- Observation is the provider's own selection (selected endpoint tag when present, else provider name) recorded on the request's existing per-chat spool; a response with no metadata records no provider, never a guess, and a retried request records the upstream that finally served it. Non-OpenRouter launches and the official DeepSeek route stay byte-identical; `claude_code` has no plugin hook so only Analytics describes it. No new node file, route or dashboard write is introduced.
- Aggregation is provider × local hour over the ledger: requests and cache share `cache_read / (input + cache_read + cache_write)`, the same metric as cache-share-monitor. Provider identity is trimmed, folded to the first path segment and case-folded, so tag and name variants share one bucket; an empty value counts as unannotated coverage, never one provider. A coverage block states how many ledger and dsh rows carry a provider. `--review` adds a per-provider counterfactual and a bounded greedy recommendation: remove the worst-share provider while aggregate gain is at least 0.5 percentage points and more than three providers remain; a provider needs at least 50 requests in the window to be a candidate. A read-only reconciliation of one day against OpenRouter's provider dimension writes no usage window and must agree within 5% of total requests and 3 percentage points per provider share.
- Routing edits target the preset, not a bot row; the old bot routing-config column is dropped (todo 4762) and is never a write target. `exclude --dry-run` shows the resulting config and provider count. An unknown or non-serving slug is refused; at least three usable provider families must remain (`--keep` floor 3, smaller/non-integer rejected); a bot whose model string pins no preset is refused. Every apply records a 14-day review deadline and an append-only before/after audit row (append-only, no update or delete); `clear` restores the list from before the current exclude series and refuses with 409 when the list changed outside the module. `--recommended` only proposes candidates; only the owner's explicit command applies an exclusion.
- Until the preset write path lands (S4), `exclude`/`clear` refuse with 409 naming the preset and write nothing, including dry-run; `status` still reads the preset pointer, its ignore list, kept families and audit history and fails closed as facts (unknown, not empty) when a read fails.
- Session affinity, a single-upstream pin and `service_tier` changes are deliberately out of this round: the shape says per-chat affinity is affordable, but its gain cannot be separated from the provider effect until request-level provider data exists. `service_tier` is preset data and never chosen by this feature. Observation adds one request header, not a route row, sort, service tier or fallback policy. The only production routing edit this feature enables is a confirmed provider exclusion on the preset, reversible with `clear`.
- `y usage provider` is the read surface (hourly provider × hour, `--review`, `--day ... --analytics`, `--chat`, `--json`); the bot module owns the read and keeps retired write routes mounted so an older caller reaches a refusal rather than a missing route. The recommendation is a proposal the owner confirms; nothing enables an exclusion by itself.

## Out of Scope

- Request-level provider observation for `claude_code`; only the Analytics provider dimension describes it.
- Session affinity, a single-upstream pin, `service_tier` changes, or per-bot routing experiments beyond the confirmed exclusion list.
- Provider price or cache-cost trade-offs and upstream capacity selection.
- Cleaning up the `inline` `:nitro` and `deepseek-slow` throughput presets.
- A recurring provider watch (routine or skill); candidate monitoring stays a manual read of `y usage provider --review`.
- A web panel for providers or exclusions; the surfaces are the CLI and the existing bot module APIs.
