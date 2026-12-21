---
title: Life Data Check-in
type: prd
project: y-agent
feature: life-data-checkin
status: active
---

# Life Data Check-in

## Motivation

Roy wants life-data coverage (Food, Sleep, Exercise) to capture
consistently recorded periods. The original request (todo 4610) was a forced
check-in gate that blocks system use until unanswered items are answered. A
2026-12-14 follow-up narrowed the near-term ask to a follow-up loop: remind at
a fixed time, require an explicit answer, and keep asking while the answer is
missing.

The evaluation
(`assets/4610-checkin-gate/evaluation-4610-checkin-gate.md`) found that today's
`period-summary` check-in is fire-and-forget: it has no reply association, no
answered/unanswered state, never asks about life data, and coverage sits around
6-8%. Coverage compares recorded units against calendar-based expectations, so
honest days off (fasting, eating out) still count as missing. A hard
gate was deferred for the first phase: it can lock Roy out of his own system
and its value cannot be judged before real answer, skip and stop rates exist.
The follow-up layer is fail-open by construction, reuses the item and answer
definitions a later hard gate would need, and gathers the evidence for that
later decision.

Rejected alternatives: shipping the hard gate first (lock-out risk, better
decided from two weeks of follow-up data); a single reminder with no
escalation (cannot satisfy "keep asking until answered"); and changing
coverage expectations instead of prompting (improves the number without
building recording habits).

## Decisions

### Items and periods

- The published follow-up check-in asks only about Food for yesterday.
  Coverage statistics and the skip/coverage contract still include all three
  categories (Food, Sleep, Exercise), but Sleep and Exercise are outside the
  follow-up scope: Sleep is synced monthly from the Google Health Takeout
  export and is not asked, and Exercise is not asked for now. Calendar and
  Ledger are excluded: Calendar looks forward and "answered" is ambiguous,
  and Ledger's coverage source was removed with todo 4613.
- The default first ask is 21:30 Asia/Shanghai. Quiet hours are 22:30-08:00
  Asia/Shanghai; nothing is pushed during quiet hours and a due step shifts to
  the first moment after the window.
- A period is settled only when every unit is either a source record visible
  to the coverage read or an explicit skip. A partial answer leaves only the
  unanswered units open; already answered units are not asked again. For
  example, one of three meals recorded still leaves the day unsettled.
- An explicit skip is terminal, requires a reason from a short fixed list
  (not at home, fasting, didn't track), does not raise coverage, is
  visible on the coverage page, and counts in the monthly skipped line.
- Only record and skip count as answers in the follow-up loop. Defer is not an
  answer; "read", "seen", silence, or a model-generated response are not
  answers. Every unit can be skipped.

### Deferral and backlog

- Each item can be deferred once, to a fixed local time (default 22:00) or by
  +6h. A second deferral of the same item is rejected. A global later reminder
  (+1h on all open items) is allowed twice per day.
- After two consecutive unsettled days, older items collapse into one "mark
  D-2..D-N as untracked" action, so returning from travel or illness is one
  screen instead of many.

### Cadence and escalation

- Default gradient: 21:30 first ask; 22:15 one follow-up; next day 09:00 once;
  then daily 09:00 for at most 3 days. After the cap, open items collapse into
  one backlog summary that appears only in the Sunday weekly journal, with no
  further separate push.
- Escalation changes frequency and presentation only, never the question
  content: follow-ups append in the same conversation (same Telegram message
  thread or a web red dot); from the third ask onward they become a silent
  badge instead of a separate push.
- Each follow-up is idempotent on (user, item, window, step), so restart or
  duplicate scheduling never re-sends it. Only delivered follow-ups count
  toward escalation; delivery failures are recorded separately as
  `repeat_undelivered` and never escalate, so gateway faults are not mistaken
  for Roy ignoring the reminder.
- Hard safety cap: at most 4 check-in messages per day (21:30, 22:15,
  next-day 09:00, cap-day 09:00), validated by a weekly count in code so a
  bug cannot become a repeating push.

### Answer interface and delivery

- The message itself is the answer interface: it lists each open unit with the
  matching command to record, skip, or defer, so no web page is needed. On
  mobile, replying with text must work directly.
- Delivery must use a reply-capable channel tied to a conversation (gateway
  `--reply-chat` bound to a chat, or Telegram/WeChat inbound). A
  fire-and-forget gateway message without a reply association does not satisfy
  this feature; without a reply path the follow-up degrades to a web badge
  only.
- Life-data check-ins are a separate message from the existing weekly work
  findings (`period-summary`) and are not mixed with them.

### Failure handling and pauses

- Undelivered, unanswered, and answered must be distinguishable. Gateway or
  write failures fail silent and are logged, never escalated.
- `/checkin pause Nd` stops pushes for N days, and backlog folding bounds the
  cost of returning after sickness, travel, or time-zone changes.

### Stopping and bypass

- Every follow-up message carries inline stop commands: `/checkin stop` (stop
  today), `/checkin mute 3d` (stop 3 days), and `y checkin gate off` (turn the
  feature off for good). Any stop takes effect immediately and cancels later
  steps.
- Stopping is a user choice, not a failure: open items stay open and coverage
  is unchanged. After a stop, no check-in appears for at least 24h and there
  is no hidden channel that bypasses the stop.
- Three consecutive days of ignoring the silent badge do not auto-resume
  pushes; resuming requires `/checkin start`.
- In the follow-up layer, bypass or pause means "do not ask today", not
  "answered": items remain open and coverage is unchanged.

### Rollout and evaluation

- Ship the follow-up layer first and run it for two weeks, then decide from
  real answer rate, skip rate, and stop rate whether to add a hard gate.
- Success is judged by settled-day count and skip rate, not coverage percentage
  alone, because the cheapest honest answer is a skip and skips do not raise
  coverage.

## Out of Scope

- The hard gate that blocks system use until items are answered is deferred
  until the follow-up layer has two weeks of real data; its design stays in
  the evaluation note for that later decision.
- Ledger check-in is out of scope for this phase: its coverage source was
  removed with todo 4613, so Ledger is not a check-in category. Reintroducing
  it would be a later change with its own coverage source.
- Automatic pause from calendar events is a later optional enhancement.
- Sleep and Exercise follow-up check-ins: the published follow-up scope is
  Food only. New write routes for Sleep and Exercise recording, other
  automatic imports beyond the monthly Sleep Takeout sync, and changing
  coverage expectations (such as two meals per day or any-recorded-day) are
  also out of scope.
- Changing the existing weekly `period-summary` work check-in, the weekly
  journal prompt, or the Timeline coverage calculation and view (owner:
  `pages/feature-y-module-life-data-coverage.md`).
