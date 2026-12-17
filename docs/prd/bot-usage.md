---
title: Bot Usage
type: prd
project: y-agent
feature: bot-usage
status: active
---

# Bot Usage: Spend Analytics and Subscription Limit Windows

## Problem Statement

y-agent is now the only durable record of the user's LLM spend. The relay that
used to meter this traffic (claude-relay-service, "CRS") kept usage counters
only in Redis with short retention (daily buckets expired after about 32 days),
and it is decommissioned: every bot talks to its provider directly. Nothing
outside y-agent can answer "how many tokens / dollars / requests did each
model consume, per day, over time", so y-agent must measure each request
itself: Claude Code transcripts, worker result turns, inline provider
responses, and OpenRouter's own account analytics. The user wants usage
queryable and chartable alongside the other y-agent subsystems: which models
dominate spend, how usage trends week over week, and whether a given day was
heavy or idle, without the numbers silently rolling off or depending on a
separate service staying deployed. Spend history also does not answer the
operational question that matters before starting another long agent turn: how
much of each retained paid subscription (GPT (Codex), Grok, and Gemini (agy))
is still available, and when it recovers. Claude subscription limits are not
part of that status. Those provider-native limits need a current status
surface of their own rather than being inferred from token or dollar totals,
and are read directly from each provider, so a provider the relay had no usage
concept for can still be shown.

Totals also do not explain *why* a session was expensive. A y-agent chat
re-sends its whole context on every request: the system prompt, AGENTS.md /
CLAUDE.md rules, the skill listing and any loaded skill or reference bodies,
tool and MCP schemas, every tool result (large file reads, chat transcript
dumps), and the growing conversation. The user can see that a trace burned many
input tokens but not which of those contributors filled the context, when it
grew, whether the same file was read three times, or how much of each request
was served from the prompt cache. Without that breakdown there is nothing
concrete to trim (todo 3844).

## Solution

y-agent persists a source-neutral request-detail ledger and a merged hour/day
usage window in its own database and renders them on the bot page. The ledger
records one row per measured request, write-through from the point that already
measures it: Claude Code transcript uploads, worker result turns (Codex and
agy), and inline local HTTP backends. The window is written by one adapter per
source: OpenRouter account analytics (management key) supplies the real
per-model cost and latency for OpenRouter-routed traffic, and the ledger
rollup covers every source without an analytics endpoint (`deepseek`, `agy`,
`inline`). The window replaces the old separate daily and hourly tables and
keeps the exact API payload keys the Bot Usage views already read. A one-shot
history import copies the relay's remaining dated window when the pipeline
starts. A thin usage API exposes the raw rows filtered by the same time grammar
the finance views use (specific dates, months, quarters, ranges, ytd/mtd/all),
plus a per-day totals endpoint for the contribution heatmap. The bot page gains
a Usage view with two modes: Live (a donut of model shares whose center hole
holds the active metric's total, a hairline strip beneath it with the other
range totals and an output-token-weighted Tok/s, a per-model table, Account
balances, subscription limits, and a GitHub-style daily contribution heatmap)
and Over-time (stacked per-period chart plus a per-model-by-period table with
daily / weekly / monthly granularity). The metric toggle is Tokens / Cost /
Requests for the additive surfaces; Over-time adds Speed, the former Tok/s
label over the same output-token-weighted mean, and Price, a blended
tokens-per-dollar weighted total charted as one single-series line (no legend),
with a non-persisted `@100` toggle that overlays a dashed @100 line on the
same population, and never summed.

The Live mode also presents a current subscription-limit status section for
GPT (Codex), Grok, and Gemini (agy), read **directly from each provider**
rather than through any relay. Claude subscription limits are not read or
shown. Codex still reports rolling windows, `five_hour` / `one_week`, in the
fetched payload; the Live limits row draws the weekly window. Grok reports its
current billing period, and Gemini (agy) reports weekly and 5-hour windows,
both of which the agy cell draws, the 5-hour window first. Each drawn window
shows percent used, percent remaining, and a relative remaining time until its
reset; freshness and explicit unavailable / stale / re-auth states stay at the
cell level, and the cell header carries `limit reached` or `reset due` only,
never a repeated percent. The three reads run in the `y` CLI **on the user's
VM** (stable source IP, already known to these vendors), behind one
`y usage limits --json` envelope. A 30-minute worker schedule SSH-execs that
command per user, normalizes the result, and records one attempt plus its
per-account observations in `subscription_limit_attempt` /
`subscription_limit_observation`; ordinary `GET /api/usage/limits` polls read
only the latest successful attempt and never touch VM, SSH, or CLI. No
Codex/Grok/agy subscription request originates from Lambda: those live reads
always run on the VM, and only the resulting envelope is persisted. A manual
`?refresh=true` still performs one bounded live read through the same refresh
function the schedule uses. Refresh is independent from spend sync because the
two datasets have different sources, cadence, and failure modes.

Live also shows **Account balances** immediately above Subscription limits:
one OpenRouter tile and one DeepSeek tile, with each reported currency kept
separate. These are account credits, not subscription limits, per-key allowances,
or inferred spend totals. Their official API-key-authenticated reads run
server-side in the API Lambda, independently of the VM-only subscription path.

Subscription credentials are not y-agent's to own. For OpenAI and xAI the **vendor CLI's own
credential file** (`~/.codex/auth.json`, `~/.grok/auth.json`) is the single
source of truth: y-agent reads it live and, when the access token has expired,
refreshes it at the provider's OAuth endpoint and writes the rotated grant back
into that same vendor file, in that file's exact original shape: precisely
what the vendor CLI would have done itself. Antigravity (agy) is read through
its own CLI instead: y-agent runs `agy -p "/usage" --output-format json` and
never reads, copies, or rotates the agy login, so only the agy CLI's own
credential handling is involved. There is no y-agent credential
store and no y-agent login command. Subscription-limit refresh handles no
Anthropic grant: it does not scrape `/usage` and it does not exchange an
Anthropic token. Claude API spend is measured from Claude Code transcripts.
Re-authentication for a
limits cell is a **vendor** action (`codex login` / `grok login`, or running
`agy` on the VM and signing in), which is
exactly what the expired-login cell tells the user to run.

Session context analysis (todo 3844) explains a single chat's context
request by request. After a run, the VM analyses that chat's attributed Claude
Code transcript locally and uploads only bounded derived metadata: per request,
the observed cache counters plus an approximate breakdown of what the context
contained by category (system prompt, rules / memory, skills and references,
tool / MCP schemas, tool results, conversation history), with sizes, owner-only
relative source labels and content hashes, never bodies. A Context view on the
chat detail and `y chat context <chat_id>` show per-request prompt size and
growth, cache reuse, the largest contributors, repeated reads and compaction
events, plus deterministic suggestions. Everything not provable from the
transcript is shown as unknown rather than filled in. Cost stays unavailable.
Trace views link into each chat's Context; a Bot Usage session ranking is a
later delivery.

## User Stories

### Sync and storage

1. As a user, I want each model's daily token counts (input, output, cache
   create, cache read, total), request count, and USD cost persisted in
   y-agent's database, so that usage is queryable forever and does not depend
   on any external service's retention.
2. As a user, I want the ledger to cover every measured request whichever
   backend produced it (Claude Code transcripts, Codex and agy turns, inline
   HTTP backends), so that no model's usage is missed because it took a
   different path.
3. As a user, I want a repeated ingest of the same `(source, request_id)` to be
   a no-op and never an overwrite, so that re-uploads and retries cannot double
   count a request.
4. As a user, I want re-running the window rollup to delete and rewrite its
   bounded window, so that repeated runs are idempotent and the in-progress day
   converges on the final total.
5. As a user, I want the sync to run automatically every five minutes, so that
   today's rows stay fresh without me remembering to trigger it.
6. As a user, I want a manual CLI command to trigger the same sync on demand,
   so that I can refresh the data immediately after heavy usage.
7. As a web user, I want the usage view to revalidate itself in the background
   through the same sync (the five-minute schedule, plus a non-blocking sync
   when Live opens or regains focus), so that the numbers stay current without
   a manual control on the page and the CLI sync command remains the only
   explicit on-demand trigger.
8. As a user, I want usage dates stamped in my configured local timezone, so
   that "today" in y-agent means my calendar day.
9. As a user, I want a source adapter failure to leave that source's previous
   rows untouched rather than write a partial sum, so that a previously
   correct window is never replaced by a silent undercount.
10. As a user, I want a new bot, backend or provider path to be picked up
    without touching the sync code, so that repointing bots never requires a
    code change.
11. As a user, I want OpenRouter-routed usage to carry OpenRouter's own real
    cost and latency, so that the dominant path reads a provider-measured
    figure instead of an estimate.

### Backfill

12. As a user starting the pipeline, I want a one-shot history import that
    copies the relay's remaining dated history, so that the views are not empty
    until history accrues naturally.
13. As a user, I want the history import to write only dates before today, so
    that the recurring sync keeps sole ownership of the in-progress day.
14. As a user, I want the history import to need no relay credentials, so that
    it runs as one maintainer SQL migration instead of a login flow.
15. As a user, I want re-running the history import to be a no-op-equivalent
    upsert, so that a flaky run can simply be retried.

### Subscription limit-window status

16. As a web user, I want the Live tab of the bot Usage view to show
    subscription-limit status for GPT (Codex), Grok, and Gemini (agy), and not
    a Claude subscription row, so that I can choose a retained backend with
    enough available capacity before starting work without adding operational
    status to the historical Over-time tab. Claude API spend, models, and
    stored limit history stay.
17. As a user, I want each provider's numbers read straight from that provider,
    so that limit status does not depend on a relay service staying deployed,
    configured, and in sync, and so that a provider the relay has no usage
    concept for can still be shown.
18. As a web user, I want the Live limits cell to show the weekly window for
    GPT (Codex), the current billing period for Grok, and both the 5-hour and
    weekly windows for Gemini (agy), the 5-hour one first, so that a near-term
    Gemini exhaustion is visible beside its weekly headroom. Codex's 5-hour
    window stays in the fetched payload and is not drawn. A provider is not
    given an empty row for a window it does not have.
19. As a web user, I want each window to show percent used, percent remaining,
    and the reset time, so that I can judge both current headroom and how long I
    need to wait for recovery.
20. As a web user, I want each window's reset shown as the remaining days and
    hours from now, so that I can judge the wait without converting timezones
    and without a ticking countdown that goes stale between polls.
21. As a web user, I want the status to show when it was observed and whether
    it is fresh or stale, so that an old successful probe is never mistaken for
    current capacity.
22. As a web user, I want a manual refresh control for limit-window status
    that is separate from the spend sync and that actually performs a
    fresh read rather than replaying a cached result, so that retrying after a
    failure is meaningful and checking headroom never triggers an unrelated
    spend sync.
23. As a web user, I want one provider's failure to leave the other providers
    visible, with a clear unavailable state and the last successful snapshot
    retained as stale when available, so that partial source failure does not
    blank the whole status section.
24. As a user with several accounts for the same backend, I want exactly one
    deterministically selected limit-status cell per backend, so that
    account-wide subscription limits are not presented as bot-specific quotas
    or duplicate backend cells.
25. As an API consumer, I want a provider-neutral latest-status response that
    identifies the backend, provider, account scope, the windows that provider
    reports, observation time, and availability state, so that future surfaces
    do not need to parse provider-native output.
26. As a user, I want subscription status limited to each retained provider's
    primary windows, with no model-specific extra window collected or shown.
27. As a user, I want a status read to never spend model tokens, so that
    looking at my remaining allowance never consumes it.
27a. As a user, I want a usage refresh to leave the named `fable` bot's
    enabled bit unchanged. Removing the old quota gate does not enable or
    disable it, does not create a config, and does not change routing. I still
    enable or disable that bot by hand.
28. As a user, I want every limit refresh, including the ones that fail or
    find a provider missing, kept as history I can read back by hour next to
    that hour's token and cost totals, so that a window resetting inside the
    hour does not erase the peak and a failed probe is not mistaken for "no
    usage".

### Provider credentials

28. As a user, I want y-agent to read each vendor CLI's own credential file
    instead of keeping its own copy of my logins, so that there is exactly one
    grant per provider and nothing for me to keep in sync.
29. As a user, I want an expired access token refreshed automatically and the
    rotated grant written back into that same vendor file, so that the panel
    keeps working between my own uses of the vendor CLI and the vendor CLI
    picks up the refresh on its next run.
30. As a user, I want my vendor credential file left byte-identical whenever a
    refresh fails, and never observed half-written by a vendor CLI running at
    the same moment, so that reading a status number can never cost me a login.
31. As a user, I want an expired or absent login surfaced as an actionable
    state naming the **vendor** action to take (`codex login`, `grok login`, or
    running `agy` and signing in), so that I can fix it without knowing
    y-agent's internals.
32. As a user, I want a CLI command that reports each provider's credential
    state without ever printing token material, so that I can diagnose a dark
    status from a terminal safely.
33. As a user, I want subscription-limit refresh to perform no Anthropic token
    handling, so that Claude API spend stays measured from transcripts without
    a subscription login path in this feature.

### Read cost and availability

34. As a user, I want the Codex/Grok/agy subscription calls made from my own VM rather than from
    Lambda, so that requests come from a stable source IP these vendors already
    know instead of shared cloud egress.
35. As a user, I want a stopped VM to answer the status poll immediately with
    an explicit unreachable state instead of being started, so that opening a
    panel never boots an instance.
36. As a user, I want all three subscription reads (Codex, Grok, and Gemini
    via agy) to run fresh on each limits command, so that a poll does not
    replay a cached scrape and freshness never lies about a stale observation.

### Hourly grain

37a. As a user, I want each model's hourly token counts, request count, and
    USD cost persisted in the merged window table for the sources that provide
    an hour grain (OpenRouter analytics) or can be rolled up from the ledger
    (`deepseek`, `agy`, `inline`), so that today's activity can be charted by
    hour and, for every complete local day, hourly totals reconcile with that
    date's window rows.
37b. As a user, I want the same sync that refreshes today's daily rows to also
    refresh hourly rows for yesterday and today, so that the previous day's
    final hour is repaired after midnight and the in-progress hour converges
    without a separate job.
37c. As a user, I want the scheduled sync to run every five minutes, so that
    both grains stay fresh without me remembering to trigger them.
37d. As a user, I want a one-shot hourly history import limited to at most 7
    local days, so that only the window the provider still retains is seeded
    without pretending older hours exist.
37e. As an API consumer, I want per-model hourly rows filtered by source and
    date range, defaulting to today, with a server-computed `partial` flag on
    the row whose (date, hour) equals the server's current configured-timezone
    hour, so that the Live "today by hour" strip can mark the in-progress bar
    without trusting the browser clock.
37f. As a web user, I want Live's run rate in the header metadata, with a wide
    panel's left column showing Account balances above Subscription limits
    (GPT weekly and Grok billing-period rows) above Today by hour, and Model
    share (donut with the shared metric toggle) in the right column. Below the
    720px container width, I want Model share → Account balances → Subscription
    limits → Today by hour → Models, with the per-model table full width below
    both columns on wide panels, and Over-time to
    offer an `H` granularity capped at seven days, so that short-horizon
    activity stays visible and daily / weekly / monthly views stay unchanged.
37g. As a web user, I want the Over-time `H` granularity to replace the daily
    contribution card with an hourly grid of the selected range's local
    calendar dates (oldest at top), capped at seven dates ending at the range
    end or today, whichever is earlier, by 24 hour columns, driven by the
    same selected metric, summed across every model when the Filter models
    query is empty and across the matching models when it is not (story 66e),
    so that the short hourly window is readable hour by hour instead of as a
    year of day cells.
37h. As a web user, I want each hourly cell to distinguish a recorded zero from
    an hour with no stored row and from an hour that has not happened yet, and
    to mark the in-progress hour from the server's `partial` flag, so that a
    gap in ingestion is never displayed as a quiet hour.
37i. As a web user, I want the hourly grid readable without relying on color:
    every hour label, an unambiguous date label per row, a state legend, and a
    hover/focus readout carrying the full date, hour range, timezone, value or
    state, and any partial marker, so that keyboard and assistive-technology
    use reads the same facts as hovering.
37j. As a web user, I want an empty but successful hourly response to still
    render the charted window as no-data / future cells rather than hiding
    the view, and loading and error states to stay visibly distinct from it,
    so that "nothing recorded" is never confused with "nothing fetched".
37k. As a web user in Hangzhou or anywhere else, I want the hourly grid's
    dates, hour columns, and zone label to follow my browser timezone exactly
    like the rest of Over-time, so that one panel never mixes two calendars.

### Usage API

37. As an API consumer, I want per-model daily rows filtered by source and date
    range, so that any client (web, future CLI) can build its own views from
    the raw grain.
38. As an API consumer, I want to pass a single free-text time expression using
    the same grammar as the finance views (day, week, month, year, 2024-05,
    2024-q2, a specific date, "day-7 to day", ytd/mtd/all), so that one
    authoritative parser serves both subsystems and the usage view is not stuck
    with a weaker dialect.
39. As an API consumer, I want the default query (no range given) to return
    today's snapshot, so that the common "what is happening now" case needs no
    parameters.
40. As an API consumer, I want a per-day totals endpoint (tokens, cost,
    requests summed across models) over a rolling 12-month or single-calendar-
    year window, so that the contribution heatmap renders its full window
    independently of the Live time filter.
41. As an API consumer, I want responses to carry only public fields (no
    internal integer ids), so that the ID convention holds on this surface like
    every other.

### Live view

41a. As a web user, I want each model row to show distinct y-agent chat sessions
    with attributed assistant output in the selected period, so that route
    allocation is visible separately from backend workload.
41b. As a web user, I want each model row to show answered prompt groups (turns),
    so that a long agent loop is not mistaken for many user turns.
41c. As a web user, I want each model row to show average requests per
    attributed answered turn (`Requests / Turns`) for the same period, with
    unavailable shown when Turns is zero or activity is unavailable, so that
    agent-loop depth is visible without dividing by zero or implying matched
    per-prompt request telemetry.

42. As a web user, I want a donut chart of each model's share of the selected
    metric over the selected time range, top seven models plus an "Other"
    slice, sorted by share descending, so that I can see at a glance which
    models dominate.
43. As a web user, I want the donut's center hole to show one hero number, the
    active metric's range total, with the two other additive totals and the
    output-token-weighted Tok/s in a hairline strip directly beneath the ring,
    so that the hole encodes the slice fraction while every range headline
    stays in one compact card.
44. As a web user, I want a clean donut with a bottom dot-legend (no on-slice
    labels) and hover tooltips showing model, value, and percent share, with
    the tooltip rendering above the center overlay, so that the chart reads
    like the dashboard distribution chart the user prefers.
45. As a web user, I want a per-model table with a percent column computed
    against whichever numeric column is the active sort column, so that
    "share of tokens" and "share of cost" are one click apart.
46. As a web user, I want the table columns ordered metric-first (Tokens, Cost,
    Requests, then Input, Output, Cache), clickable-sortable, with a sticky
    header and a sticky bottom Total row, and about five rows visible before
    internal scrolling, so that the table stays compact inside the panel.
47. As a web user on a narrow panel, I want less-important table columns
    (input/output, then cache) to hide progressively based on the panel's own
    width, so that the layout adapts to the resizable panel rather than the
    viewport.
48. As a web user, I want a GitHub-style daily contribution heatmap (one cell
    per day, weeks as columns left to right, Monday at top, a sequential color
    scale whose occupied bins are nice-rounded quintiles of the non-empty cells
    in the currently rendered window, month labels, weekday gutter, hover
    tooltip with date and exact value, and a legend of numeric boundary swatches
    that states the scale is relative to this window), so that heavy and idle
    days stay distinguishable as usage grows and as the hourly grid uses a
    different magnitude.
49. As a web user, I want the heatmap driven by the same selected metric as the
    donut and table, so that switching Tokens / Cost / Requests re-colors
    everything consistently.
50. As a web user, I want the heatmap window decoupled from the Live time
    filter: a rolling month-aligned past 12 months by default, or a whole
    calendar year when the time input is a bare four-digit year, so that
    narrowing the donut to "today" never blanks the heatmap.
51. As a web user, I want the heatmap to scale to the panel width (down to fit,
    up to a cap on wide panels) without horizontal scrolling, so that the full
    12-month grid is always visible.

### Over-time view

52. As a web user, I want a Live | Over-time mode toggle on the usage view
    styled after the finance viewer's mode toggle, so that the two analytics
    panels feel like one system.
53. As a web user, I want an over-time stacked chart of the selected additive
    metric (Tokens, Cost or Requests) per period, top seven models plus
    "Other", with daily / weekly / monthly granularity bucketed client-side, so
    that trends are visible at the grain I choose (the finance views stop at
    weekly; usage goes down to daily). Speed charts one weighted-mean series
    instead (58f), and Price one non-additive ratio chart (58g).
54. As a web user, I want one metric charted at a time via a Tokens | Cost |
    Requests | Speed | Price toggle, so that the axis and stacking stay
    meaningful. Over-time also offers Speed, whose single-series chart and
    weighted-mean totals are defined by 58f, and Price, whose ratio chart and
    blended totals are defined by 58g-58l.
55. As a web user, I want a per-model-by-period table under the chart with a
    range-sum column and a per-column totals row consistent with the chart's
    per-period totals for the same model set, so that chart and table never
    disagree. An empty model query uses the unfiltered top-seven-plus-Other
    fold (see story 61 for the legend "Other" exception, and story 66: any
    legend click changes only the chart). A non-empty query lists every match
    in global rank order, with no Other row and no cap, and each column total
    equals that period's matched
    chart total (story 66e). For Speed and Price the same table shape carries
    weighted means and a `Range mean` final column (58f, 58k).
56. As a web user, I want the over-time table to open scrolled to the most
    recent periods (and re-apply that on metric switch), with monthly headers
    rendered as month-plus-full-year, so that current data is what I see first.
57. As a web user, I want the Daily tokens contribution widget to appear in
    the Over-time tab rather than the Live tab at daily / weekly / monthly
    granularity (story 37g replaces it with the hourly grid at `H`), so that
    all day-by-day trend analysis is grouped with the other historical
    analytics.
58. As a web user, I want the Over-time tab to omit Subscription limits
    entirely, so that it remains focused on spend history instead of current
    provider capacity.

### Throughput (todo 4614)

58a. As a web user, I want Live's model rows, the Model share strip under the
    ring, and the Over-time view to show an output tok/s figure, so that
    generation speed is visible next to tokens, cost and requests.
58b. As a web user, I want each tok/s figure labelled by its measurement basis:
    for `source=openrouter` the provider's p50 throughput (a generation-only
    rate), and for ledger sources the timed output tokens divided by the summed
    request wall time (a whole-request average that includes queue, prefill and
    tool wait), so that two different quantities are never compared under one
    name.
58c. As a web user, I want a period total or any other multi-row tok/s number
    to be the output-token-weighted mean of the rows that carry a value, never a
    sum, and unavailable when nothing is timed, so that tok/s is not added up
    like tokens.
58d. As a web user, I want a day-grain figure to be the output-token-weighted
    mean of that day's hour rows, so that it is never one arbitrary hour
    presented as a daily rate.
58e. As a web user, I want sources that record no duration (Codex and agy
    result turns, legacy `relay` rows) to show unavailable rather than zero or
    a guessed rate, so that a coverage hole stays visible.
58f. As a web user, I want the Speed option (the former Tok/s metric, same
    values and measurement basis; 58a-58e) to supersede the additive over-time
    contract of stories 53, 54, 55, 59 and 66e rather than be reinterpreted
    through it: the toggle becomes Tokens | Cost | Requests | Speed | Price, the
    chart is one output-token-weighted mean series per period (not stacked, no
    top-seven / "Other" fold, no legend), every model that reports a rate is
    listed in range-mean order, the table's per-period cells and its last
    column are weighted means with `Range mean` instead of `Range Σ`, untimed
    cells read `-`, and the contribution card and averages strip are hidden, so
    that a rate is never summed, stacked or ranked like an additive metric.

### Price (todos 4759, 4846)

58g. As a web user, I want a Price option after Speed in the Over-time metric
    toggle, so that unit economics sit beside volume, spend, request count and
    generation speed instead of in a separate view.
58h. As a web user, I want Price to be tokens per dollar over the selected
    window (`Σ all_tokens / Σ cost`) for a model, a period or the whole range,
    so that it answers how many tokens one dollar buys for my mixed traffic
    rather than quoting a catalog price. I want that figure to be a blended
    ratio, never a sum and never a mean of per-period ratios, so that cheap
    low-volume periods cannot be averaged into expensive high-volume ones.
58i. As a web user, I want a non-persisted `@100` toggle on the Price chart,
    default off, that overlays a dashed @100 line beside the solid weighted
    total line, computed as the same blended tokens-per-dollar value times the
    same selection's blended tok/s divided by 100, so that a slow and a fast
    offer are compared at one common speed: 100 tok/s reproduces the raw Price
    value and a faster model scales up linearly. The solid line stays on the raw
    `tok/$1` basis and the dashed line is the `tok@100/$1` form; the card's
    short unit label reads `tok/$1` when off and `tok/$1 + tok@100/$1` when on.
    There is no separate Price @100 metric option.
58j. As a web user, I want a missing input to leave a gap rather than plot
    zero: no known cost (an unknown cost basis, no stored cost, or a free
    known-cost row with no finite ratio) means no Price point, and no timed
    throughput means no @100 point. Such a cell reads `-` and its line breaks,
    so a coverage hole never reads as a free or infinitely fast model.
58k. As a web user, I want the Price chart to follow Speed's single-series
    form for its main line: one weighted total line per period over all priced
    rows (or the matching rows when the model query is non-empty), with the
    `@100` toggle adding a dashed @100 line for the same population, no model
    legend, no model isolation and no `Other` fold, and I want the history
    table to keep every priced model in ratio order with blended per-period
    values and a `Range mean` column, always on the raw Price basis, so that
    the weighted total is easy to scan while the per-model detail remains
    inspectable.
58l. As a web user, I want Price to hide the same additive surfaces Speed hides
    (contribution card, hourly grid at `H`, daily-averages strip) and to have
    no top-seven / "Other" stack, because a ratio has no per-day contribution
    to chart and an "Other" fold has no single model to attribute a ratio to.

### Over-time legend and chart filter

59. As a web user, I want a legend row under the over-time stacked chart (the
    additive metrics) listing the top five models by the selected metric plus
    an "Other" bucket, each with the
    color swatch used for its stack segments, so that I can tell which color is
    which model without hovering every bar. The Speed single-series chart and
    the Price chart have no legend (58f, 58k).
60. As a web user, I want clicking a legend entry to filter the chart down to
    just that model's per-period values, and clicking the same entry again to
    clear the filter, so that I can read one model's trend without the other
    models stacked on top of it.
61. As a web user, I want the legend's "Other" entry to cover every model
    outside its own top five rather than mirroring the chart's "Other" stack
    segment, so that the six legend entries together account for 100% of every
    period and no model is missing from the legend; I accept that a filtered
    "Other" bar therefore reconciles with no single row of the table.
62. As a web user, I want an active filter to be obvious on screen (the other
    legend entries dimmed, and the caption under the chart naming the filtered
    model and how to clear it), so that a filtered chart is never mistaken for
    the full picture.
63. As a web user, I want the caption to disclose the "Other" filter's scope
    ("Filtered to Other (all models outside the top 5)") rather than just naming
    it, so that I understand why an Other bar reconciles with no row of the
    table below instead of reading the mismatch as a bug.
64. As a web user relying on assistive technology, I want each legend entry to
    expose its toggle state programmatically rather than through dimming alone,
    so that which model the chart is filtered to is announced, not just seen.
65. As a web user, I want the legend filter to survive a granularity change
    and to clear itself automatically when the filtered model is no longer in
    the top five (for example after switching metric), so that the chart never
    renders a stale or empty filter. This applies to the default chart (empty
    model query). A non-empty model query replaces that legend, and story 66b
    governs it instead.
66. As a web user, I want a legend click (stories 60-65) to change only the
    chart, so that the table, the heatmap or hourly grid, and the averages row
    stay on the model set the query already selected. That click is a transient
    chart-reading aid. It is not the section-wide model query: a non-empty
    Filter models query narrows every one of those surfaces together (story
    66e). An empty query still leaves them as the complete record of the range.
66a. As a web user, I want a search beside the Tokens / Cost / Requests /
    Speed / Price metric tabs (one centered controls row above the Over-time
    surfaces, labelled Filter models, placeholder Search models, not on the
    chart card and not in the global filter row) whose text defines one model
    set for the whole Over-time section, so that typing a substring such as
    claude charts every matching model as its own series and the same set
    drives the averages, the heatmap or hourly grid, and the history table
    (story 66e).
    Matching is a case-insensitive substring on the model name, over models
    with non-zero usage for the selected metric in the current range, kept in
    global rank order. An empty query leaves the default chart (the
    top-seven-plus-Other stack and the top-five-plus-Other legend) and leaves
    every other Over-time surface unfiltered. A non-empty query with matches
    stacks every match, with no Other slice and no cap, and the legend lists
    every match. Suggestions in the dropdown are those ranked model names
    only, so the open list previews the charted set. Rank, color, and
    suggestions stay on the unfiltered rows (story 66d).
66b. As a web user, I want a non-empty query that matches nothing, once data
    has loaded, to show an empty chart that says no models match that query in
    this range, so that a miss is never mistaken for all models. The chart
    frame stays, the legend hides, and the query stays as typed. The history
    table body is replaced by the same no-match line and has no Total row. The
    averages strip shows 0 for the selected metric over the same recorded days
    the unfiltered range would have used. The heatmap or hourly grid renders
    all-zero cells for slots that still have coverage, and captions that no
    models match. Nothing clears the query except emptying the field. Clicking
    a legend entry only isolates that one series on the chart until I click it
    again or edit the query, and that isolation is not saved and does not
    change the other surfaces. The legend's Other isolation exists only when
    the query is empty.
66c. As a web user, I want the raw model-query text persisted in local storage
    under botUsageOverTimeModelQuery, one value across metric, granularity,
    and time, so that Over-time reopens on the same set. An empty query
    removes the key. Loading, a metric or range change, and a query that
    currently matches nothing never rewrite or clear the stored text.
66d. As a web user, I want each model's color to depend only on its global
    rank for the current range and metric, so that editing the query never
    repaints a model. Ranks 1 through 7 keep the default stack colors, rank 8
    uses the default Other color, and rank 9 and beyond are neutral base0 with
    a base03 segment stroke. No new hue is invented, and the legend Other
    swatch stays base01. More than eight matches stay separate segments. None
    are folded into Other.
66e. As a web user, I want a non-empty Filter models query to narrow every
    Over-time surface to the same model set, and an empty query to leave them
    unchanged, so that the chart, the averages strip, the Daily heatmap or
    Hourly grid, and the Tokens history table (rows and Total) cannot disagree.
    Matching stays the case-insensitive substring in story 66a. One query
    string drives every surface. Non-matching models are masked, not dropped:
    their tokens, cost, and requests count as zero, while their dates, hours,
    and partial flags stay, so recorded-day counts, unknown dates, today and
    partial exclusions, and hourly missing-versus-zero stay based on coverage
    rather than on which models matched. The history table then lists each
    match as its own row in global rank order, with no Other row and no cap,
    and each column Total is the sum of those rows for the additive metrics
    (with Speed or Price selected the table shows weighted means and a
    `Range mean` instead; 58f, 58k). The heatmap applies that
    same substring to its own window, including models absent from the current
    Over-time range. An empty query still paints from daily totals. An active
    query reads model-daily for the heatmap window once; editing the query
    does not refetch. Until that read arrives the card shows a loading line and
    no cell values, never the unfiltered daily totals. While a query is active,
    the heatmap or hourly header, the history header, and the averages title
    each say Filtered to models matching "<q>", in plain text and without a new
    color. Rank, color, and suggestions stay on the unfiltered rows. A miss is
    story 66b. A legend click still changes only the chart (story 66). Usage
    Live is outside this filter.

### Controls and state

67. As a web user, I want a free-text time input accepting the shared grammar,
    with independent per-mode values (Live defaults to today, Over-time
    defaults to the current month) persisted across sessions, so that each mode
    remembers its own natural window.
68. As a web user, I want the usage view's mode, view toggle, granularity,
    time inputs, and the Over-time model query (story 66c) persisted in local
    storage, so that the panel reopens the way I left it.
69. As a web user, I want wide ranges ("all", a full year) to return complete
    data rather than silently truncating at a small row limit, so that
    long-window charts are trustworthy.
70. As a web user, I want tokens formatted compactly (K / M / B), costs as
    dollars with cents, and requests as plain numbers, consistently across
    cards, charts, tooltips, and tables, so that numbers are readable at every
    scale.

### Over-time averages (todo 3571)

71. As a web user, I want Avg daily, Avg weekly (x7) and Avg monthly (x30.44)
    summaries of the selected metric on the Over-time chart card, so that I can
    read a typical day's usage without averaging the heatmap by eye.
72. As a web user, I want those figures to be a mean per recorded day (distinct
    dates present in the already-clipped rows after excluding browser-today and
    any date with a server `partial` hour), so that unknown missing dates and
    an in-progress day are never treated as observed zeros.
73. As a web user, I want weekly and monthly values disclosed as the daily rate
    times 7 and 30.4375 for every window, with a `~` when the unit is longer
    than the recorded span, so that I do not read them as calendar-week or
    calendar-month means.
74. As a web user, I want the caption to name the recorded-day count, date
    span, any dates in that span without rows, that recorded days may be
    partial, that ingestion coverage is unknown, and which models the strip
    covers, without hovering, so that I can judge how far the figure may sit
    from a calendar-day mean. An empty query says the strip is all models. A
    non-empty query says it is the models matching that query, using the same
    Filtered to models matching "<q>" line the other filtered surfaces use
    (story 66e). Today-excluded and partial-dates-excluded copy appear only
    when those exclusions actually happened.

### Per-trace usage (todo 3729)

75. As a user, I want `y todo usage <todo_id>` to show every chat that ran on
    that todo's trace, with its skill, bot and tier, so that I can see which
    sessions a piece of work actually took.
76. As a user, I want each chat and the trace as a whole to show turns, inbound
    messages, observed requests and the four token counters, so that I can tell
    a long conversation apart from one that spent heavily.
77. As a user, I want a counter that the transcript did not record to be shown
    as missing rather than as zero, so that an absent number is never mistaken
    for no usage.
78. As a user, I want the report to say when usage was last scanned and what
    that scan could not attribute, so that I can judge how current the numbers
    are.
79. As a user, I want the trace usage report to show OpenRouter's
    provider-measured USD cost and its request coverage for the chats it saw,
    so that I get a real dollar figure without mistaking partial coverage for
    the whole trace; chats it did not see keep cost unavailable rather than a
    guessed number.
80. As a user, I want historical completeness reported as unknown, so that a
    scan of the transcripts present at one moment is not read as a complete
    history.

### Session context analysis (todo 3844)

81. As a user, I want to open a Context view from a chat's detail and see that
    chat's requests in order, so that I can follow how its context grew.
82. As a user, I want `y chat context <chat_id>` (with `--json`) to return the
    same analysis the web view shows, so that I can inspect or script it from a
    terminal.
83. As a user, I want each participant row in a trace view to link to that
    chat's Context, so that I can go from an expensive trace to the session
    that made it expensive.
84. As a user, I want each request to show its observed prompt size (uncached
    input + cache creation + cache read) and its growth versus the previous
    request, so that I can spot the turn where the context jumped.
85. As a user, I want each request's context broken down into system prompt,
    rules / memory, skills and references, tool / MCP schemas, tool results
    and conversation history, so that I can see what actually fills it.
86. As a user, I want everything the transcript cannot attribute shown as an
    explicit unknown share, so that the breakdown never pretends to cover 100%
    when it does not.
87. As a user, I want every figure labelled as observed (provider counters),
    estimated (derived sizes or token estimates) or unavailable, so that I
    never read an approximation as a measurement.
88. As a user, I want the session summary to show startup, peak and latest
    prompt size separately from the cumulative input across all requests, so
    that context occupancy and billed volume are not confused.
89. As a user, I want the largest contributors ranked both by size when first
    introduced and by estimated repeated exposure across later requests, so
    that I can tell a big one-off read from a medium item that rode along for
    fifty turns.
90. As a user, I want contributors named by owner-only relative labels (a rules
    file, a skill, a tool, a relative file path), so that I can recognise what
    to trim.
91. As a user, I want repeated identical reads of the same content flagged,
    while genuinely separate reads stay separate occurrences, so that real
    duplication is visible and nothing is double counted.
92. As a user, I want compaction shown as an event that starts a new context
    epoch, so that I do not see pre-compaction history summed into later
    requests.
93. As a user, I want a per-request and per-session input-only cache reuse
    ratio (cache read over prompt size) labelled distinctly from the existing
    Bot Usage cache-hit percentage, so that the two metrics are not mixed up.
94. As a user, I want the ratio disabled when any counter on a request is
    missing, and coverage disclosed on the session aggregate, so that a missing
    counter never skews it.
95. As a user, I want a short list of deterministic suggestions (repeated
    identical read, very large tool result, heavy startup rules or schemas,
    frequent prefix change), worded as correlations rather than guaranteed
    savings, so that I get actionable hints without false promises.
96. As a user, I want cost shown as unavailable in the Context view, so that I
    am not given a price the analysis cannot back.
97. As a user, I want the analysis to appear after a run without waking the VM
    when I open it, so that looking at a chat never costs a VM boot.
98. As a user, I want a chat with no analysis yet, an analysis in progress and
    an analysis that failed or was unsupported to read differently, so that
    "nothing uploaded" is not mistaken for "empty context".
99. As a user, I want to trigger an explicit, bounded backfill over transcripts
    still retained on the VM, so that recent past sessions can be analysed,
    with historical completeness still reported as unknown.
100. As a user, I want the analysis version shown and re-analysis to replace an
     older version's rows for the same request, so that a parser improvement
     never mixes two methods in one view.
101. As a user, I want context detail visible only to me and never on public
     trace or chat shares, so that labels and hashes do not leak.
102. As a user, I want detailed per-request analysis kept for 30 days while
     session totals live longer, so that storage stays bounded without losing
     the session-level picture.

### Account balances

103. As a web user, I want Account balances above Subscription limits in Live,
     with OpenRouter and DeepSeek shown separately, so I can see remaining
     account credit without confusing it with subscription or per-key limits.
104. As a user, I want each balance in its provider-reported currency, with no
     conversion or combined total, so CNY and USD never become one number.
105. As a user, I want a compact amounts-only balance display with provider
     names, separate currency amounts and a placeholder when no amount is
     available, so a missing value never becomes a fabricated zero. Detailed
     freshness, errors and observation times remain API state, not extra UI
     rows or balance retry controls.
106. As a user, I want a provider failure to leave the other provider usable,
     and API keys to remain server-side, so opening Live neither leaks a key
     nor depends on both providers succeeding.

## Implementation Decisions

### Codex turn usage

- The worker records one `chat_request_usage` row per successful Codex launch
  (`codex exec --json`, or the `app-server` harness whose folded
  `turn.completed.usage` comes from `thread/tokenUsage/updated.tokenUsage.total`).
  `turn.completed.usage` is the thread total, not the turn.
  Stored counters are the delta from the previous row of the same
  `(user_id, chat_id, session_id)`: that row's `cumulative_*` when present,
  otherwise its counters (a legacy snapshot). The first turn stores the total
  as-is. A regression (the anchor is greater than the new total) stores the new
  total as-is and logs. Nullable
  `cumulative_{input,output,cache_creation,cache_read}_tokens` keep this turn's
  thread total so the next delta has an exact anchor. Replayed closeouts use
  the same launch identity and exclude that row from the anchor. Interrupted
  and failed turns are not collected. A separate maintainer SQL converts
  existing all-legacy Codex sessions the same way and is safe to run twice.
- Shared input is provider `input_tokens` minus `cached_input_tokens`; cache read
  is `cached_input_tokens`, cache creation is `cache_write_input_tokens`, and
  output is `output_tokens`. Reasoning is already included in output. Missing
  or malformed counters remain NULL, never fabricated zeros.
- These are turn deltas, not individual model requests. Trace responses label
  their `usage_granularity` as `turn`. The Context API exposes `usage_only` with
  `provider_turn_usage_v1`, provider counters, and no composition estimates or
  contributors. P totals describe turn volume, not context occupancy. Cost and
  historical completeness remain unavailable and unknown respectively.
- The authenticated transcript-upload attribution applies only to Claude Code.
  The resume gate covers every agentic backend and measures each one's own
  final request (below for Codex; `pi_request` for Pi).
- The Codex event stream has no context window. Closeout reads the node rollout
  for that thread (`model_context_window` and final-request `last_token_usage`).
  The chat badge numerator is that final-request occupancy when the rollout
  read succeeds, otherwise the turn delta. `chat.cumulative_*` is the thread
  total, not the badge. The badge denominator is the rollout window. A miss or
  SSH error falls back to the `model_context_window` row for the resolved model
  id (exact match after quote and space stripping). An unresolved model keeps
  the stored window. `init_db` creates the table and does not seed
  it. The initial data was fifteen maintainer-written rows from OpenRouter
  `context_length` on 2026-11-16, keyed by `bot_config.model`. `gpt-6.1-sol`
  is 1,050,000 (`openai/gpt-6.1-sol`), replacing the earlier configured
  1,000,000 default. Alias rows, whose lookup key is still `bot_config.model`,
  are `opus[1m]` 1,000,000 (`anthropic/claude-opus-5.5`), `sonnet[1m]`
  1,000,000 (`anthropic/claude-sonnet-5.5`), `fable` 1,000,000
  (`anthropic/claude-fable-5.1`), and `deepseek-flash` 1,048,576
  (`~deepseek/deepseek-flash-latest`). The other applied rows are
  `deepseek/deepseek-v4.1-flash-1017` 1,048,576, `google/gemini-3.5-flash-lite`
  1,048,576, `google/gemini-3.8-flash` 1,048,576, `gpt-5.6-terra` 1,050,000,
  `gpt-6-astra` 1,050,000, `grok-4.7` 500,000, `moonshotai/kimi-k3.1-pro`
  1,048,576, `qwen/qwen3.7-max` 1,000,000, `sonar` 127,072, and `z-ai/glm-5.3`
  1,048,576. `grok-4-1-fast` has no row: it is the native xAI model on
  grok-web / grok-x, not an OpenRouter id. A resolved model with no row sets
  `chat.context_window` to NULL. An unresolvable bot config or a failed table
  read leaves the stored window. A successful turn whose rollout
  final-request occupancy is observed (`request_usage.usage_state ==
  "observed"`) sets `context_usage_source` to `codex_request`. That source is
  prompt occupancy (input + cache read + cache creation) and participates in
  the handoff reminder the same way `main_request` does. The same turn stores
  that winning rollout line's top-level `timestamp` as
  `context_usage_requested_at`, so the resume gate and the reuse check can age
  it; a winning line without one leaves the age unknown. Any other successful
  turn, including one whose badge is the turn delta, sets `codex_turn`, not
  `main_request` and not NULL. NULL is the legacy fallback that would treat
  the counters as Claude context and prepend the handoff reminder;
  `codex_turn` stays silent. Existing rows are not rewritten; the next
  completed turn reclassifies the chat.
- Daily at 02:20 Asia/Shanghai, `sync_model_context_window` checks every enabled bot backend across owners. For missing rows it uses the OpenRouter catalog's positive `context_length` (falling back to `top_provider.context_length`), matching the exact ID first, then a unique namespace suffix excluding `:` variants and `~` aliases. It records `openrouter:<catalog_id>` as provenance, never changes existing rows, and reports unmatched or ambiguous IDs without guessing.
- Codex launches with a resolved model window now feed the CLI a per-launch
  model catalog, so the reported window and the auto-compaction threshold are
  the table's value instead of the bundled 272,000 fallback (258,400 usable).
  `codex debug models --bundled` is read over the launch's SSH client. The
  model's bundled entry is cloned (exact slug, longest prefix, then one
  namespaced suffix) and stamped with the `model_context_window` value as both
  `context_window` and `max_context_window`, 100% effective, and no
  `auto_compact_token_limit`. A CLI-unknown slug clones the first bundled
  generic template that exists (`gpt-5.2`, then `gpt-5.5`, otherwise the first
  bundled entry other than `codex-auto-review`), neutralizes its first-line
  identity to `You are a coding agent running in the Codex CLI` (the historical
  CLI prefix, or a `You are Codex, ... based on GPT-N.` sentence, keeping the
  rest of that line) in both `base_instructions` and `instructions_template`,
  and clears `comp_hash`. An exact,
  longest-prefix, or one-segment namespaced match keeps that entry's prompt
  and `comp_hash`; only the stamped window changes. The catalog is staged at
  `/tmp/cc-<chat_id>.model-catalog.json` after the attempt-log reset and passed
  as `-c model_catalog_json`; the next launch's reset removes it rather than an
  exit trap. The table remains the authority: a missing row, an exam run
  (`CODEX_ISOLATION=exam`), or any dump, parse or staging failure skips the
  flag and launches on the bundled catalog unchanged. The usable window is the
  full row value, and Codex still starts auto-compaction at 90%.

### Account balances

- **Separate current account status.** The Bot module owns
  `GET /api/module/bot/balances[?refresh=true]`, behind its authenticated
  configured-maintainer gate. It returns OpenRouter then DeepSeek in a
  `providers` envelope. No spend sync, subscription refresh, model turn,
  database write or VM wake is part of this read.
- **Official account semantics.** OpenRouter's
  `GET https://openrouter.ai/api/v1/credits` reports `data.total_credits` and
  `data.total_usage`; remaining USD is `total_credits - total_usage`. The
  per-key `/api/v1/key` allowance (`limit_remaining`) is different and is not
  displayed. DeepSeek's `GET https://api.deepseek.com/user/balance` reports
  `is_available` and `balance_infos` with `currency`, `total_balance`,
  `granted_balance` and `topped_up_balance`. Remaining is `total_balance`,
  which already includes granted and topped-up credit. Never add those
  components again. Preserve each currency row, including real zero, without
  summing providers or currencies or converting them.
- **API-process credentials.** Both official endpoints use Bearer keys from
  `OPENROUTER_API_KEY` and `DEEPSEEK_API_KEY` in the API process environment.
  SAM's optional `OpenRouterApiKey` and `DeepSeekApiKey` parameters have
  `NoEcho: true` and empty defaults, and map only into the API function.
  GitHub deployment reads these variables from its existing `CONFIG` secret;
  manual deployment uses the existing environment / `.env` path. Missing or
  empty keys yield `not_configured` without a network attempt, not a zero
  balance. No key is returned to the browser or included in logs, notes or
  fixtures. Deployment wiring does not provision a missing provider key.
- **Scoped Lambda exception.** These API-key balance reads originate from the
  API Lambda. The stable-source-IP VM requirement applies to the Codex/Grok/agy
  subscription reads, not these balance APIs; their existing execution,
  refresh cadence and credential ownership remain unchanged.
- **Bounded reads and cache.** Providers run concurrently with an 8-second
  per-provider timeout and isolated failures. A process-local 60-second TTL
  matches Live's polling cadence; `refresh=true` bypasses it. This is not a
  durable history or shared cross-Lambda cache. A failed read retains that
  process's last successful provider value as `stale` with its original
  `observed_at`; without a previous success it returns `error`. A missing key
  remains `not_configured`, never stale success. Successful values use `ok`.
  Closed error codes are `auth_failed` for 401, `http_error` for other non-2xx,
  `transport_error` for network failures, and `parse_failed` for invalid
  payloads. Never expose raw response bodies or exception text.
- **Compact Live-only display (todos 4151 / 4152).** Account balances precedes
  Subscription limits in the left column, and follows Model share on narrow
  panels. OpenRouter then DeepSeek appear as provider label/amount rows directly
  on the canvas, with a two-column split at 380px section width and hairline
  rows below it. Remaining amounts use `text-base font-semibold tabular-nums`;
  separate currency rows and screen-reader currency names remain. There are no
  used/purchased or granted/topped-up details, observation-time rows, freshness
  badges or balance retry controls. Loading or missing amounts use a placeholder,
  never an invented zero; retained amounts remain displayable without a visible
  stale badge. Detailed state and forced refresh remain API capabilities.
  Polling stays at 60 seconds. Over-time neither mounts nor polls balances.

### Storage

- **Two tables, two roles.** `model_request_usage` is the append-only
  per-request ledger; `model_usage_window` is the hour/day aggregate the Bot
  Usage views read. `model_usage_daily` and `model_usage_hourly` are retired
  after the history import.
- **Request-detail ledger.** One row per measured request: public string
  `user_id` and `chat_id`, `occurred_at`, `recorded_at`, `source`
  (`openrouter` / `deepseek` / `relay` for a transitional legacy pipe),
  `basis` (`transcript_request` / `result_turn` / `local_http`), `backend`,
  `model`, `request_id`, nullable input / output / cache-read / cache-write
  counters, `duration_ms` (a locally derived per-request value when the source
  can derive one, todo 4577), `cost_usd`, `cost_basis`, nullable `provider`
  (the OpenRouter endpoint tag or provider name observed on that dsh request,
  todo 4758; NULL when the source cannot see the upstream, and never
  backfilled). `(source,
  request_id)` is unique and writes are `ON CONFLICT DO NOTHING`: a repeated
  ingest is a no-op, never an overwrite. Counters are NULL when the source did
  not measure them, never a fabricated zero. Rows stay meaningful after an
  account row is gone because both identifiers are the public strings.
- **Canonical model identity.** Every usage row records an OpenRouter model by
  its bare catalog id without the vendor prefix (`deepseek-v4.1-flash-1017`,
  `gemini-3.5-flash-lite`, `glm-5.3`), never the provider's prefixed or dated
  form (`deepseek/deepseek-v4.1-flash-20261017`). One canonicalizer runs at
  every write: strip a trailing routing suffix (`:nitro` / `:floor` /
  `:online` / `:free`, case-insensitive), apply a static provider-native alias
  (todo 4727: Baseten's `deepseek-ai/DeepSeek-V4.1-Flash-1017-Fast` and the
  vendor-less `DeepSeek-V4.1-Flash-1017-Fast` a transcript reports, plus
  Fireworks' `accounts/fireworks/{routers,models}/deepseek-v4p1-flash-1017[-ultrafast]`
  path ids and the prefix-truncated spellings past writes kept, are the same
  weights as `deepseek/deepseek-v4.1-flash-1017`, matched case-insensitively;
  a Fireworks path is resolved by its trailing slug),
  resolve the dated `canonical_slug` through the catalog map, then drop the
  vendor segment. `:batch` / `:tee` are
  variant identities and keep their suffix; `*`, `unknown`, an id without `/`
  (unless the static alias table names it) and a `~` moving alias pass through.
  One model is therefore one row across the ledger and the window.
  `derive_provider` keeps its bare-id prefix fallbacks, so the provider shown
  does not change.
- **Configurable aliases and prices (todo 4785).** The owner's
  `user_preference` row keyed `model_pricing` holds
  `{"aliases": {"<provider id>": "<canonical model>"}, "provider_prices":
  {"<source>": {"<bare canonical model>": {"prompt": n, "completion": n,
  "cache_read": n, "cache_write": n}}}}` (USD per token). A configured alias
  matches case-insensitively on the full id, the vendor-less id, or a
  Fireworks trailing slug, and takes priority over the built-in
  `PROVIDER_MODEL_ALIASES` table. A configured price overrides the built-in
  `PROVIDER_PRICES` entry for the same `(source, canonical model)`, before the
  OpenRouter catalog fallback. Usage writes and syncs load the row once and
  thread it through the record and sync callers; malformed config is ignored
  with a warning on read (usage writes continue), and rejected on write.
  `y usage pricing show|set|clear` manages it over the existing
  `/api/user-preference` route.
- **Cost estimation.** `estimated` comes from the public OpenRouter catalog
  (`GET https://openrouter.ai/api/v1/models`; per-token
  `pricing.prompt/completion/input_cache_read/input_cache_write` as strings),
  cached on the host for ten minutes. A lookup resolves the exact id first and
  then the unique bare suffix (the part after `/`) of a catalog id, so a bare
  recorded id, or the same id with a routing suffix, prices at the same
  prefixed catalog entry; an ambiguous suffix is unresolved. An unresolved
  model, or a subscription turn with no per-token price (agy), stores
  `cost_usd NULL` with `cost_basis='unknown'`; never a fabricated zero. A
  routed provider is priced from configured `model_pricing.provider_prices`,
  then the static `PROVIDER_PRICES` table, before the catalog, because the
  catalog lists the list price, not the provider's fast-tier price: Baseten
  and Fireworks `deepseek-v4.1-flash-1017` keep their measured rates, and
  newer models are priced from the owner config without a code change. The
  cost vocabulary is `real` / `estimated` / `unknown`.
- **Merged window grain.** One `model_usage_window` row per
  `(user_id, grain, window_start, source, model)`; `grain` is `hour` or `day`
  and `window_start` is a timestamptz holding the local bucket start in UTC, so
  a local date/hour round-trips exactly. Counters are 64-bit; `requests` counts
  measured requests; `duration_ms` / `throughput_tps` carry provider p50 values
  or a value derived from output tokens over duration (todo 4614 defines both
  bases and the day aggregation); `updated_at` is the
  freshness marker (no separate `synced_at`). `all_tokens` is not stored: the
  API payload computes input + output + cache-read + cache-write, and
  `cache_create_tokens` is the stored `cache_write_tokens`. The model-daily and
  model-hourly payloads carry the row's nullable `duration_ms` and
  `throughput_tps` unchanged (todo 4577). `provider` is
  derived from the model id at read time. `model='*'` is the all-models
  sentinel for imported legacy rows.
- **No `scope` columns.** A per-key, per-account or per-bot split is out of
  scope; the aggregate is the product question. The ledger carries `chat_id`,
  so trace-level attribution joins on it.
- **Layering.** Standard entity, repository, service slice; the CLI and worker
  call only the service; migration SQL is hand-run by the maintainer per the
  repo convention.

### Write-through adapters

- **Transcripts.** `store_rows` keeps its validation, then
  `model_request_usage.record_transcript_rows` writes one ledger row per kept
  row: `basis='transcript_request'`, `backend='claude_code'`, and `source`
  resolved from the chat's current bot config (`provider_base_url` host → pipe:
  `openrouter` | `deepseek` | `relay`). When the scanner derived a local
  `duration_ms`, the same value is copied to the ledger. A re-botted chat
  attributes later rows to the then-current bot. A ledger failure is logged and
  never fails the upload.
- **Worker result turns.** `record_backend_turn` writes one ledger row for a
  Codex or agy result turn with `basis='result_turn'`; `worker/monitor.py` is
  the caller. agy is `source='agy'` with `estimate=False`, so its cost is
  `unknown`; Codex resolves the source from the bot config and may estimate.
  dsh (todo 4579) reports usage per step, so it calls `record_backend_turn`
  with `ledger=False` and writes one `model_request_usage.record_steps` row
  per `step_end` instead (same `basis`, `backend='dsh'`, the step's counters
  and `duration_ms`); the source resolves from the bot config like Codex.
- **Alias normalization.** `model_pricing.alias_map(catalog)` maps a dated
  `canonical_slug` to its unique plain catalog id (variant and opaque ids
  skipped; an ambiguous slug omitted), and `canonical_usage_model` applies the
  routing-suffix strip, the static provider-native alias table
  (`PROVIDER_MODEL_ALIASES`, an id the catalog does not list under this name,
  in the vendor-prefixed, the transcript's vendor-less, and Fireworks'
  path/slug spellings; `fireworks_model_slug` reduces a Fireworks path to its
  trailing slug before the same lookup), owner `model_pricing.aliases` ahead
  of that static table, that map, and the vendor strip. The ledger applies it
  at `build_row`; transcript uploads build the map once and use it for both the
  stored rows and the ledger, and `chat_model_activity` receives it so trace
  activity agrees. Relay and legacy passthrough ids are absent from the catalog
  and keep their id unless they carry a vendor prefix.
- **Context-window lookup.** `model_context.get_context_window` and
  `match_catalog_id` resolve the base id after the same routing-suffix strip,
  so a bot pinned to a `:nitro` id keeps its base window. Launch routing,
  `bot_config.model`, `backends[].model` and `model_context_window` are
  config/launch identity and are not rewritten.
- **Inline.** `_run_inline` passes the provider `usage` dict the inline runners
  already return to `record_inline`: `source='inline'`, `basis='local_http'`,
  a per-call `inline-<chat_id>-<uuid>` request id, and duration from the worker
  clock. Cache read comes from `prompt_tokens_details.cached_tokens` /
  `input_tokens_details.cached_tokens`; inline has no cache-write counter. A
  missing usage dict still leaves a row with NULL counters.

### Provider adapters and sync

- **OpenRouter Analytics is the OpenRouter writer.** With
  `OPENROUTER_MANAGEMENT_KEY`, `storage.service.model_usage_analytics` calls
  `GET /api/v1/analytics/meta` (the `model` dimension is present) and
  `POST /api/v1/analytics/query` with the metric set,
  `dimensions=["model"]`, `granularity="hour"`, and an ISO-8601 UTC
  `time_range`. The provider caps `limit` at 10000 (a larger value is a 400),
  so the adapter sends that cap. It maps each row's provider-dated model id to
  the bare catalog id, re-buckets each hour row into the local hour and local day,
  and writes `source='openrouter'`, `basis='provider_aggregate'`,
  `cost_basis='real'`; latency and throughput come from p50. A successful pull
  deletes and rewrites its window (an empty success clears it); a missing key,
  transport or parse failure writes nothing and leaves prior rows. A
  `metadata.truncated` response logs a warning and undercounts because there is
  no pagination yet. Pulling the provider's day grain was rejected: it
  misattributes across local day boundaries.
- **The ledger rollup is every other source.**
  `model_usage_backend.sync_backend` folds `deepseek`, `agy`, `inline`, a
  transitional legacy `relay` pipe and `unknown` rows from the ledger into both
  grains over a two-day local window, deleting and rewriting its own rows. A
  request count is one ledger row; `duration_ms` is the sum over rows that
  carry one, and `throughput_tps` divides only their output tokens by that gap
  (todo 4577), never a stored column. `cost_basis` is `unknown` when any
  contributing request is unpriced, `estimated` when every contribution is an
  estimate, else `real`. `openrouter` falls back to this rollup only when
  analytics produced no rows: a missing management key (analytics cannot run)
  or a successful pull with zero rows. A cooldown skip or a transport/parse
  failure writes nothing for `openrouter`, so a prior real reading is never
  deleted and replaced by an estimate.
- **Per-source exclusivity.** One adapter writes each source; two adapters
  never write the same source for the same window.
- **Triggers.** Three, all through the same service: a scheduled worker action
  every five minutes; `y usage sync`, the only explicit on-demand path; and an
  authenticated API sync endpoint the web Live panel calls in the background on
  open and on focus / visibility return, returning the result envelope so the
  panel revalidates stored rows silently. The web view has no refresh button: a
  failure shows nothing and keeps the cached rows, and the five-minute schedule
  is its backstop. The envelope reports one result per source and carries
  `last_synced_at`.
- **Stale-gated refresh (`if_stale_seconds`).** The API sync accepts an optional
  window; when this user's last adapter pull is younger than it, that pull is
  skipped and the envelope says so, while the cheap local ledger rollup still
  runs. The per-user marker stays in the `user_preference` key
  `model_usage_sync` (`{"last_synced_at": <ISO8601 UTC>}`), stamped when an
  adapter pull starts so a failing provider also cools down. This lets the Live
  panel fire a non-blocking background refresh without repeating the work the
  five-minute schedule already did.
- **agy closeout rollup.** After writing a completed agy turn the worker also
  calls `sync_backend(user_id, "agy")` best-effort, so its model appears in Live
  immediately. The five-minute schedule remains the backstop; a rollup failure
  is logged and never affects closeout.
- **Day stamping.** The local bucket is `Y_AGENT_TIMEZONE` (default
  Asia/Shanghai). `window_start` stores the UTC instant of the local bucket
  start, so a local date/hour round-trips exactly on read.
- **No streaming caveat.** There is no proxy parser to keep in step: each
  adapter reads the provider or the ledger, not a relay stream.

### Throughput and latency aggregation (todo 4614)

- **Two bases share one column.** `source=openrouter` stores the provider's
  `p50_throughput` (p50 output tokens per generation second, a generation-only
  streaming rate) and `p50_latency` (per-request ms), both provider aggregates
  for a `(model, bucket)` that cannot be recomputed from the row's counters.
  Every ledger-rollup source (`deepseek`, `agy`, `inline`, `unknown`, legacy
  `relay`) stores its `duration_ms` as the sum over the requests that carry a
  duration and `throughput_tps` as their output tokens divided by that sum
  (todo 4577): an output-token-weighted mean of whole-request rates, including
  queue, prefill, generation and any tool wait inside a dsh step. It is neither
  a streaming-only rate nor TTFT, and a figure from one basis is never
  displayed as if it came from the other.
- **Hour rows stay as reported; day rows are folded.** An
  `openrouter` hour row keeps the provider's p50 for that bucket. Its day row
  does not retain one arbitrary hour (the pre-4614 behavior): `duration_ms` and
  `throughput_tps` are the output-token-weighted mean over the day's hour rows
  that carry a value, with each hour's `tokens_completion` as its weight. A
  zero-output hour keeps its own value on the hour row but does not enter the
  day mean; a day whose hours all have zero output tokens falls back to a plain
  mean; a day with no timed hour row stores NULL; the summed counters are
  unaffected. `model_usage_analytics._fold` folds hour buckets into the day
  bucket and `_rows_for` resolves the day means, so the stored day row is
  already the aggregate. Ledger day rows are computed from ledger rows at both
  grains and are unchanged.
- **Never additive.** A period total, a stacked series or any other multi-row
  tok/s number is the same output-token-weighted mean over the rows that carry
  a value, shown unavailable when nothing is timed. Sources that record no
  duration (Codex and agy result turns, legacy `relay` rows) stay NULL and are
  excluded from the mean, never counted as zero.
- **Read path unchanged.** The model-daily and model-hourly payloads keep
  carrying the stored nullable values; the aggregation is a write-side fold,
  not a read-time recompute.

### Price ratio metrics (todos 4759, 4846)

- **The toggle becomes Tokens | Cost | Requests | Speed | Price.** `Speed` is
  the former `Tok/s` option renamed: same values, same measurement bases and
  the same weighted-mean rules as 58a-58f. Only the option text, the card title
  and the table heading change, and only in Over-time; Live keeps its `Tok/s`
  column and its Model share strip label. `Price` is a second non-additive
  option, defined below.
- **Price is a blended tokens-per-dollar ratio.** `tok per $1` is
  `Σ all_tokens / Σ cost` over the rows that carry a known cost, and the same
  formula applies to a (model, period) cell, a model's range value and the
  whole-range total. Like the tok/s mean it is a blended ratio, never a sum, a
  mean or a maximum of per-period ratios, so a cheap low-volume period cannot
  be averaged into an expensive high-volume one. `all_tokens` is the same
  total the Tokens metric uses (input plus output plus cache read and write),
  so the figure reflects cache hits and is not a catalog price. Cost basis
  governs membership, not the formula: `real` and `estimated` rows count, and
  `cost_basis='unknown'` rows are excluded whole, their tokens included, so an
  unpriced model never enters the numerator or denominator.
- **One weighted total series with an optional dashed `@100` line.** The chart
  draws one solid point per period: the period's blended tokens-per-dollar
  weighted total over all priced rows when the model query is empty, or over
  the query's matches when it is non-empty. A non-persisted `@100` toggle,
  default off, overlays a dashed @100 line on the same population, computed as
  `@100 = tok per $1 × mixed tok/s / 100`, where the tok/s factor is the same
  output-token-weighted mean over the same rows (only rows that both count for
  price and carry a timed duration feed it), so the price and the speed factor
  always describe the same traffic; there is no separate `Price @100` option.
  The card sets a short unit label beside the toggle, `tok/$1` when off and
  `tok/$1 + tok@100/$1` when on, with no caption prose. The tooltip shows the
  solid line's value as `Mean` formatted per dollar (green solid swatch) and,
  when the toggle is on, the dashed line's value as `@100` formatted per
  `tok@100/$1` (green dashed swatch), reading `-` for a missing point. The
  toggle button's title reads `Overlay the dashed @100 line (tok@100/$1)` when
  off and `Hide the dashed @100 overlay` when on. Per-cell values compress with
  `K` / `M` (`518.0K tok@100/$1`), and a value below 1M keeps the `K` step
  rather than reading `0.00M`.
- **No point, never zero.** A selection with no known cost has no Price point;
  one with no timed throughput has no @100 point. Such a cell is null, reads
  `-`, and breaks its line (`connectNulls` stays off); nothing is drawn at 0. A
  known basis with `cost=0` has no finite ratio and is skipped the same way,
  and negative cost credits are excluded. The solid line may therefore carry a
  point in a period where the dashed @100 line breaks.
- **Single main series on the chart, all priced models in the table.** Like
  Speed, the Price chart has no per-model series, no legend, no isolation and
  no "Other" fold; the `@100` toggle adds only the dashed @100 line over the
  same population, and a non-empty Filter models query replaces the population
  with its matches rather than adding series. The history table keeps every
  priced model in ratio order with blended per-period values, a `Range mean`
  last column and `-` for missing values, and stays on the raw Price basis even
  when `@100` is on.
- **No additive surfaces.** Price hides the contribution card, the hourly grid
  at `H` and the daily-averages strip like Speed, and never folds a tail into
  "Other": a ratio has no per-day contribution to chart and an "Other" bucket
  has no single model to attribute a ratio to.
- **Derived, not stored.** The raw ratio and its dashed @100 line come from
  one read-time fold over the returned rows: the same rows feed the cost/token
  accumulators and the tokps accumulator, so both lines always describe the
  same traffic. No per-metric column is written to the window tables, and one
  pure module owns the single-series row data, the dashed @100 row data and
  the unit labels so the encoding has a single source.

### History import (one-shot)

- **One maintainer SQL migration.** `migration/4570_usage_ledger_window.sql`
  creates the new tables and copies the relay's remaining rows once:
  `model_usage_daily` → `grain='day'` and `model_usage_hourly` →
  `grain='hour'`, both with `basis='admin_backfill'`. The local
  `usage_date`/`usage_hour` becomes a `window_start` timestamptz in
  `Asia/Shanghai`, the source `crs` becomes `relay`, legacy shared-scope rows
  collapse to `model='*'`, and `notional` / `rated` cost becomes `estimated`
  (`unknown` wins when any contributing row is unknown). An unrecognized
  legacy `window_key` outside the new closed vocabulary maps to
  `window_kind='custom'` with NULL minutes instead of violating the check
  constraint (`extra:one_week_fable`, 568 rows, is the one such key in the
  4570 data), so the row stays distinct rather than collapsing into a known
  window; the empty-string key is still skipped. The copy is
  `INSERT … SELECT` with `ON CONFLICT DO NOTHING`, guarded by
  `CREATE TABLE IF NOT EXISTS`; there is no DROP, ALTER, DELETE or TRUNCATE.
- **No credentials.** The import reads tables that are already in the same
  database; it needs no relay admin session, login or environment secret.
- **Provider history uses the adapter.** `y usage backfill [--days N]
  [--json]` is a manual one-shot that pulls OpenRouter Analytics hourly buckets
  for the last `N` local days (default 32, the relay's old retention) and
  re-buckets them into local hour and day rows, then runs the ledger rollup so
  the other sources are current. The recurring worker still spans only
  yesterday and today.
- **Yesterday cap.** The migration's history copy is a one-time snapshot.
  Go-forward sync owns the in-progress day now that the relay has stopped, so
  the copy does not compete with a live adapter.
- **Lifetime anchor rejected.** A design for storing the relay's all-time
  cumulative total as a sentinel row (distinct scope, epoch date) was cut
  before implementation: a cumulative lump and an additive daily series in one
  table create a standing double-count hazard for every consumer, and the
  dated window covers the actual charting need. History older than what the
  relay retained is acknowledged as unrecoverable.

### Hourly grain decisions

- **One table, two grains.** `model_usage_window` stores `grain='hour'` and
  `grain='day'` rows side by side with an explicit grain column, so no consumer
  can double count by mixing them and one unique key covers both.
- **Stored cost is the adapter's.** OpenRouter analytics stores provider
  `real` cost; the ledger rollup stores the catalog estimate (`estimated`) or
  `unknown` when any request is unpriced. An empty hour has no row (the client
  distinguishes recorded zero, missing and future).
- **Reconciliation.** Tokens and requests reconcile across grains because both
  are derived from the same rows in one adapter pass. Cost reconciles when the
  same adapter writes both grains; an imported legacy window is labelled
  `admin_backfill` so it is not mistaken for a live reading.
- **API payload unchanged.** `GET /api/usage/model-hourly` computes `partial`
  server-side for the row whose local hour equals the server's current
  configured-timezone hour; the browser clock never decides it.
  `cache_create_tokens` maps to stored `cache_write_tokens`, and `all_tokens`
  is computed in the payload.
- **One sync, five-minute cadence.** Both grains share the worker schedule and
  the same CLI/API entry points; the result envelope carries per-source counts.
- **Presentation.** The todo 4152 Live layout remains: at
  `@min-[720px]`, balances, subscription limits and Today by hour sit left of
  the Model share donut. The header carries the Live-only window-derived run
  rate (RPM/TPM) beside the date/zone metadata. The donut stays on the right even when hourly activity
  is absent; Models spans both columns below. Narrow DOM order is Model share,
  Account balances, Subscription limits, Today by hour, Models. Sections use
  canvas hairlines, not enclosing cards. Over-time gains an `H`
  granularity that fetches `model-hourly`, caps the window at seven days and
  charts the intersection of that cap with the selected range; what
  `H` renders below the stacked chart was later superseded by todo 3566 (next
  section). Active-hours analytics and per-key/per-bot hourly attribution stay
  out of scope; todo 3165's broader exclusion of any hourly grid holds except
  for the single surface todo 3566 reopened.

### Seven-day hourly grid decisions (todo 3566)

- **`H` swaps the card, it does not add one.** At `H` granularity the Over-time
  tab mounts an hourly card of the charted window's calendar-date rows (at most
  seven) by 24 hour columns (00-23) *instead of* the daily contribution card,
  never both. Daily / weekly / monthly keep the daily card unchanged, and `H`
  neither fetches daily totals nor mounts the year-window heatmap.
- **One fetch, no synthesis.** The grid consumes the hourly rows the `H`
  granularity already fetches and re-buckets (the selected range resolved
  through `GET /api/usage/range`, intersected with the seven-day cap, with the
  existing one-date fetch padding).
  Hourly values are never derived from daily rows, and already-converted rows
  are not re-bucketed a second time.
- **Seven-day cap, charted as the selected range's intersection.** The `H`
  window is the last seven local dates ending at the range end or today,
  whichever is earlier, so dates after today are never padded in. An unbounded
  or wider range (month, all, empty) still draws the last seven days; an
  explicit five-date range draws those five dates, `today` draws one, and a
  window that ends before today draws its own most recent seven dates. Every
  hour slot is generated from the resolved window rather than from the dates
  that happen to appear in the data; the grid never pads a narrower window back
  to seven rows with empty dates.
- **All models, unless a model query is active.** With an empty Filter models
  query the grid sums the selected metric across every returned model, and the
  daily card does the same. The over-time legend's model / "Other" toggles
  still narrow only the stacked chart. A non-empty query masks non-matching
  models' usage to zero and keeps row presence, so a missing hour stays missing
  and a recorded zero stays a recorded zero; the history table follows the same
  query (story 66e). Per-bot and per-key attribution remain excluded.
- **Absence is not zero.** A present row whose summed metric is 0 is a recorded
  zero and keeps the existing filled neutral cell. A slot with no row reads as
  missing (unfilled cell plus a dash), a slot after the current instant reads as
  future (unfilled cell plus a distinct dot), and the in-progress state comes
  only from the server's `partial` flag. The browser clock may distinguish an
  unobserved future slot; it never invents, clears, or overrides `partial`, and
  the grid never claims ingestion failed.
- **Window-derived magnitude scale, per card (todo 3571).** The theme-derived
  neutral-zero/green ramp is shared with the daily card rather than copied. Bin
  boundaries are nice-rounded quintiles of that card's own non-empty cells
  (drop `<= 0`, 0.2/0.4/0.6/0.8 linear quantiles, round each up to `1/2/5 x
  10^k`, keep a candidate only when it opens an occupied bin below the window
  max). Daily and hourly each bin independently and are never on screen
  together; colors are comparable within a card, not across granularity, metric
  or time filter, which is why the legend prints real boundaries and states
  that the scale is relative to this window. This is not share-of-window-max
  normalization: an idle window stays pale when its own distribution is low,
  and a single outlier moves a quantile rather than the whole ramp. The former
  absolute 100M / $100 / 1,000 steps, 5x ceiling and above-ceiling ramp are
  gone. Value 0 keeps the todo-2980 gray and stays out of the quantile domain;
  missing / future / `partial` marks are unchanged.
- **Readable without color.** Title is `Hourly tokens` / `Hourly cost` /
  `Hourly requests`; every hour column and every window date is labelled, the
  state legend names recorded zero, missing and future, and focus exposes the
  same full readout as hover on a semantic grid with row and column headers.
- **Compact, not redesigned.** Existing card tokens, rounded cells, quiet gaps
  and the fit-to-panel approach are retained with a wider date gutter; no new
  chart library, palette or dashboard control is introduced.
- **Empty keeps the charted window.** A successful but empty hourly response
  renders every slot of the charted window as no-data / future (lower content
  keeps its empty state) instead of hiding the view; loading and error states
  remain distinct from it.

### Subscription limit-window status

- **Separate operational dataset; one derived latest snapshot (revised todo
  3226, storage moved in todo 4570), plus a limit-window history (todo 3717).**
  Subscription limit windows are current provider-account status, not spend:
  they do not share the usage window tables, spend sync, or spend aggregation.
  The latest snapshot is no longer a `user_preference` row:
  `subscription_limit_attempt` records one row per refresh and
  `subscription_limit_observation` records its per-account and per-window
  values, so the latest card and the hourly record are two reads of one
  append-only store. The original "every read is live, nothing is persisted"
  design was replaced because `GET /api/usage/limits` was consistently one of
  the three slowest y-agent routes (24h baseline p50 3.63s / p95 12.30s / p99
  15.46s, VM/SSH/CLI on every request): a 30-minute worker schedule now
  records one attempt and its observations per user, and an ordinary poll
  reads only the latest successful attempt. The live VM/SSH/CLI path still
  exists — it moved from every poll's request path to the schedule (and to the
  explicit manual retry) — so the underlying reads, their VM execution, and
  their error vocabulary are unchanged; see "Persisted snapshot" below for
  the read/refresh/failure/lock contract this introduced.
- **Three providers, three readers, one envelope (todo 4138; agy in todo
  4461).** `codex_usage_api` for openai/codex (authenticated GET of the Codex
  usage endpoint), `xai_billing_credits` for xai (authenticated GET of the
  xAI CLI's billing endpoint, tried in two shapes; see below), and
  `agy_usage_cli` for google/agy (the Antigravity CLI's own `/usage` report,
  run as a subprocess; see below). The three run concurrently; one reader's
  failure is isolated into the envelope's `errors[]` and cannot take the
  others down. There is no provider-selector flag: callers take the whole
  envelope or nothing. The Claude subscription reader, its on-VM scrape cache,
  and `y claude usage` are removed. `normalize_envelope` and
  `read_snapshot` drop `claude_code` rows and errors whose origin is the
  removed Claude reader, `claude_code`, or `anthropic`. That filter does not
  rewrite the stored attempt history by itself; a new refresh simply stops
  carrying those rows forward. Stored limit-history rows are not deleted.
- **claude-relay-service is not in this path at all.** The earlier design read
  both providers through a CRS self-service endpoint backed by CRS's Redis
  snapshots. That was removed, not wrapped: CRS's per-key fan-out, its
  passive Codex response-header snapshot, its relay-account scoping, and the
  `no_stable_account_scope` result no longer exist here. The daily **spend**
  sync no longer runs on CRS either: the relay is decommissioned and spend
  comes from the direct adapters above.
- **Window kinds are per provider, not a fixed pair.** Contract kinds are
  `five_hour`, `one_week`, and `billing_period`. Codex reports its rolling
  rate-limit windows, keyed on each window's own reported duration and
  **never** on primary/secondary position (a live sample returned the one-week
  window as "primary" with the secondary null); xAI reports one
  `billing_period` usage row with the period end as its reset; agy reports a
  `five_hour` and a `one_week` bucket. A row is usable when **any** window
  carries a real percentage. Demanding the 5-hour/1-week pair would leave Grok
  permanently unavailable. The Live limits cell draws Codex's weekly window,
  agy's 5-hour and weekly windows (5-hour first), and Grok's
  billing-period window; Codex's 5-hour window stays in the payload undrawn.
  A window kind the provider declares but whose bucket is missing renders
  `not reported` with `reset unavailable`, never 0%.
  Model-specific extra windows are not collected or served. A provider-specific
  `extra` map (xAI's `used`/`monthlyLimit`, prepaid balance,
  on-demand cap/used, unified-billing flag) may still ride on the window.
- **xAI's percent has two source shapes, plain-first (todo 3001).** The
  reader is not a single fixed-field parse: it requests the plain
  `GET /v1/billing` view first and derives `used_percent` from
  `config.used.val / config.monthlyLimit.val * 100` (guarded against a
  missing/non-numeric/zero-or-negative denominator: a malformed pair
  normalizes to no window, never a fabricated percent); only when that view
  yields no window does it fall back to `GET /v1/billing?format=credits` and
  read `config.creditUsagePercent` directly when present. Both shapes share
  one parser and the same `billing_period` window kind, so nothing downstream
  (contract, envelope, web view) needs to know which shape produced a given
  reading. Plain-first exists because, as of 2026-08-03, the account's
  `?format=credits` view stopped carrying `creditUsagePercent` while the plain
  view's `used`/`monthlyLimit` pair stayed populated (the reverse of the
  shape this reader originally shipped against, todo 2872).
- **agy is read through its own CLI (todo 4461).** Antigravity's subscription
  status is only exposed by its CLI, so `agy_usage_cli` runs
  `agy -p "/usage" --output-format json` in a subprocess (15s timeout,
  `cwd=/tmp`) and parses stdout; y-agent never reads or rotates the agy OAuth
  token and never parses the human-readable `response` text. Only the first
  group ("Gemini Models") is collected: `used_percent` is
  `(1 - remaining_fraction) * 100`, finite and clamped to 0..100, with the
  bucket's `window` (`weekly` / `5h`) mapped to `one_week` / `five_hour`. A
  `reset_time` of the epoch placeholder (`1970-01-01T00:00:00Z`) or an absent
  or unparseable value becomes null, never a 1970 countdown. Signed out, the
  CLI prints "Authentication required..." on stderr and then waits for its own
  long auth timeout, so a timeout (or any non-zero exit) carrying that text
  maps to `reauth_required`; an unrecognized or percent-less shape maps to
  `parse_failed`; a timeout without auth text, a missing binary, or another
  non-zero exit maps to `transport_error`. The documented exit-2 Gemini
  API-key shape (not reproducible on the authenticated VM) maps defensively to
  `not_logged_in`. The read is read-only, spends no model tokens, and needs no
  cache beyond the existing 30-minute snapshot.
- **Execution on the VM, not in Lambda.** Every subscription read (the two
  provider HTTP reads and the agy subprocess) lives
  in `y usage limits [--json] [--refresh]`, which runs on the user's VM. Two
  callers SSH-exec it and normalize the returned envelope: the 30-minute
  worker schedule (`refresh_and_persist_snapshot`, unforced) and
  `GET /api/usage/limits?refresh=true` (the same function, forced). The
  reason for VM execution is source IP: shared cloud egress already drew a
  rate-limit response from one vendor on an unauthenticated probe and another
  vendor is Cloudflare-fronted, while the VM's address is stable and already
  known to both. The CLI emits exactly the envelope shape the normalizer
  consumes, so the envelope *is* the boundary contract, pinned from both
  sides.
- **Layering: transport in `agent`, normalization and the persisted attempts
  in `storage`.** SSH orchestration, the per-user refresh lock, and the
  VM-asleep guard live in `agent.usage_limits`; `storage.service.model_usage_
  limits` keeps normalization (`normalize_envelope(raw, ttl_seconds,
  origin)`, dict in, dict out, no transport vocabulary) plus `read_snapshot`,
  and `storage.service.model_usage_limit_history` writes the attempt and its
  observations (`record_attempt`) and derives the Live envelope
  (`latest_snapshot`, `with_read_freshness`), none of it with transport
  vocabulary. Putting the SSH
  call in `storage` was infeasible rather than merely inelegant: `storage`
  declares no dependency on `agent`, the dependency runs the other way, and
  CI resolves each package's environment separately, so a `storage` import of
  `agent` would fail its own test job.
- **Error vocabulary is a closed set of codes, never free text.** The CLI's
  provider-level codes are exactly `not_logged_in`, `reauth_required`,
  `parse_failed`, `transport_error`; the three readers add no code of their
  own (agy's auth wall is `reauth_required`, its exit-2 API-key shape
  `not_logged_in`). The backend wrapper adds transport-level
  codes `vm_unreachable`, `cli_failed`, `bad_payload`, plus `malformed_item` at
  envelope level, and the persisted snapshot adds two more: the startup-only
  `snapshot_unavailable` (todo 3226: no successful refresh has completed for
  this user yet) and `no_usage_vm` (this user owns no VM config, so there is
  nowhere to run the read; see "Refresh is owner-scoped" below). Availability
  is `available`, `unavailable`, or `reauth_required`. Raw exception text
  (which can carry a private IP or hostname) reaches logs only, never a
  caller-visible field, and the web maps every code to human copy with a
  generic fallback for anything unmapped.
- **Malformed data is never a number.** Missing, non-numeric, NaN, or infinite
  percentages normalize to null and render as unavailable; an unrecognized
  provider response shape becomes `parse_failed`. A vendor changing its schema
  must produce a dark cell, never a fabricated 0%.
- **Degradation rules.** Any non-`available` availability collapses to
  `unavailable` freshness. A stopped EC2 instance answers `vm_unreachable`
  immediately and is never started to serve a refresh; the previous successful
  attempt remains the source of the Live providers. Within one attempt, a
  per-provider row whose *read* failed this run (CLI codes `parse_failed` /
  `transport_error`) records that failure on its observation rather than
  blanking the cell or silently reusing an older value, and a durable state
  like `reauth_required` is recorded as a state, never masked by stale good
  data.
- **Persisted attempts: refresh cadence, locking, staleness, and startup
  (todo 3226; storage revised in todo 4570).** Each refresh records one
  `subscription_limit_attempt` (`attempt_id`, `attempted_at`, `trigger`,
  `error`; a NULL error means success) and its
  `subscription_limit_observation` rows: one account-level row carrying state,
  plan and limit-reached, plus one row per reported `window_kind` carrying
  `window_minutes`, `used_percent` and `reset_at`. The Live read derives
  `providers` from the newest *successful* attempt and `last_attempt_*` from
  the newest attempt of either kind; no preference row is written. A worker
  schedule calls `agent.usage_limits.refresh_and_persist_snapshot` every 30
  minutes for every *eligible* user (see "Refresh is owner-scoped" below);
  `?refresh=true` calls the identical function, forced, so the schedule and a
  manual retry share exactly one refresh path rather than two implementations
  that could drift. Each call first acquires a per-user pipeline lock
  (`refresh_usage_limits:<user_id>`); if the lock is already
  held (the schedule still running, or a concurrent manual retry), the
  schedule simply skips that user for this tick and a manual request returns
  the stored snapshot immediately with `refresh_in_progress: true` rather
  than queuing a second overlapping CLI run. A **failed** attempt (VM asleep,
  SSH/CLI error, or a structurally invalid payload) records an attempt row
  with its error and no observations, so the previous successful attempt still
  supplies the providers. A **successful** attempt (a structurally valid
  envelope, even one carrying isolated per-provider errors) is recorded as-is:
  a provider whose read failed in that attempt reports that failure rather than
  being merged with an older snapshot, and a backend absent from the attempt
  has no row. `observed_at` is never restamped; freshness is instead
  **recomputed on every read** from each row's own `observed_at` against a
  ten-minute read TTL (`READ_FRESH_SECONDS`, now narrower than the
  30-minute cadence, so a successful snapshot deliberately reads `stale`
  between refreshes and `observed_at` is never restamped). Before the first
  successful refresh for a user, reads
  return a bounded `{"providers": [], "errors": [{"origin": "snapshot",
  "error": "snapshot_unavailable"}]}` envelope — startup is fail-fast and
  never wakes or probes the VM from an ordinary poll.
- **Refresh cadence is 30 minutes.** The read-only sweep neither wakes a
  sleeping VM nor renews the runtime activity clock used by
  [idle-stop](vm-wake-lifecycle.md). An asleep VM records `vm_unreachable`.
  Freshness
  consequence: `READ_FRESH_SECONDS` stays 600, so provider rows read `fresh`
  for 10 minutes after each refresh and `stale` for the other 20, and they
  read `stale` with a `vm_unreachable` attempt error while the VM sleeps.
- **No subscription quota gate (todo 4138).** `record_refresh_success` does
  not read or write any bot's enabled bit. The old 95% gate on the named
  `fable` bot is removed. That bit stays at whatever value it already has
  (manual enable and disable still work). There is no replacement gate and no
  automatic enable. Routing still observes `enabled` through
  `agent.config._universe`. Alias dereference and the global-default fallback
  still do not re-check the final target's enabled bit; that boundary stays
  in [`bot-routing.md`](bot-routing.md).
- **Limit-window history (todo 3717).** The 30-minute sweep and a manual
  `?refresh=true` already share `refresh_and_persist_snapshot`. That function
  now also writes history, after the snapshot write, and a
  history failure only logs a warning: the returned snapshot is unchanged.
  Cadence stays "every 30 minutes while the VM is awake, plus manual
  refreshes". The hour is the query grain, not a promise that a collection
  happened. A lock-skipped call is not an attempt and is not recorded.
  Two tables: `model_usage_limit_attempt` (one row per attempt, with the
  local date and hour of `attempted_at`) and `model_usage_limit_observation`
  (one row per window, cascading on attempt delete). A failed attempt
  (`vm_unreachable`, `no_usage_vm`, `cli_failed`, `bad_payload`, or a
  providers-less envelope) writes the attempt only. A successful attempt
  records the incoming normalized envelope, never the merged-snapshot
  fallback. Each non-null window is a row (`five_hour`, `one_week`,
  `billing_period`); a provider that reports an error or no
  windows gets one provider-level row with an empty `window_key`; an expected
  backend absent from the envelope gets `state=missing`, with its error taken
  from `errors[]` by origin. NaN, bool, and non-numeric percents are stored
  NULL. `attempted_at` (collection) and `observed_at` (source) are never
  substituted. Freshness is derived at read. `attempted_at` is the attempt's
  start. 60 seconds is an allowance chosen above the sweep's 45-second
  per-user cap and the 30-second CLI timeout. It is not a measured completion
  time and not a bound on a manual retry, whose probe and SSH connect run
  outside the CLI timeout. A source time past the allowance is labelled
  `future`. A slow manual attempt therefore reads `future`, never falsely
  `fresh`. A null source time is `unknown`, an age within 300 seconds is
  `fresh`, otherwise
  `stale`, and any state other than `available` is `unavailable`. This
  describes the source against the attempt stamp, not how fresh the row is
  now.
  `attempt_id` is a full uuid minted once per attempt (a 6-character id
  collides often enough, across all users, that a real attempt would be
  dropped as a replay). The attempt plus its observations commit in one
  transaction. A replay is detected by an empty `RETURNING`, not by
  `rowcount`, which psycopg reports as -1 for `ON CONFLICT DO NOTHING`; the
  observations are then not written, so they cannot attach to the attempt
  that already owns the id. History is not written when the snapshot write
  itself raises, or when the sweep cancels the attempt before it returns.
  Two attempts that captured the same source reading are both kept, and the
  read reports them as one `distinct_observations`. Reset identity is the
  exact `reset_at`; a null reset is its own group and is never merged with a
  known reset or inferred from the window length, so a reset inside an hour
  yields two entries and the pre-reset peak survives in `max_used_percent`.
  A null reset is never inferred, so `max_used_percent` for a null-reset
  group is only an upper bound across whatever resets the source did not
  report.
  Two different `reset_at` values are kept apart rather than fuzzy-merged. Codex
  `plan_type` and `rate_limit.limit_reached` are account-wide: they are copied
  onto every Codex row of that attempt and never read as a per-window fact.
  `rate_limit.allowed` is a different field and is not stored. xAI
  leaves both NULL. The public Codex payload model
  (`RateLimitStatusPayload` / `RateLimitStatusDetails` in
  openai/codex `codex-rs/codex-backend-openapi-models`, read 2026-09-28)
  defines both fields; no authenticated response was probed, so a live body
  that diverges stays NULL rather than being guessed.
- **Refresh is owner-scoped, and the sweep is bounded (todo 3226 defect
  fix).** A subscription-limit read reports the provider logins of whatever
  machine it runs on, so it runs only on the user's *own* `default` VM config
  (`agent.usage_limits.resolve_usage_vm_config`), never on the global default
  user's VM. Generic VM resolution (`agent.config.resolve_vm_config`) also
  requires an owned default row and raises `VmConfigError` when none exists;
  it never inherits another user's VM or synthesizes local execution.
  A subscription-limit read for a user with no config of their own answers
  `no_usage_vm` immediately instead of reading someone else's subscription
  status. The schedule's eligible set is exactly the owners of such a config
  (`list_refresh_user_ids`, one query). This replaced a serial walk over every
  active user, which in production spent ~15s per user on an SSH connect
  timeout against the inherited dead host, never reached the one real user
  (position 111 of 124) inside the 900s Lambda timeout, and therefore left
  overlapping 5-minute invocations that advanced no snapshot at all
  (diagnosis: `pages/plan-3226-usage-limits-refresh-production-defect.md`).
  Execution is bounded on three axes so one slow user can never starve another
  and invocations can never accumulate: eligible users are attempted
  concurrently up to a fixed ceiling, each attempt is capped well above the
  CLI's own 30s timeout, and no attempt starts once less than one such cap
  remains of the attempt budget, which together with the eligibility and
  overhead allowances sits inside the run budget, which sits inside the
  30-minute cadence.
- **What the sweep does and does not guarantee about coverage (todo 3226).**
  One run attempts *every* eligible user within the schedule interval as long
  as the eligible set fits one run's guaranteed capacity — concurrency ceiling
  × the number of full per-user caps that fit in the **attempt budget** (32
  today, against two eligible users in production) — and that floor holds even
  in the worst case where every attempt burns its whole cap. The attempt
  budget is deliberately not the whole run budget: the eligibility allowance
  and a conservative overhead allowance are charged up front, and the attempt
  deadline is established after the eligibility query returns, so the
  *handler's* total stays inside the run budget however long that query
  actually took. Above that capacity
  there is deliberately **no** same-interval guarantee: the run attempts as
  many users as fit, reports the remainder with the `deadline` outcome, and
  logs a warning that the guarantee no longer holds; the per-tick rotation of
  the starting offset then makes coverage merely *eventual* (about
  `ceil(N / capacity)` ticks). That regime is a signal to raise the capacity,
  not a mode the sweep is designed to run in.
- **The wall-clock bounds only hold because nothing blocks the event loop
  (todo 3226).** `asyncio.wait_for` can cancel an attempt only when control
  returns to the loop, so every synchronous dependency on the refresh path —
  the owner lookup, the pipeline-lock acquire/release, the EC2 state probe,
  snapshot persistence, `ssh_exec`'s own wake/touch prelude, and the sweep's
  eligibility query — is dispatched to a thread, and the eligibility query
  carries its own timeout because it runs before any per-user bound exists.
  Otherwise a single stalled dependency would freeze every concurrent attempt
  *and* the run deadline, and could reproduce the same 900s Lambda timeout by
  a different route. The dispatch target is a module-owned executor, never
  `asyncio.to_thread` / the loop's default one: `asyncio.run`'s teardown
  awaits `loop.shutdown_default_executor()`, so a default-executor thread
  would put its full runtime straight back onto the scheduled handler and
  could hold the invocation to the 900s Lambda limit while the sweep reported
  a tidy timeout.
- **An executor is event-loop isolation, never a bound; the bound belongs to
  each operation (todo 3226, review round 3).** A running thread cannot be
  cancelled: a call whose awaiter timed out keeps going, still holding a
  pooled DB connection and its transaction, an already-acquired lock, or a
  socket, and a graceful interpreter exit still joins it
  (`concurrent.futures.thread` joins non-daemon workers at exit; only killing
  the process outright reclaims them). So the sweep does not rely on the pool for
  liveness. Every operation those threads run ends by itself: libpq
  `connect_timeout`, TCP keepalives and a bounded pool checkout in
  `storage.database.base`, plus a `statement_timeout` the refresh path opts
  into per call; botocore connect/read timeouts and capped retries in
  `agent.ec2_wake`; paramiko connect/banner/auth and channel timeouts in
  `ssh_exec`, whose client is force-closed both on its own timeout and when
  its caller is cancelled. Every one of those bounds is well under one
  schedule interval, so abandoned work drains between ticks instead of
  accumulating across warm invocations. Waking a stopped instance is the one
  operation with a much longer envelope, and it is deliberately left that way
  for the interactive paths that need a cold boot to succeed: the sweep never
  enters it, answering `vm_unreachable` on the sleep check instead.
- **Statement duration is bounded per workload, not per engine (todo 3226,
  review round 4).** The refresh path's DB calls run in threads nothing can
  cancel, so they opt into `storage.database.base.statement_timeout`, which
  applies `SET LOCAL statement_timeout` as each transaction begins: it
  reverts at commit/rollback, so it can never leak to the next user of a
  pooled connection, and it is re-applied per transaction, so a caller that
  commits mid-session stays bounded. It is scoped to the caller's context
  (the executor thread), and the claim it encodes is about these statements
  only — single-row reads and writes keyed by user plus one indexed
  eligibility query. It is deliberately *not* an engine-wide setting: that
  would also cancel valid long work elsewhere (bulk writes, rollup window
  replacement, `init_tables` DDL, a transaction waiting on a row lock), which
  nothing here has measured. The engine-wide settings are limited to the two
  that cannot cancel healthy work: `connect_timeout` and TCP keepalives. Two executors, not one:
  the usage-limit bookkeeping pool is separate from `ssh_exec`'s, so a stuck
  SSH session and the scheduled sweep's DB work cannot starve each other.
  Callers therefore do not need a timeout of their own for the pools to stay
  healthy, and none is claimed for them.
- **Lock release is shielded and bounded (todo 3226).** Shielded so a
  cancelled attempt still releases the user's lock instead of leaving it held
  for the full TTL; bounded so the cancellation path cannot itself hold the
  attempt (and the run) open — the per-user bound has to survive a slow
  release, not depend on it. If that bound fires, the release is abandoned
  and the lock's TTL, which is shorter than one schedule interval, is the
  backstop.
- **Sweep observability is bounded reason codes, never payloads (todo 3226).**
  Each attempted user emits one log line with a closed outcome code — `ok`,
  `partial` (attempt succeeded but a provider read failed), `failed`,
  `locked`, `timeout`, `deadline`, `error` — plus a reason and a duration;
  each run emits one completion summary with the eligible count, the run's
  guaranteed capacity, and the per-outcome tally. The reason is validated
  against the closed error vocabulary above (`ERROR_CODES`) at the logging
  boundary rather than trusted: a snapshot's error strings arrive through
  `normalize_envelope`, which copies the VM CLI's `errors[]` entries
  unchanged, so anything unrecognized collapses to the single code
  `unrecognized`. The scheduled per-user path logs no exception text at all
  (the layer that raised keeps its own diagnostics), so no credential or
  payload can reach an operational line. The run summary is what
  distinguishes "no eligible users" from "reached everyone" from "ran out of
  budget" from "the eligibility query itself timed out".
- **Never spend tokens for status.** The two HTTP readers are plain
  authenticated GETs and the agy reader is a read-only `/usage` subprocess;
  neither runs a model turn, and neither can disturb concurrent
  agent turns. (The removed Anthropic reader ran an ephemeral
  session with no provider env vars the same way.)
- **Account scope.** Status is account-wide, and the Usage view presents
  exactly one deterministically selected representative per backend, preferring
  a fresh available row with usable windows, then stale usable data, then an
  unavailable row (so a dead-grant cell still renders), with ties broken by
  observation recency and stable identity fields.

### Realtime run rate

- **Window-derived, in y-agent.** `GET /api/usage/rate` and
  `y usage rate [--json]` return the same envelope, computed from the stored
  `model_usage_window` hour rows with no relay, credentials, or external call
  on the read path: `{rpm, tpm, requests, tokens, window_minutes,
  observed_at, last_synced_at}`. `requests` and `tokens` are the current local
  hour's summed hour rows across every source (`all_tokens` included); one
  writer owns each source, so the sum has no double count. `last_synced_at` is
  the newest contributing row's `synced_at`, or null when the hour has no row.
- **Elapsed minutes, floored.** `elapsed = max(1, minutes since the local hour
  start)` and `RPM = requests / elapsed`, `TPM = tokens / elapsed`. A read in
  the first minute does not divide by a fraction, so it cannot spike. An empty
  hour is an honest `0` / `idle`, never an error: a fetch failure is an HTTP
  error, and there is no `error` or `is_historical` field.
- **Why not a ledger sliding window.** Claude Code transcript rows land at turn
  closeout, so a five-minute `model_request_usage` window reads 0 during a long
  turn and loses older requests after closeout. Window rows refresh every five
  minutes and OpenRouter Analytics covers provider-side traffic during a turn,
  so the current-hour average stays visible throughout.
- **Presentation.** Live shows a dot plus `live` / `idle`, RPM and a compact
  TPM, with neutral loading/unavailable states and a title naming the current
  local hour, elapsed minutes and sync age. It polls every 60 seconds through
  the shared usage read; the header row is Live-only.

### Provider credential lifecycle

- **The vendor's own credential file is the single source of truth.**
  `~/.codex/auth.json` (openai) and `~/.grok/auth.json` (xai) are read directly
  and live. y-agent keeps **no credential store of its own** and has **no login
  command**: `y usage login` and `$Y_AGENT_HOME/.credentials/provider-usage.json`
  were built, shipped once, and then deliberately deleted.
- **The agy login is only ever the agy CLI's (todo 4461).** Unlike the two
  HTTP readers, `agy_usage_cli` never reads, copies, refreshes, or writes the
  Antigravity credential; it runs the CLI's own `/usage` subprocess and reads
  only stdout. There is no agy token handling in y-agent to keep in sync, and
  signing in is done by running `agy` on the VM.
- **No Anthropic subscription credential.** Subscription-limit refresh does
  not read Anthropic, does not scrape a CLI view, and does not store or
  refresh an Anthropic grant. Claude API spend is measured from transcripts.
- **Refresh writes back into the vendor's file.** When the access token has
  expired (60-second margin), y-agent refreshes it at that provider's OAuth
  endpoint and writes the rotated grant back into the same vendor file in its
  exact original shape, i.e. what the vendor CLI would have done itself. Both
  providers rotate `refresh_token` on use, so writing back is mandatory, not a
  convenience.
- **Write safety is the contract, not an implementation detail.** Every write
  takes an exclusive advisory lock on a sibling `.lock` file (never the
  credential file itself), re-reads the file under that lock (a concurrent
  refresh makes this one a no-op instead of racing it), writes through a
  same-directory temp file with `fsync` plus atomic `os.replace`, preserves the
  original mode, preserves every unrelated field, and **never writes unless a
  refresh has already succeeded**, so any failure path leaves the file
  byte-identical.
- **File shapes were live-verified, not inferred.** The Codex file nests the
  grant under `tokens` and carries no expiry field, so the access token's own
  JWT `exp` claim is the expiry; the Grok file nests its record under a dynamic
  `"{issuer}::{client_id}"` key that must be discovered generically rather than
  hardcoded, and the rotated grant is written back under that same key.
- **Why the original design died (do not re-derive it).** The first design had
  y-agent hold its **own copy** of each grant, imported from the vendor CLI.
  Live evidence killed it: OpenAI revokes prior sessions account-wide on a new
  `codex login`, so the copied grant came back with a real
  `401 refresh_token_invalidated` and would have done so after every future
  `codex login`. xAI tolerates concurrent grants; OpenAI does not. Reading
  through removes the second grant entirely, so there is nothing left for a
  vendor login to invalidate and no per-provider login ordering to get right.
- **A read-only variant is rejected too, on separate evidence.** Reading the vendor's
  already-refreshed access token and never refreshing it goes dark whenever
  that token expires between the user's own CLI sessions, which makes a
  60-second-polled panel depend on unrelated CLI habits. And since both
  providers rotate the refresh token on use, refreshing *without* writing back
  is precisely what killed the live `codex` login during this work.
- **Re-auth is always a vendor action.** `codex login` or `grok login`, or
  running `agy` on the VM and signing in, which is exactly what the
  `reauth_required` cell names. The CLI cannot distinguish a missing agy login
  from an expired one, so that cell's copy says "expired or is missing" and
  names the action.
  `y usage credentials` reports each provider's state (`active` /
  `reauth_required` / `not_logged_in`) by exercising the real refresh path, and
  never prints token material.
- **Calibration, recorded because it cost real time.** Much of the original
  design was reverse-engineered from CRS source and strings grepped out of
  shipped vendor binaries. Of the five such wire shapes later checked against a
  live response, **five were wrong**: the Grok credential file's nesting, the
  Codex usage response, the xAI billing response, the `/usage` overlay labels,
  and OpenAI's `invalid_grant` error shape (flat for xAI, nested for OpenAI).
  Treat any undocumented vendor shape as a hypothesis until a live response
  confirms it, and write parsers that fail loudly (null / `parse_failed`)
  rather than silently mis-parsing.

### Usage API

- **Raw-grain passthrough.** The model-daily endpoint returns a bare list of
  per-(model, day) row dicts filtered by source (default: every source, so
  `openrouter`, `deepseek`, `agy`, `inline` and imported `relay` rows all
  appear), time range, and limit, with internal integer
  ids stripped. `model-hourly`, `daily-totals`, and the sync endpoint share
  that default; any single `source` value narrows to that adapter's rows.
  Multi-day aggregation is the
  client's job by design: daily rows are tiny, and the finance views'
  server-side aggregation exists only because finance history is expensive to
  derive, which usage is not.
- **Shared time grammar, server-side.** The finance time parser was extracted
  into a neutral shared module (aliases plus range parsing over the Fava date
  grammar) and both subsystems import it; the usage view's earlier client-side
  parser subset was deleted. A `time` query parameter is authoritative when
  present; the parser's exclusive end boundary is converted to the repository's
  inclusive filter by subtracting one day. `today` is aliased to `day` for
  compatibility with persisted UI state. Explicit from/to date parameters
  remain as a fallback; with no range at all, both default to local today.
  Relative tokens (`day`/`today`, `week`, `month`, `ytd`/`mtd`/`qtd`/`wtd`, and
  `day-N` ranges) always resolve against `Y_AGENT_TIMEZONE`, never the process
  timezone, unless a caller supplies an explicit `tz` override.
  `storage/service/time_range.py` owns the parser and passes the date from
  `storage/util.py`'s `local_today(tz)` explicitly, using the same configured
  timezone as write-path day stamping without rebinding module globals.
  The grammar preserves the former Fava 1.30.12 behavior, including ISO weeks,
  quarters, December-31 fiscal years, exclusive end bounds, unrecognized inputs
  returning null bounds, and invalid literal dates raising `ValueError`.
  Shared storage/API parsing does not import or depend on Fava. The CLI alone
  pins Fava below 1.31 for the finance module's separate beancount parser until
  that consumer migrates. A fresh CLI installation must not depend on Fava's
  removed internal `parse_date` for startup or shared time filters.
- **Heatmap totals endpoint.** A separate daily-totals endpoint returns
  per-day sums (tokens, cost, requests) across all models over the heatmap
  window: a given calendar year, or the month-aligned past 12 months (the
  first of the month 11 months back through today). This decoupling exists so
  the heatmap always renders its full window regardless of the Live filter.
  It sums every source by default, so agy days contribute tokens and requests
  (agy has no dollar cost). An empty Over-time model query still paints from this endpoint. A non-empty
  query does not: the client reads model-daily for the same window and sums
  only the matching models (story 66e). The endpoint itself stays an all-model
  total.
- **Resolved window labels (todo 3580).** `GET /api/usage/range` is an additive
  superset of `{from_date, to_date}`: it also returns `input` and `recognized`
  from host `describe_time_range`. A malformed literal date (`2026-13-45`) that
  used to 500 is now 200 with `recognized=false` and null bounds. The Usage
  filter label reads this payload; the heatmap card has its own label from
  `heatmapWindowBounds`, because that window ignores the grammar except for a
  bare year. Zone attribution stays tooltip-only next to the existing
  `displayTz` chip. The todo 3346 browser-zone contract is unchanged: relative
  tokens still resolve in the browser timezone the client sends as `tz`.
- **Generous default limit.** The default row limit is high (100k) so wide
  ranges never truncate; per-model daily rows are small enough that this is
  safe.
- **Latest limit status.** A provider-neutral, authenticated endpoint
  (`GET /api/usage/limits[?refresh=true]`) reads the persisted latest snapshot.
  The VM CLI read happens only on the 30-minute sweep and on `?refresh=true`.
  The response normalizes each provider entry (used/remaining percent,
  absolute reset time, observation time, availability, freshness) and selects
  one deterministic best candidate per backend. A single reader's failure is
  isolated into a per-origin error list rather than failing the whole read.
  Responses omit internal integer ids and never fabricate a current value after
  a failed read: missing or malformed data stays null and visibly unavailable.
- **Reset times come from the provider payload.** Codex, Grok, and agy supply
  `reset_at` on the window. The old Claude overlay text parser is gone
  (todo 4138). An unparseable reset stays null; so does agy's epoch
  placeholder, which means "no reset".
- **Limit-window history (todo 3717).** `GET /api/usage/limit-history` and
  `y usage limit-history` return the same bounded read: every local hour in
  an inclusive range of at most 31 days, up to the current hour, including
  hours with no evidence, plus that hour's provider token, request, and cost
  sums from `model_usage_window` (`grain='hour'`). An optional `backend` narrows the entries
  only. Attempt counts and the spend sums stay for the whole hour, so a
  filtered read still shows whether the hour was probed and what it cost.
  A wider range, a reversed range, an
  unbounded `time` token, or a range holding more than 60,000 observations or
  60,000 attempts is a 422 / CLI error (`range_too_large`), never a silently
  truncated payload. The spend side is joined in full too: the hourly
  listing defaults to 1,000 rows, so the history read counts first and asks
  for at least that many. `cost_basis` is returned with the cost, because
  that figure is the stored API-equivalent cost and not measured subscription
  spend. No internal integer id is returned. There is no web view.

### Web views

- **Placement.** Usage lives on the bot page as a second view next to the bot
  config table, since models and bots are adjacent concepts, with a Live |
  Over-time mode toggle inside it. Presentation is per model, never per bot:
  bot-to-model is a lossy many-to-one free-text match and per-bot rows would
  duplicate shared-model usage. The expanded bot detail card may show the
  matching model's usage, clearly labeled as model-level.
- **Limit status placement (todo 4152).** Subscription limits follows Account
  balances in Live, before Today by hour in the wide left column; Model share
  stays right. Narrow panels put Model share first, then balances and limits.
  Limits is not rendered or fetched for Over-time, which remains a
  historical-spend-only view. Subscription limits is one provider row in the
  same form as Account balances: GPT (Codex), Grok, and Gemini (agy) are equal
  cells on one line at a 640px section width and above, separated by vertical
  hairline dividers, and stack as hairline rows below it. Each cell keeps, in
  order, the provider name with its freshness dot and a right-aligned status
  that appears only as `limit reached` when any window is exhausted with its
  reset still ahead or `reset due` when a reset time has already passed. Each
  drawn window is one block: a muted `5 hours`, `1 week`, or `Billing period`
  label on the left with the right-aligned percent used, a 4px track, and a
  reset line reading a relative remaining time in days and hours (for example
  `resets in 2d 5h`) or `reset unavailable` when it is null or unparseable.
  The remaining time is recomputed only when the panel refreshes, so it never
  ticks, and the line's title keeps the absolute ISO timestamp. Codex and Grok
  each draw one window; Gemini (agy) draws `5 hours` then `1 week`. The dot is
  green when fresh, yellow when stale or awaiting re-login, and red when
  unavailable.
  Provider letter chips are removed. The fill is `base0` below 60%, yellow at
  60%, orange at 80%. `limit reached` appears only while the observation
  still predates the reset; once the reset time is in the past the cell reads
  `reset due` with an `awaiting refresh` hint instead, because the
  stored snapshot is older than the window it describes. The panel polls the
  persisted snapshot every 60 seconds, while the underlying read refreshes on
  the 30-minute sweep or a manual retry, so a `reset due` cell clears only
  after one of those reads. There is no Claude subscription row.
  A provider that reports no drawn window uses a dedicated "no windows reported"
  state rather than empty rows. A `reauth_required` provider stays the same
  cell with a muted `not reported` percent, no track and no reset, and a plain
  detail line under its window label: a yellow uppercase "Re-login needed"
  title above one sentence naming the vendor action to take. It is plain cell
  detail, not a nested warning card, and stays distinct from plain unavailable
  and from `vm_unreachable`. For agy that copy says the login "expired or is
  missing" and names running `agy` on the VM. Stale and error states stay
  inside the cell too: a stale provider keeps its last reading with a yellow
  dot and a `stale: last read failed` detail line; an unavailable provider
  shows a red dot, a muted `not reported` percent, an empty track,
  `reset unavailable`, and its friendly error line. Cells are classified from
  stable `backend`/`provider` identifiers, never from display text. Provider
  failures are isolated, the envelope's error list shows as a partial-read
  badge, and the limit refresh control is visually and behaviorally separate
  from the automatic spend sync (the spend view has no refresh button).
- **Live visual roles (todo 4152).** Follow D10–D15 in
  [Design Language](design-language.md): one canvas, hairline sections with 16px
  gaps and 12px top padding, `text-xs font-medium uppercase tracking-wide`
  section titles, 11px metadata, `text-xs` rows, `.y-field text-sm` input, and
  `text-base font-semibold tabular-nums` balance amounts plus a 20px center
  hero total over a 9px uppercase metric label on the donut.
  Config/usage/provider use underline tabs; Live/Over-time uses a quiet track
  switch. Run rate is a Live-only dot plus `live`, RPM and TPM, with neutral
  loading/unavailable states and the existing explanatory title. Date or
  resolved range and timezone share a metadata line beside it on wide panels
  and below controls on narrow panels. No decorative LIVE badge remains.
  Model share's quiet Tokens/Cost/Requests toggle sits in its section header
  and drives both the center hero and the strip. The 190px donut uses
  outer/inner radii 78/60; the hole holds only the active metric's range total,
  and a three-cell hairline strip directly beneath the ring shows the two
  inactive additive totals in fixed tokens / cost / requests order then the
  output-token-weighted Tok/s. The 11px legend wraps below that strip, which
  stays one row at the narrow panel width. Chart ticks remain 10px. Shared
  `modelColors()` order is
  blue, cyan, violet, magenta, orange, green, yellow, red for both donut and
  Over-time, with unchanged data and tooltips. Existing Solarized separation
  limitations remain; labels and the table supplement color identity.
- **Models table (todo 4152).** Keep the hand-rolled table and caller-owned
  sorting, five-row scroll, sticky header and total. Headers are 11px,
  keyboard-reachable with `aria-sort`; rows use `text-xs` and numeric columns
  align right with tabular figures. The section header names the active sort.
  Model / % / Tokens / Cost remain visible at every width; Requests / Sessions /
  Turns / Avg / Input / Output / Tok/s appear at 560px; Cache (cr/rd) / Cache
  Hit appear at 700px (container widths). Total cells mirror those reveals. This reuses
  `@y/design` table semantics without adopting its smaller default type scale.
  The shared quiet metric toggle also applies to Over-time, but todo 4146's
  `data-overtime-controls` row, Filter models placement and filtering behavior
  stay unchanged. Provider filtering, polling, limit retention and retry from
  todo 4138 and amounts-only balances from todo 4151 remain intact. The host
  shell, host CSS and other modules are not restyled.
- **Display timezone: ingestion stamps Shanghai, Over-time reads the browser
  zone (todo 3346, shipped).** Storage and the API keep stamping rows in the
  configured `Y_AGENT_TIMEZONE` (`Asia/Shanghai`) as story 8 requires; that is a
  write-path fact, not a display rule. On the client, Live "today by hour",
  the Over-time chart and table, the contribution card and the todo 3566 hourly
  grid all label and bucket in `browserTimeZone()`: hourly rows are reinterpreted
  as instants and re-bucketed into browser days (and browser hours), while a
  Shanghai date with no hourly coverage falls back to its daily row under its own
  label, so every date is sourced from exactly one grain and the boundary between
  the two carries a `mixed` marker. Range bounds for that re-bucketing are
  resolved server-side through `GET /api/usage/range?time=&tz=`, and the panel's
  zone label follows the browser zone; the stored-bucket zone is surfaced only on
  the Shanghai-labelled fallback days. For the user's own browser in Hangzhou
  both zones resolve to `Asia/Shanghai`, so the rule is visible only from another
  zone: it exists so one panel never mixes two calendars.
- **Metric selector.** One metric at a time (Tokens default, Cost, Requests),
  shared by the donut, heatmap, over-time chart, and tables' default sort.
  Tokens means total tokens including cache. Over-time escalates the same
  toggle to Tokens | Cost | Requests | Speed | Price (todos 4614, 4759).
  Speed is the former Tok/s option under its new label: same values, same
  measurement bases (58a-58e), with only the option text, card title and table
  heading changed, and only here; Live keeps its Tok/s column and strip label.
  Speed is a rate, not an additive metric: it does not
  drive the donut, heatmap, hourly strip or daily-averages strip. With it
  selected the over-time chart is one output-token-weighted mean per period
  (a single mean series, not a stack: no legend, no "Other" fold, and every
  model that reports a rate is listed in mean order), the table's period cells
  are weighted means, its last column is `Range mean` rather than `Range Σ`,
  untimed cells read `-`, and the contribution card and averages strip are
  hidden because a rate has no per-day contribution to chart. Price is the
  second non-additive option: one single-series chart of the blended
  tokens-per-dollar weighted total over all priced rows (or the query's
  matches), with a non-persisted `@100` toggle that overlays a dashed
  speed-normalized @100 line on the same population, and with the same
  no-stack, no-legend, no-fold, `Range mean` and hidden-averages treatment
  (58g-58l). Live keeps the
  additive three options; a Speed or Price selection made in Over-time renders
  Live as Tokens. Live never uses either rate to drive the donut: its Model
  share strip shows the weighted Tok/s beside the two inactive totals, and the
  table has its own Tok/s column (the weighted-mean Total cell).
- **Top-N convention: two folds that coexist.** The *series* fold is top seven
  models by the selected metric over the range, descending, remainder into
  "Other". The donut and the Live table always use it. The over-time stack
  and the over-time table use it while the model query is empty, so those
  chart and table totals reconcile on that fold. A non-empty query leaves the
  fold for Over-time only: that chart and table then reconcile on the matched
  set instead (story 66e). The Live surfaces do not. The over-time **legend**
  applies a second, coarser top-five-plus-Other fold *on top of* that same
  seven-element array. Both conventions are live and neither replaces the other, because they
  answer different questions: seven segments is the amount of detail a chart can
  carry before the tail is noise, while a legend is a scannable index and a row
  of click targets, and five entries plus Other stay readable in one wrapped row
  inside a narrow resizable panel where eight would crowd or wrap awkwardly. The
  legend fold is *derived from* the series fold (it takes the first five named
  models of the existing rank order rather than re-deriving totals), so legend
  order can never disagree with stack order, and an unfiltered stack renders
  exactly as it did before the legend existed. The cost of the second fold is
  that the two "Other" buckets do not denote the same set, which is deliberate
  and covered in the next two bullets.
- **Over-time legend and click-to-filter.** A legend row sits under the chart,
  one button per legend entry, dot swatch plus model name, styled like the Live
  donut's dot-legend so the two panels read as one system. Swatch color comes
  from the same rank-to-palette formula the tooltip already uses, so swatch,
  bar, and tooltip colors always agree. The one exception is the legend's own
  "Other" entry, whose swatch is pinned to the neutral color unconditionally
  (see the next-but-one bullet). Clicking an entry filters the chart to that
  model and dims the others; clicking it again clears, and each entry carries a
  pressed state so the toggle is exposed to assistive technology rather than
  conveyed by dimming alone. While filtered, the stacked bars are replaced by a
  single-series bar of that model's per-period values and the caption under the
  chart names the filtered model and the way to clear it; for the "Other" case
  the caption additionally spells out the bucket's scope ("all models outside
  the top 5"), since that is the one filter whose total matches no table row.
  The filter is view state only: it clears itself
  when the model leaves the top five (metric switch) and survives a granularity
  change, since the legend depends on the range, not the bucketing.
- **The legend's "Other" partitions the period; the chart's "Other" is the
  tail.** The legend's Other reads per-period values straight from the raw
  per-period data (every model, no fold) rather than from the chart's folded
  rows, so the six legend entries sum to 100% of every period. That makes a
  filtered Other bar total intentionally match **no** row of the table below:
  the table's Other row is ranks eight and beyond, while the legend's Other is
  ranks six and beyond. The alternative (legend Other = chart Other) was
  rejected because it would leave ranks six and seven represented by no legend
  entry at all, i.e. a legend that silently omits two of the models it is
  drawing. A legend that adds up is worth more than one that is arithmetically
  interchangeable with a table row.
- **The legend "Other" swatch is neutral in every dataset.** Because the two
  Other buckets denote different sets, giving the legend's Other the chart's
  Other color (which the shared rank-to-palette formula would do once more than
  seven models exist) would imply a one-to-one mapping to a single stack segment
  that does not hold, and would flip the same entry between two colors depending
  on how many models the range happens to contain. The swatch is therefore
  pinned to the neutral color unconditionally. The shared color function itself
  is deliberately left alone, so the filtered bar and the tooltip keep the color
  semantics they had; only the legend swatch differs.
- **A legend click does not filter the table.** The legend click is scoped to
  the chart. While it is the only active narrowing, the per-model-by-period
  table still shows every model of the current query (every model, when the
  query is empty). This is what the original chart-filter todo asked for, and
  it keeps a legend click a reading aid. The Filter models query is a different
  control and does narrow the table, the averages, and the heatmap or hourly
  grid together (story 66e). Extending the legend click itself to those
  surfaces stays out of scope until asked for.
- **Donut presentation** follows the dashboard distribution chart the user
  prefers:
  no on-slice labels, a bottom dot-legend (wrapped a few items per centered
  row, sorted by share descending to match slice order), hover tooltip with
  model, value, and percent. The center hole holds one hero number, the active
  metric's range total over its metric label, as an HTML overlay pinned to the
  chart center (a chart-library center label drifts when the legend reserves
  space). A three-cell hairline strip directly beneath the ring carries the
  two inactive additive totals, in fixed tokens / cost / requests order, then
  the output-token-weighted Tok/s (`-` when no source row is timed, with a
  title restating the weighted mean). Switching the metric swaps the hero and
  the two inactive strip cells; Tok/s stays put. The slice tooltip keeps its
  per-model weighted Tok/s line. Explicit stacking order keeps the tooltip
  above the hero overlay. Solarized palette throughout, not the
  dashboard's raw hex palette: the adopted element is the layout, not the colors.
- **Live table.** Percent column relative to the active numeric sort column's
  total; metric-first column order; sticky header and sticky Total row over an
  internal scroll area sized to about five data rows; progressive column
  reveal driven by container (panel) width, not viewport width. The activity
  columns follow Requests as compact `Sessions`, `Turns`, and `Avg requests`
  headers with reduced horizontal padding so Cache Hit remains readable. They
  carry no partial-coverage asterisks. Loading, unavailable, and partial states
  appear in the shared tooltip and in a status line only while one of those
  states applies; there is no permanent total-scope caption. The Tok/s column
  (wide reveal tier, after Output) shows the row's stored rate, marks
  `openrouter` rows `p50`, and reads `-` when the source has no timed value; its
  header tooltip states both measurement bases. The Tok/s Total cell is the
  output-token-weighted mean over the rows that report a rate, never a sum, and
  the `%` column falls back to each model's share of total tokens while Tok/s is
  the active sort column because a rate has no summable denominator.
- **Cache-hit share is a first-class column.** The one number that makes
  bridged-model caching diagnosable (`cache_read / all_tokens`, already on
  every row) is rendered as a per-model percentage alongside the tokens/cost
  columns. Because cache hit is already a percentage, sorting by it excludes
  the separate share-of-active-column `%` calculation used by the other numeric
  metrics; the `%` column then falls back to each model's share of total tokens,
  exactly as it does when sorting by Model. A bridged model like `gpt-5.6-sol`
  reads ~2% while a native `claude-opus-5` reads ~94%, so the gap is visible
  without manual arithmetic. The percentage is derived client-side from the two
  ingested counters; nothing new is stored.
- **Estimated cost is not presented as billed spend.** A row whose
  `cost_basis` is `estimated` (a catalog list-price calculation for a measured
  request) shows its dollar figure with an `est.` marker or muted styling, not
  as an amount implying money was charged. `real` marks a provider-measured
  figure (OpenRouter Analytics). A multi-day model row takes `unknown` when any
  contributing window row is unknown, `estimated` when every contribution is an
  estimate, else `real`. Imported `admin_backfill` rows keep the label the
  migration gave them, so history is never relabelled as a live measurement.
- **Unknown cost is not zero cost (todo 4463).** A `source='agy'` row has no
  per-token price, so its Cost cell renders `-` (never `$0.00`), it is
  excluded from dollar totals and cost charts, and a window whose rows include
  any unknown-basis row is labelled unknown rather than presented as a spend
  figure. Its Cache (cr/rd) cell renders the write side as `(n/a)` because agy
  reports no cache-write counter; Tokens, Requests, Sessions and Turns remain
  real observed values.
- **Heatmap.** GitHub contribution semantics: week columns left to right,
  Monday to Sunday top to bottom, month labels on the column containing each
  month's first day, Mon/Wed/Fri gutter labels, hover tooltip with date and
  exact metric value. The sequential Solarized-green scale (todo 3571) bins
  each rendered card independently: nice-rounded quintiles of that window's
  non-empty cells, every legend swatch occupied, no share-of-window-max
  renormalization, no absolute 100M / $100 / 1,000 steps and no above-ceiling
  ramp. The legend is mandatory because colors are only comparable within the
  card: `0`, one `<=b` swatch per kept bound, an open `>b_last` swatch, a quiet
  `max` readout, and visible copy that the scale is relative to this window.
  Endpoints remain Roy's two greens (`#7bd992` / `#126329`); mode still picks
  the gradient direction; the todo-2980 zero gray is unchanged. Fewer than four
  interior bounds is a normal outcome when the data lacks contrast. The grid
  scales to the panel width (never scrolls horizontally; scales up to a cap on
  wide panels) with the wrapper height set explicitly since CSS transforms do
  not shrink layout boxes. The Daily tokens widget belongs in the Over-time
  tab, alongside the stacked chart and period table; it is absent from Live
  and is replaced by the hourly grid at `H`.
- **Over-time.** Client-side bucketing of the fetched daily rows into daily /
  weekly (Monday-start) / monthly periods; stacked chart plus a
  model-by-period table with a range-sum column and a totals row; the table
  opens scrolled to the most recent columns and re-applies that scroll on
  metric switch; monthly period headers show the full year. Chart helpers
  (palette, period labels, tooltip) are small local copies rather than a
  refactor of the finance viewer; extracting a shared chart library is an
  acknowledged follow-up.
- **Over-time averages (todo 3571).** A compact strip inside the existing
  Over-time chart card, between the title row and the stacked chart: Avg daily,
  Avg weekly (x7), Avg monthly (x30.44). Daily is `total / recordedDays` for
  the selected metric. An empty query sums all models. A non-empty query sums
  only the matched models over those same recorded days, so a query that
  matches nothing reads 0 without shrinking the recorded-day count (story
  66e). Weekly and monthly are that same rate times 7 and 30.4375 (`365.25 / 12`,
  an adopted convention). They are
  normalized estimates, not observed calendar-week or calendar-month means, and
  the multiplier is disclosed for every window. `recordedDays` is distinct
  `usage_date` values in the already range-clipped rows after two
  evidence-based exclusions: the browser-tz current date, and any date holding
  a server `partial` hourly row. Dates without rows are unknown, never scored
  as zero; when the remaining recorded dates do not fill their own calendar
  span the caption shows the gap count. Zone-offset mismatch is not treated as
  truncation. The visible caption always carries `mean per recorded day`, the
  recorded-day count, the span, `recorded days may be partial`, `ingestion
  coverage unknown`, and either `all models` (empty query) or `Filtered to
  models matching "<q>"` (active query); `today excluded` / `partial dates
  excluded` and the gap count appear only when true. A unit longer than the
  recorded span is prefixed `~`. Zero recorded days render `-` with `needs one
  recorded day`. The chart legend click does not apply. The model query does.
  D / W / M print the
  same numbers on one `requestedTime`; H must not, because it caps the charted
  window at seven days intersected with the requested range and has no daily
  fallback.
- **State persistence.** View toggle, mode, granularity, and the two
  independent time inputs (Live and Over-time) persist in local storage under
  stable keys; renames keep old key strings so persisted values survive.
- **Formatting.** Tokens compact to one decimal K / M / B above a thousand;
  cost as dollars with two decimals; requests as locale-formatted integers;
  tabular numerals everywhere.

### Chat session and answered-turn activity (todo 3569)

- **Two sources stay explicit.** Sessions and Turns come from persisted y-agent
  chat messages. The usage table's Requests count comes from the request
  ledger, one row per measured request, and can include many model calls inside
  one answered turn, retries, internal calls, and traffic with no y-agent chat
  attribution. `Avg requests` is therefore a descriptive model/period
  aggregate ratio (`Requests / attributed Turns`), not exact
  matched API requests for an individual prompt.
- **Activity output clock and ratio boundary.** A session is one distinct chat
  with at least one attributed assistant message from the model in the selected
  local-date period. A pending prompt group opens on the first user message
  after the previous attributed answer and stays open across later user
  messages, tool results, and unattributed assistant messages; the first later
  attributed assistant response closes it and assigns one turn to that
  response's local date and model. A steer that receives its own attributed
  output opens another turn. A trailing unanswered prompt does not count yet.
  Sessions and Turns use the assistant output clock and host `Y_AGENT_TIMEZONE`
  buckets. In the default live-today view, Requests can be rebuilt from
  browser-timezone hourly rows, so
  the two sides of `Avg requests` use identical day boundaries only when the
  browser timezone equals `Y_AGENT_TIMEZONE` (the normal configured case).
- **Multi-model and zero-turn facts are intentional.** A re-botted chat counts
  once in every model row where it produced output, while the Total row counts
  distinct chats across all models, so row sessions need not sum to the total.
  A model that continues producing output on a later date without a new prompt
  contributes a session with zero turns on that date.
- **Attribution is explicit.** Empty model ids and Claude Code's `<synthetic>`
  placeholder are skipped and do not close a pending prompt group. A model id
  is stored as the adapter observed it; already-suffixed ids and every other id
  pass through unchanged, with no generic suffix rule. Delivery is this
  y-agent host, not the bot module.
  Models with no attributed y-agent output correctly read as
  zero sessions and zero Turns, with `Avg requests` unavailable (`-`) because
  its denominator is zero. If the activity request itself is unavailable, all
  three activity cells render `-` rather than fabricated zeros.
- **Persisted fact and aggregation contract.** Host-owned
  `chat_model_activity` stores
  `(user_id, chat_id, usage_date, usage_hour, model, turns, requests)` with one
  unique row per `(user_id, chat_id, usage_date, usage_hour, model)` (todo
  4483). `turns` counts answered prompt groups and `requests` counts attributed
  assistant messages; both use the host `Y_AGENT_TIMEZONE` date and wall-clock
  hour. Recompute replaces one chat's derived facts in
  one transaction; each incremental pass replaces every changed chat, sweeps
  deleted-chat orphans, and advances its chat-update watermark atomically, with
  an overlap on the next pass. The five-minute `sync_model_usage` worker and
  `POST /api/usage/sync` both run that pass for the caller, before the usage
  pull so the agy aggregate reads fresh request counts. The web envelope
  adds `activity` with the activity result. An activity failure stays isolated:
  usage results are still returned and `activity` is `{status: error, rows: 0}`.
  `GET /api/usage/model-activity?time=&tz=` uses
  the same optionally unbounded date-window handling as `model-daily` and
  returns `{from_date, to_date, coverage_from, models, total}`, each model and
  the total carrying `sessions`, `turns` and `requests`. The UI computes
  row `Avg requests` as that usage row's Requests divided by its attributed
  Turns. The Total cell is the ratio of totals, total Requests divided by the
  endpoint's all-model Turns, never a mean of row ratios. Because the Live table
  is usage-row anchored, endpoint Turns from activity-only models can contribute
  to the Total denominator without creating a visible model row; this and the
  cross-source scope are disclosed in the shared header tooltip.
- **Coverage is declared, never inferred from the oldest incidental fact.** A
  fresh install records incremental activity but returns `coverage_from: null`
  until `y usage backfill-activity --days N` explicitly establishes a historical
  lower bound. A bounded requested window starting before non-null
  `coverage_from` is partial and the UI marks the three columns accordingly.
  An unbounded response preserves null bounds and still exposes
  `coverage_from`; it does not pretend the facts predate that declared bound.
  The migration and historical backfill are maintainer-run actions, never
  automatic deployment mutations.

### Per-request transcript usage (todo 3729)

- **What a trace counts.** `sessions` is the number of chats on the trace.
  `transcripts` is the number of distinct Claude Code session ids among the
  uploaded rows. For Claude Code, `requests` counts those rows, and the block
  also reports their summed locally derived `duration_ms` when one exists
  (todo 4577). For an agy chat
  it counts attributed assistant messages from `chat_model_activity` and the
  chat is labelled `usage_granularity='assistant_message'` (todo 4483), so its
  requests are never below its turns; an agy chat with activity but no launch
  row is still collected with zero token counters. Other non-Claude chats with
  worker rows keep turn-granularity row counts. `turns` comes from
  `chat_model_activity` and `inbound` counts user-role messages in the chat
  body. The two are different facts: a turn is an answered prompt group, an
  inbound message is one user message.
- **Request duration (todo 4577).** When the transcript exposes it, a request
  row carries `duration_ms`, locally derived from the transcript record gap
  between the CLI's own `api-request` marker and that request's last assistant
  block. This is a local estimate of
  queue plus generation time, not a provider measurement; TTFT is not
  separable and stays NULL. The upload adds only this bounded scalar; message
  text and paths never leave the VM. The derivation rule is documented here
  rather than as a stored provenance column. Deliberately **not** stored:
  failed attempts (a transcript `isApiErrorMessage` record has no usage to
  record), the bot name or tier (mutable routing labels still joinable through
  `chat_id`), and the reasoning effort already recorded per request as
  `chat_request_usage.applied_effort`.
- **Attribution and privacy.** The source is the transcript JSONL on the VM.
  A request is uploaded only when the server can positively attribute it to one
  of the owner's `claude_code` chats: a dispatch prefix whose chat and trace
  match, or, for requests before the first prefix, the owner's chat whose
  `external_id` is that session. Everything else stays on the VM. The resolve
  call sends ids only, and the upload sends ids and counters, never message
  text or file paths. Personal interactive sessions therefore never leave the
  machine. Todo 3844 widens this, for context analysis only, to relative
  labels, digests and sizes; see Session context analysis below. Subagent transcripts are not uploaded; they are counted as
  unsupported.
- **Provider cost overlay (todo 4587).** The trace usage read asks OpenRouter
  Analytics once for all of the trace's chat ids, grouped by
  `session_id`/`model`, over `[earliest chat - 5 minutes, now]`. A chat whose
  launch sent `x-session-id: <chat_id>` (todo 4585) therefore gets the
  provider's own request count, four token counters and real USD
  `total_usage`; transcript counters are not replaced. Each covered chat
  carries a `provider` block with that chat's measured cost and a `coverage`
  pair (`provider_requests` / `transcript_requests`); the envelope `cost`
  reports `status` `provider` when every chat is covered, `partial` when some
  are (an official-DeepSeek or pre-header chat has no provider rows), or
  `unavailable` with a reason. A missing management key, transport or parse
  error, zero rows, an invalid window, or a trace window wider than the
  provider's 31-day session limit all fail open to the transcript-only
  payload; nothing is written. Provider analytics counters are used for the
  cost figure, never `/generation` tokens, which do not match the response
  counters. The figure is real provider spend, not a catalog estimate.
- **The transcript cost gap remains the fallback.** No validated per-request
  price is ingested from the transcript, so the reason
  `no_recorded_per_request_cost` stays when no provider data exists. There is
  no price table and no estimate. (Newer CLI transcripts do carry cumulative
  `cost-state` estimates; they are not per-request charged dollars and are not
  ingested. See todo 3844.)
- **Ledger divergence.** These rows count Claude Code requests observed in a
  transcript. The usage window's totals are global, billed, and
  include traffic with no y-agent chat. The two are expected to differ and are
  not reconciled here.
- **Completeness is unknown.** A scan covers only the transcript files present
  on the VM at that moment. `historical_completeness` is always `unknown`; the
  report shows scan freshness and the counts of what the scan could not
  attribute instead of inferring coverage.
- **What a scan record discloses.** `y usage ingest-transcripts` keeps a
  per-file checkpoint (size, mtime, what the file still owes) under
  `~/.y-agent/usage-transcripts/`, keyed by API base and owner. Any change in
  size or mtime reopens a settled file. The disclosure counters in a run record
  are the sum over every transcript still on disk, scanned in that run or
  skipped because it is settled or backing off, so a quiet run never turns an
  earlier loss into a clean zero. A file with no validated segment is
  `files_unmatched`, not unattributed requests. The 24h cutoff after mtime
  settles only unmatched or partly unattributed files; a file with rejected
  rows or identity conflicts is retried with backoff and stays disclosed.
  Backoff is 1h doubling (capped at 32h) and counts only consecutive unsettled
  attempts on the same file version, so clean scans of a growing transcript
  never lengthen the first retry. A failed resolve or upload keeps every fact
  it could not remeasure (earlier rejections and conflicts, and on a failed
  resolve the unmatched / unattributed counts); a later successful scan
  replaces them.
  `--dry-run` resolves ids, uploads nothing and writes no checkpoint.
- **Read surface.** `GET /api/trace/usage?trace_id=` returns the totals, per
  model, per chat, the collection state and the provider cost overlay
  (todo 4587). `y todo usage` renders it, showing the summed derived duration
  when the trace has one, `cost: $... (real, N/M chats)` when OpenRouter
  covered chats, and a per-chat provider line with requests, counters, cost and
  transcript coverage. When the overlay is unavailable the cost line names the
  fallback reason. Per chat it shows the chat's current skill, bot and tier,
  which describe the chat's configuration now, alongside the historical
  request and token facts.

### Session context analysis (todo 3844)

Plan and audit: `pages/plan-3844-session-context.md`. Roy accepted all five
recommendations of that plan's open set on 2026-10-11; they are recorded here
as decisions.

- **Approximate MVP, no proxy.** Source is the native transcript the existing
  ingest already reads, not a wire proxy or relay change. The analysis
  reconstructs context composition from transcript evidence (prompt snapshots,
  instruction-file attachments, skill listing, tool use / result pairs,
  deferred-tool records, parent links) and states the unknown remainder.
  Wire-exact token attribution is not promised.
- **Placement.** First delivery: a Context view in the chat module's chat
  detail, `y chat context <chat_id> [--json]`, and trace participant links
  into it, all reading one owner-bound host API. Bot Usage session ranking
  and comparison come later and link to the same Chat Context instead of
  duplicating it. Monitor is unchanged.
- **Footer entry (round 2).** As a user inspecting the current chat's context
  usage, I can click or tap its footer percentage badge to open that chat's
  Context analysis directly. Mouse hover retains the usage tooltip with
  "Click for context analysis" guidance; click no longer pins the tooltip.
  Without a selected chat, no badge is shown.
- **Ownership.** Raw transcript parsing stays on the VM inside the existing
  transcript ingest path. Bounded request / category / contributor aggregates
  live in host-owned storage next to `chat_request_usage`, read through the
  usual entity, repository, service and controller layers. Modules consume
  them through owner-bound host reads; no module owns the tables. Migrations
  are maintainer-applied SQL only.
- **Privacy (explicit widening of the todo 3729 rule).** The 3729 upload sends
  ids and counters only. This feature additionally allows, for attributed
  y-agent chats only: owner-only relative source labels (rules file, skill,
  reference, tool name, relative file path), local content digests, byte
  sizes, estimated token sizes and category / event metadata. Never uploaded:
  prompt, output, tool input or tool result bodies; credentials or secret
  values; absolute home paths. The ingest rejects unrecognised fields rather
  than storing them, so a field cannot smuggle raw text. Context detail is
  owner-only and is never exposed on public trace or chat shares.
- **Retention.** Detailed per-request and per-contributor rows are kept 30
  days; per-chat session totals are kept longer, with the same lifetime as
  `chat_request_usage`.
- **Freshness.** Each Claude Code run's normal closeout (completed or
  interrupted), after Telegram delivery and post hooks where applicable,
  launches a best-effort detached session-scoped ingest on the VM without
  waking EC2. The unchanged hourly ingest is the backstop for missed triggers
  and error/continuation paths. Scoped runs preserve other checkpoints and do
  not advance global full-scan freshness; all scans serialize checkpoint
  load/scan/save with a bounded file lock. Ordinary reads use stored rows only
  and never scan files, SSH or wake EC2. No during-run streaming. Backfill is an
  explicit, bounded command over transcripts still retained on the VM;
  `historical_completeness` stays `unknown`. Native subagent transcripts and
  personal non-y-agent sessions are excluded from the MVP, as in todo 3729.
- **Versioning.** Each stored request analysis carries an analysis version.
  Re-analysis under a newer version replaces that request's analysis rows as
  a unit; it never max-merges category estimates the way 3729 merges
  counters. Transcript checkpoints record the analyzer version so a parser
  upgrade can reopen settled files on an explicit backfill. Per-chat state is
  one of `none`, `pending`, `analyzed`, `partial` or `unsupported`.
- **Units are not interchangeable.** Provider billing tokens (U uncached
  input, W cache creation, R cache read, O output), estimated category token
  sizes, emitted transcript bytes, active context occupancy and session
  cumulative input are distinct quantities with their own unit, source and
  confidence. NULL is not zero. Prompt size is P = U + W + R only when all
  three are known.
- **Category contract.** Categories are mutually exclusive by precedence:
  rules / memory, skills and references, file and other tool results, then
  generic results. System prompt comes from the prompt snapshot active at the
  request (unknown when no snapshot exists; today's disk files are never
  reread as historical truth). Tool / MCP schemas count only what a snapshot
  or verified deferred-activation record shows was included; available,
  approved, deferred and included are different states, and the approved MCP
  catalog is never charged to every request. Skill listing is startup
  overhead, distinct from a loaded skill body. Tool results count the
  returned (possibly truncated) text, not the source file's size. Tool inputs
  are conversation history, not schema. Retained history is an age dimension
  on spans, not a second category. Multimodal, opaque reasoning and hidden
  formatting go to unknown overhead.
- **Contributors.** Each span keeps origin kind, introducing request, content
  digest, byte size, occurrence id and an optional safe label. Repeated
  insertions of the same content block id count once; actual repeated reads
  remain separate occurrences and feed the repeated-read suggestion.
- **Compaction.** Reported only from an explicit boundary record whose shape
  has been verified against fixtures. The marker is an event, the summary is
  content, and a boundary starts a new epoch whose earlier spans are not
  summed into later requests. Dropped spans without a marker are not
  compaction, and a y-agent session restart or handoff is a different event.
  Until the boundary shape is verified, post-boundary occupancy is shown as
  unknown.
- **Token estimates.** Category token sizes are estimates from a named,
  versioned counting method chosen before the token-share UI ships; a plain
  chars/4 heuristic must be labelled as such. No private text is sent to a
  token-count API.
- **Cache metric.** The new metric is input-only reuse R / P per request, and
  sum(R) / sum(P) over requests with all counters known, coverage disclosed.
  It is labelled distinctly from the existing Bot Usage cache-hit percentage,
  whose denominator includes output (see todo 3403); the old metric is not
  changed. Aggregate R cannot be attributed to a particular file.
- **Cost.** Observed counters only; cost is `unavailable`, as in 3729. Newer
  transcripts do carry cumulative CLI `cost-state` estimates, so the precise
  reason is that no validated per-request cost is ingested, not that the
  transcript records no cost at all. An estimated per-request cost in context
  analysis would need an effective-dated model price source and an explicit
  estimated label; the window's daily cost is never allocated pro rata to
  chats.
- **Suggestions.** Deterministic rules only: repeated identical read, large
  tool result, heavy startup rules or schemas, repeated prefix change. Worded
  as correlation, never as guaranteed savings or cache-miss causality. No
  composite efficiency score, no model-based judgement and no automatic
  trimming or rule editing.

## Testing Decisions

- **Idempotency is the storage contract to test:** a repeated `(source,
  request_id)` ledger ingest yields one row and never overwrites it, and
  re-running an adapter's window rewrite leaves the same
  `(user_id, grain, window_start, source, model)` rows.
- **Completeness and no-double-count are the adapter contracts:** each source
  has exactly one writer, the ledger rollup counts one request per ledger row,
  multiple rows of the same model/hour fold into one window row, and a failed
  adapter pull writes nothing and leaves its previous window untouched.
- **Hourly↔daily reconciliation:** within each source, per-model
  `SUM(hourly) == daily` on tokens and requests for a complete local day,
  because one adapter pass writes both grains from the same rows; imported
  `admin_backfill` rows are checked separately as a one-time copy.
- **Time grammar behavior is verified at the mapping level:** a table of
  representative inputs (bare year, month, quarter, specific date, explicit
  range, all/empty, day/today aliases) asserting the resolved inclusive date
  window, including the exclusive-to-inclusive end conversion. This caught the
  real off-by-one class once already.
- **Relative-token resolution is asserted under a process timezone
  deliberately different from the configured one.** The grammar table above
  runs with `TZ=UTC`, and the relative-token tests additionally pin
  `Y_AGENT_TIMEZONE` to zones on both sides of UTC (`Pacific/Kiritimati`,
  UTC+14, and `Etc/GMT+12`, UTC-12) so the assertion fails on any regression to
  process-local resolution at any hour of the day, not only during the
  reported 00:00-08:00 Asia/Shanghai bug window (todo 2953).
- **API responses are checked for the ID convention** (no internal integer
  ids) and for the default-today behavior when no range is supplied.
- **Provider mapping is contract-tested per reader** against captured live
  responses (not reverse-engineered shapes): Codex windows normalize by their
  own reported duration rather than array position, xAI's billing payload
  yields one `billing_period` window with the period end as its reset, the
  Anthropic pane parser is pinned by fixture, reset strings become absolute
  timestamps, optional extra windows never displace primary ones, and
  missing/malformed values become unavailable rather than 0%.
- **The CLI↔backend envelope is pinned from both sides:** the exact argv
  (`y usage limits --json`, plus `--refresh` only when requested) and timeout
  are asserted through a mocked command runner, and the normalizer is tested
  against envelopes in exactly the shape the CLI emits.
- **Degradation paths are driven end to end, not read off the diff:** a
  stopped instance answers `vm_unreachable` with no wake attempt (asserted by
  the command never being run); valid-JSON-wrong-shape yields an explicit
  `bad_payload` failure rather than an empty-looking success; a Grok-only row
  is available and fresh; malformed percentages normalize to null. (Pre-3226:
  a transient SSH/CLI failure degraded an available row straight to `stale`
  at write time; that per-row write-time degradation is superseded by the
  persisted snapshot's read-time freshness recompute below, which leaves a
  `reauth_required` row's actionable code intact the same way.)
- **Persisted snapshot: refresh, merge, lock, and startup contracts (todo
  3226) are asserted directly, not inferred from the API diff:** an ordinary
  read never resolves the VM, probes EC2 asleep-state, or runs the CLI
  (asserted by those calls raising if invoked); a failed attempt persists
  failure metadata (`last_attempt_status`, `last_attempt_error`) while
  leaving the previously persisted `providers` byte-identical; freshness is
  recomputed from `observed_at` at read time (a row inside the ten-minute
  read TTL reads fresh, the same row read again past it reads stale, with
  `observed_at` itself never restamped); `merge_providers` falls back to the
  previous row for a same-attempt read-failure code (`parse_failed` /
  `transport_error`) and, separately, for a backend missing from the new
  attempt entirely (there is nothing new to overwrite it with), while always
  overwriting for a durable state or a normal reading; a lock already held
  makes the sweep skip that user (asserted by the CLI never running) and
  makes a manual retry return the stored snapshot with `refresh_in_progress`
  instead of starting a second CLI run; the manual and scheduled paths are
  asserted to call the identical `refresh_and_persist_snapshot` function with
  only `force` differing; the CLI timeout stays the existing 30s bound; and a
  user with no successful refresh yet reads a bounded `snapshot_unavailable`
  envelope without any VM probe.
- **No quota gate (todo 4138).** A successful refresh does not read or write
  a bot's enabled bit. Codex, Grok, and agy rows survive normalize, merge, and
  read; `claude_code` rows and Claude-origin errors do not. History does not
  synthesize a missing Claude backend and does not write extra windows.
  Stored history rows are not deleted. Cadence stays 1800s and read freshness
  600s.
- **Credential write safety is tested on the file, not the code path:** a
  failed refresh leaves the vendor file byte-identical (hash before/after); a
  successful refresh preserves every unrelated field, the file mode, and Grok's
  dynamic nesting key; both the flat and the nested `invalid_grant` error
  shapes map to `reauth_required` without raising; a missing or empty file
  reads as `not_logged_in`.
- **Refresh cannot ride the poll:** every SWR key is swept to assert none
  carries `refresh`, the retry is asserted to be a single one-shot fetch of the
  `?refresh=true` URL that seeds the cache with revalidation suppressed, and
  the backend is asserted to skip its memo only when the flag is set.
- **Failure and freshness behavior is tested externally:** one reader can fail
  while the others succeed; a failed read retains the last successful snapshot
  as stale with an error code; several candidates resolve to one deterministic
  cell per backend while origin errors stay separate; an unavailable candidate
  is still returned so a dead-grant cell renders at all; no read launches a
  paid model turn solely to obtain status.
- **Raw codes never render as prose:** the UI is asserted not to emit an error
  code as a text node, and unmapped codes fall back to generic copy.
- **Frontend changes gate on typecheck, build, and unit tests.** The honest
  bar is "no new type errors versus HEAD", verified against a detached
  worktree of HEAD rather than asserted, because the project's baseline
  `tsc --noEmit` is not clean. Chart and table consistency is checked by
  construction (chart per-period totals equal table column totals because both
  derive from the same seven-plus-Other fold when the model query is empty, and
  from the same matched set when it is not).
- **Ratio metrics are checked on the fold, not on the chart.** Speed and Price
  are asserted through their pure per-period fold: a period's blended
  tokens-per-dollar is `Σ all_tokens / Σ cost` over every priced row (or the
  query's matches), and the `@100` value equals the raw value at exactly
  100 tok/s and scales with the measured speed, unknown-cost, free and
  missing-throughput rows produce a null cell rather than 0, the Price chart
  draws one weighted-total point per period and the `@100` toggle adds a dashed
  @100 series over the same population with no per-model series or top-five
  selection, and the card's short unit label, tooltip solid/dashed swatches
  and values, and `@100` button title match the toggle state with no caption
  prose. Chart and table agree by construction because both read the same
  fold.
- **The two folds are checked by their reconciliation contracts, not their
  internals:** the six legend entries' per-period values sum to that period's
  total (the legend partitions the period), a legend-Other filtered bar equals
  the period total minus the top five and is asserted to be *different* from the
  table's Other row whenever more than seven models exist, and the legend is
  asserted to carry no Other entry at all when five or fewer named models exist.
  Toggling a legend filter on and off is asserted to restore the original
  stack, and the table is asserted unchanged across both of those states. A
  non-empty model query is asserted to change the table, averages, and heatmap
  or hourly grid together, and an empty query is asserted to restore the
  unfiltered surfaces. The legend's Other swatch
  is asserted neutral on both sides of the seven-model boundary, the caption is
  asserted to state the Other bucket's scope while that filter is active, and
  the legend entries are asserted to expose their pressed state.
- **Account balances acceptance.** Fixture checks cover OpenRouter account
  remaining as total credits minus usage (never per-key allowance), DeepSeek
  CNY and USD rows without double-counting components, real zero, malformed
  payloads, missing keys with no network call, isolated provider failures,
  cache reuse and forced refresh, and stale fallback with the original
  observation time. Static UI checks assert balances precede limits in Live,
  with Model share first on narrow panels and the donut right on wide panels.
  API fixtures distinguish loading, not configured, error, stale and zero;
  amounts-only UI fixtures preserve real zero, separate currencies and
  placeholders without expecting freshness or retry controls. Layout fixtures
  cover D10–D15 roles, limit fills at 59/60/80%, full reset text, table reveals
  and mirrored totals, keyboard sorting and `aria-sort`. Host checks assert both
  optional NoEcho parameters, API-only environment mappings and both deploy
  paths, with no literal credentials in tracked files. Live provider/UI smoke
  checks require the matching host deployment and module publication first;
  a missing DeepSeek key permits not-configured acceptance but cannot verify
  its live response shape.
- **Tab-scoping visual checks** confirm that Live shows Subscription limits but
  not the Daily tokens widget, while Over-time shows the Daily tokens widget
  but never renders or requests Subscription limits.
- **Limit-status states** cover fresh, stale, never-observed, provider-error,
  re-auth-required, missing-reset-time, zero-windows-reported, and narrow-panel
  layouts across the three retained backends, with relative remaining-time
  reset labels checked against the absolute API timestamps. These are asserted
  in component
  tests and fixtures; screenshots are taken only on request, per the house
  policy that agent-driven UI runtime checks are opt-in.
- **Limit-window history (todo 3717).** Unit coverage, no database: an
  attempt failure writes no observation; a provider error with a null source
  time stays, with `freshness=unavailable` (only an `available` row can be
  `unknown`); an absent Grok is `missing` and
  inherits its origin error; a merged fallback row is never recorded; a UTC
  16:30 bucket lands on the next local midnight hour; freshness is
  fresh/stale/future/unknown against the collection time, and a source four
  minutes before the attempt is fresh; a reset inside an hour and a null reset are separate
  groups, and two distinct reset values are not merged; replaying one
  attempt id writes nothing and two attempts sharing a source time count as
  one distinct observation; empty hours are present with zero attempts; 32
  days, too many observations, and too many attempts all refuse; the spend
  join asks for more than the 1,000-row default and keeps the `x-ai` provider
  and its `cost_basis`; NaN and bool percents store NULL. The refresh hook
  records exactly one attempt for each outcome and records nothing when the
  lock is already held, and a raised history error still returns the
  snapshot. Codex `allowed=false` without `limit_reached` stores NULL.
  Owner isolation is asserted by the read asking the repository for that
  user only; the single-transaction idempotency is the `ON CONFLICT DO
  NOTHING` insert, which commits the attempt and its observations together
  and skips both on a replay.
- **Session context analysis (todo 3844).** Local-only sanitized transcript
  fixtures are written before the analyzer, covering both prompt-snapshot
  shapes and a verified compaction boundary. Analyzer: a repeated content
  block id counts once, an actual repeated read stays a separate occurrence,
  branch / resume / compaction exclude discarded spans, a missing snapshot
  yields unknown, malformed / truncated / sidechain records disclose the gap
  instead of fabricating a reconstruction. Storage: owner and trace isolation,
  NULL versus zero, upload replay idempotence, analysis-version replacement,
  bounds and rejections, and an unrecognised field cannot carry raw prompt
  text, a secret or an absolute path. API / CLI: CLI and API parity, stable
  request pagination, no-data versus unavailable, R / P excludes output,
  incomplete counters disable the ratio, reads never invoke the VM, public
  share routes expose no context detail. Web: unknown and estimated states stay
  visible, and repeated exposure is never labelled as billed savings; typecheck
  and build gate the module.
- **Post-deploy smoke:** trigger a sync, confirm rows appear for the current
  day and one ledger row exists after a real turn, then call the
  deployed limits endpoint and confirm Codex, Grok, and agy return with an empty
  error list and no Claude subscription row; cross-check the Grok number
  against the vendor's own billing view and the agy weekly percent against
  `agy -p "/usage"`, and confirm a direct-OpenRouter agent
  turn running concurrently is unaffected. `y claude` is not a command. The
  named `fable` bot's enabled bit is unchanged by the refresh.
- Prior art to mirror: the finance test suite's derived-view style and the
  finance price table's upsert tests.

## Out of Scope

- **Balance history, top-ups, alerts, currency conversion, per-key allowance
  display and a balance CLI.** Account balances is a current read-only Live
  surface, not another spend-ingestion or subscription-limit pipeline.
- **Per-key, per-account, or per-bot usage attribution.** Only the aggregate
  window is stored. The ledger carries `chat_id`, so trace-level attribution
  joins on it, but no per-key or per-account display is built.
- **Backends other than the supported adapters.** Claude Code transcripts,
  Codex, agy and dsh result turns, and the perplexity / openai / xai inline
  calls are the measured sources. Any other tool's internal accounting is not
  ingested; a new backend adds one write-through (or adapter) with its own
  `source` value.
- **History older than what the relay retained** (expired in Redis,
  unrecoverable) and the lifetime cumulative anchor (rejected design).
- **Server-side over-time aggregation** (revisit only if client payloads grow
  large) and a shared web chart-helper library extraction (follow-up).
- **Filtering the over-time table from the chart legend**, and multi-select
  legend filtering (only one model at a time, click again to clear). Both are
  deferred rather than rejected: the legend click is a chart-reading aid, and
  neither has been asked for. The Filter models query is a separate control
  and does narrow the table (story 66e). This exclusion is only the legend
  click.
- **Encrypting `bot_config.api_key` at rest.** The repo has no
  secret-encryption layer; bot configs already store plaintext provider keys,
  and adding one is a separate decision. There is no relay admin credential
  row any more.
- **A CLI listing/reporting surface** for spend rows (only sync and backfill
  commands exist; no consumer has asked for a terminal view). The limit-window
  side does have one, `y usage limits`, because the backend is built on it.
- **A lifetime usage anchor** (all-time cumulative sentinel row): rejected, as
  above, because it double counts against the additive series.
- **Active-hours analytics**, and any hourly grid beyond the seven-day `H`
  card. Todo 3165 excluded hour-of-day presentation outright; todo 3566
  superseded that exclusion for exactly one surface, the seven-day by 24-hour
  grid shown at `H` granularity. The year-window contribution heatmap stays
  daily, and hour-of-day aggregation (busiest hours across the window), longer
  hourly windows and per-bot / per-key hourly attribution remain excluded.
- **Hourly history older than what the provider retains** (unrecoverable) and
  Postgres-side hourly retention/pruning (row volume does not justify a policy
  yet).
- **Reconciling imported `admin_backfill` rows with live adapter rows.** The
  one-time relay copy keeps its own `basis` label so it is never presented as a
  live measurement; filling gaps it did not cover is not a goal.
- **Historical limit-window analytics, alerts, or forecasting.** The feature
  retains the latest successful snapshot for display; notification thresholds
  remain owned by specialized monitoring skills, and predicting exhaustion is
  not part of the bot page.
- **Combining providers' percentages into one quota.** Their subscription
  limits are provider-account-specific, and Grok's is a billing period rather
  than a rolling window; the three are displayed side by side, never summed,
  averaged, or treated as interchangeable capacity.
- **A y-agent-owned credential store or login command.** Deliberately deleted,
  not deferred (see the credential-lifecycle rationale). Also out: encryption
  at rest for the vendor credential files (already 0600 on a single-user box),
  and automating Anthropic's monthly re-authorization via a stored browser
  cookie.
- **Waking the VM to serve a status poll**, and rendering the xAI `extra` map
  (prepaid balance, on-demand cap/used) in the cell, which is carried as a
  contract field only.
- **A Grok rate-limit (429) badge.** The billing-period row is the better
  signal.

- **Context analysis beyond the MVP (todo 3844).** A wire proxy for exact
  attribution; during-run streaming analysis; native
  subagent transcripts and personal non-y-agent sessions; cost estimates in
  context analysis; a composite efficiency score or model-based scoring; automatic
  rule trimming, tool-output truncation changes or any other
  auto-optimization; public sharing of context detail; sending private text to
  a token-count API. The Bot Usage session ranking is deferred to a later
  delivery, not rejected. MCP input rendering (todo 3807) is a separate
  concern and not a deferred-schema telemetry source.

### Known follow-ups (recorded, not fixed here)

- **Refresh-window race.** y-agent holds its lock across the refresh network
  call, then `os.replace`s a snapshot taken before that call, so a `codex
  login` completing during the round trip can be overwritten. The fix is to
  re-read the on-disk `refresh_token` under the lock immediately before
  writing.
- **Missing byte-identity test for a transport exception out of the refresh
  function.** The failure path is covered for a rejected grant, not for a
  connection error raised mid-refresh.
- **`y usage credentials` raises an httpx traceback on a network blip** where
  it should print a status line like every other outcome.
- **The filtered chart's tooltip prints the same number twice** ("Total: X"
  then "<model>: X"), because with a single series the range total and the
  model's value are the same figure. Harmless and cosmetic; dropping the Total
  line while a filter is active is the fix.
- **Unresolved probe:** whether a cheap vendor command could make the vendor
  CLI refresh its own credential file, so y-agent would only ever read it and
  never write at all. That would retire the entire write-safety surface above.
