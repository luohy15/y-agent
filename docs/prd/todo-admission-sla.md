---
title: Todo Admission Control and Completion SLA
type: prd
project: y-agent
feature: todo-admission-sla
status: active
---

# Todo Admission Control and Completion SLA

## Motivation

The todo list is Roy's work queue, but an item could enter it with no promised completion time and nothing ever asked for one. "Pending" mixed a two-minute fix, a three-week project and a someday idea. Pinning only sorted a row to the top, so it could not distinguish a long-term goal from unfinished near-term work. The queue grew faster than it cleared and could not answer what Roy is finishing today, this week and this month. `due_date` did not solve this: it is optional, hand-entered, not derived from priority, has no decision point when missed and no review surface. The creation authorization rule says who may add an item, not how long it may sit. The Todo full view grouped by status only, so it could not show whether the promise was today, next week or already broken.

## Decisions

- Every non-pinned todo carries a completion promise (SLA) from creation. Defaults from priority: high 3 days, medium 7 days, low 14 days; a missing or `none` priority also uses 7 days. A caller may override with a duration or an explicit date, but the non-pinned maximum is 14 days from the reference date (creation, unpin date or renewal date). Anything longer requires an explicit long-term goal, which means pinning it. A longer request is rejected with a message naming pinning as the alternative. The server applies the default, so every client path gets the same rule; CLI validation and reference text support rather than replace it.
- Pin now means "long-term goal": a pinned todo has no SLA, never becomes overdue and sits outside the load buckets. Pinning clears the SLA; pinning survives a return to `pending`; completing or deleting clears the pin. Unpinning assigns a fresh promise from that day using the priority default (or an explicit `--sla`), so an item cannot leave long-term limbo without a new commitment. Agents must not pin a todo to escape its SLA unless the user explicitly asks; this policy is stated in the todo reference agents read.
- The clock starts at creation and keeps running through `pending`, `active` and `awaiting`; `completed` and `deleted` stop it. A priority edit does not move the promised date. Only an explicit renewal resets it from the renewal moment, accepting the priority default or an explicit duration/date; renewal events are recorded in history and there is no hard cap on renewals. The only ways to move a promise are creation, renewal and pin/unpin; the generic update does not accept the SLA field.
- Overdue is derived, not a status: an open (`pending` / `active` / `awaiting`) non-pinned todo whose promised date is before today in the deployment timezone. An overdue item keeps its real status; overdue items are excluded from Today/This Week/This Month and shown in their own group and CLI filter. The system never auto-completes, auto-deletes, auto-pins or auto-awaits an overdue item. Each overdue item needs a renew or archive decision from Roy; archive uses the existing soft delete.
- One deterministic daily scheduled step (not an agent session) sends one explicit gateway message listing overdue and due-today items with IDs and names; it stays silent when nothing is overdue and nothing is due today, writes no todo status, and creates no timers, wakeups or resumes. `y todo audit --notify` shares the same data path; `y todo audit` is read-only and reports counts by status, priority and overdue state, the oldest open items and the pinned long-term list. `y todo list --overdue` filters breaches.
- The Todo full view has tabs ordered kanban, load, table; kanban is default when no view preference is stored, and a stored choice still wins. Load groups committed work by promised date only into Overdue, Today, `This Week` (rest of the current Monday-to-Sunday week), `This Month` (rest of the current calendar month), Later and Long-term (pinned), each with a header count. Pending, active and awaiting share the buckets (awaiting marked waiting; active keeps its running evidence); completed and deleted are excluded; every open non-pinned todo with an SLA appears in exactly one group. `due_date` keeps its independent meaning and is still displayed where it already is; it does not feed buckets.
- Each Load group keeps its own selected sort column and direction; the default is promised date ascending, then priority (high, medium, low, none), then a stable todo ID tiebreak, until a header click overrides within that group. Sorting does not change membership or group order. Load is read-only with respect to status (no drag-and-drop or status edit), keeps existing row actions, detail/trace navigation and navigation restore, reuses the 4280 full-view design language, hides the status segmented filter because groups are the status dimension, and lets each group's table scroll horizontally on mobile. Empty groups use the standard empty state; no new local style or token is introduced, and the sidebar panel is unchanged.
- Rollout is deliberate: existing open non-pinned todos are backfilled from the rollout date plus their priority default (not creation date) so the migration does not create an instant mass-overdue wave; pinned and closed rows stay null. The backfill and the one-time per-item audit (pin, renew or archive, with Roy's confirmation) are manual data operations, not automatic migrations. No existing todo is deleted or reclassified automatically; routine-created todos follow the same rule. Shipping the mechanism does not edit the live backlog.

## Out of Scope

- New statuses or awaiting semantics, the inbox and automatic resume rules: owned by [todo-awaiting-inbox](todo-awaiting-inbox.md).
- The single-todo detail viewer and its navigation: owned by [todo-detail-view](todo-detail-view.md); this feature changes list modes only.
- Automatic status changes, deletion, pinning or awaiting on breach; agent-led backlog classification or bulk cleanup (the audit lists candidates, per-item user confirmation is required).
- Creation quotas, rate limits, or a mandatory description or next-action field.
- Changes to todo creation authorization, tag rules, routine scheduling or the module system.
- Removing or redefining `due_date`.
- Per-item reminders before the promise date; per-todo timezones (the deployment timezone is authoritative).
- Drag-and-drop or status edits from Load; a broader full-view redesign.
- Public or anonymous exposure of SLA data; a background worker that mutates todo rows on a schedule.
- Sidebar panel changes; exact digest wording, hour and delivery mechanics beyond one daily gateway message.
