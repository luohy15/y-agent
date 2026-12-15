---
title: Todo Detail View
type: prd
project: y-agent
feature: todo-detail-view
status: active
---

# Todo Detail View

## Problem Statement

The Todo full view (`ui:todo`) is the todo overview: kanban, Load, table, Shared
and Public views. Before this feature, opening one todo's detail replaced the
whole `ui:todo` tab in place (todo 3179): the overview the user was reading
disappeared, returning meant a dedicated action, and two todo details could
never coexist. The detail was also not an ordinary workspace tab, unlike the
file and link record tabs that already offer preview, pinning and persistence.

The obvious shortcut, reimplementing the trace presentation inside the Todo
module, would create a second copy of the todo detail on a different release
clock. The Todo module already carries one deliberate duplicate for the public
demo's fictional trace; a second one on the authenticated path would mean the
real todo detail diverges depending on how it was opened.

## Solution

`ui:todo` keeps only the overview. Every todo detail opens in an independent
workspace record tab keyed `todo:<id>`, with the tab label and tooltip
`#<id>`, reusing the file/link record-tab preview and pin mechanism (todo 4774):

- One click opens the record tab through the host file preview opener: it takes
  over the italic preview slot, so a sequence of single clicks never piles up
  tabs. Opening a tab that is already pinned, or the same preview tab again,
  only activates it. Double-clicking the preview tab pins it, after which
  several todo detail tabs can stay open together.
- `openTabs`, `preview` and `active` ride the existing `fileWorkspace`
  preference and localStorage cache, so a reload restores the open record tabs,
  the preview italic state and the active tab. Closing a record tab removes
  only that key and leaves `ui:todo` untouched.
- Each `todo:<id>` tab mounts the Todo module's `detail` surface through the
  existing `detailContext` channel (`{ todoId, active }`; contract v8, no new
  `@y/host` export or contract version bump). With a `todoId` context the
  module renders one `TodoTraceDetail` (no navigation away from it); without
  a context it renders the overview. Every record tab has its own
  `ArtifactMount`, `TraceView`, refresh registry and dirty registry, so scroll,
  expansion, edits and refreshing stay isolated between tabs.
- Every entry point converges on the record tab: `todo.openTrace`,
  `chat.openTrace`, the `/trace/:id` deep link, the header trace chip, and the
  `todo.open` fallback when a todo has no chat. `todo.open` still tries the
  latest chat first (todo 4279), and overview row/card clicks keep their
  meaning; opening a detail preserves the former `chat.setTraceFilter` side
  effect (the host entry calls `setChatListTraceId`). The old `ui:todo` detail
  intent / consumed-nonce path retires; `/trace/:id` still opens the record tab
  directly.
- The persisted legacy `viewSelection:todo.todoId` converts once on overview
  mount into one `todo.openTrace` record tab and clears `todoId`, while
  preserving `sharedShareId` for the Shared tab.
- When the Todo module is disabled or unpublished, restored `todo:<id>` tabs
  drop with the existing dead-tab fallback instead of leaving dead tabs.

The detail keeps the current trace experience: todo metadata and its permitted
edits, progress, activity history, the trace tree of chats, associated notes,
links, and calendar events, plus existing actions with unchanged permissions.
It reuses **one authoritative implementation** of the todo detail (the
host-owned `TraceView` exposed through `@y/host`, todo 3179) rather than a
second copy inside the module.

## User Stories

### Opening a todo

1. As a user reading the Todo overview in table mode, I want clicking a todo to
   open its detail in a `todo:<id>` workspace tab while the overview tab keeps
   its mode, filters, sort, page and scroll, so that I can keep browsing
   without losing the list.
2. As a user in kanban or Load mode, I want opening a card to reach the same
   detail tab as the table, so that the detail does not depend on how I was
   browsing.
3. As a user, I want the detail tab to open for the todo I selected and show
   that todo's identity in its header, so that I can confirm I am looking at
   the right one.
4. As a user who opened a todo from somewhere else in the app (a tag
   drill-down, a chat's trace affordance, the header trace chip), I want to
   land on the same record tab, so that there is one place a todo detail
   exists.
5. As a user following a deep link to a specific todo, I want the application
   to open that todo's record tab directly, so that shared or bookmarked URLs
   keep working.
6. As a user, I want opening a todo detail to work whether or not the Todo
   overview was already open, so that navigation never depends on prior UI
   state.
7. As a user clicking a todo row or card, I want the latest chat to open as
   before and the record tab to open only when there is no chat, so that
   existing chat-first navigation is unchanged.

### Working with record tabs

8. As a user, I want a single click to open or replace the italic preview tab
   and a double click on the preview tab to pin it, so that consecutive looks
   do not pile up tabs while pinned details stay available.
9. As a user, I want opening an already-open or already-previewing todo to
   activate that tab rather than duplicate it, so that the tab strip stays
   clean.
10. As a user with several pinned todo tabs, I want each tab to keep its own
    scroll, expanded sections and unsaved edit state, so that switching between
    todos never mixes their state.
11. As a user, I want each record tab's Refresh to act only on that tab, with
    the unsaved-changes guard tied to that tab, so that refreshing one detail
    does not disturb another.
12. As a user, I want the tab label and tooltip to be `#<id>`, so that several
    open todo tabs are distinguishable.
13. As a user who reloads the page, I want the open todo record tabs, the
    preview italic state and the active tab restored, so that a refresh is not
    a navigation.
14. As a user who closes a todo record tab, I want only that tab removed and
    the `ui:todo` overview and other tabs left intact, so that closing a detail
    never costs the overview.

### Overview and legacy selection

15. As a user, I want the `ui:todo` tab to remain the overview (kanban, Load,
    table, Shared, Public) and never be replaced by a todo detail, so that the
    list stays one click away.
16. As a user with an old persisted `viewSelection:todo.todoId`, I want the
    first overview mount to migrate it into one `todo:<id>` record tab and
    clear `todoId` while keeping `sharedShareId`, so that old state carries
    over without duplicating the detail.

### Detail content and actions

17. As a user, I want the todo's metadata (name, status, priority, due date,
    tags, description, progress) shown in the detail tab, so that it remains
    the single place a todo is understood.
18. As a user, I want the todo's editable fields to stay editable with the same
    permissions as today, so that moving the view does not change what I can
    change.
19. As a user with unsaved edits, I want the unsaved-changes guard to still
    apply when closing or refreshing the tab, so that I do not silently lose
    edits.
20. As a user, I want the trace tree of chats and their timing shown, so that I
    can see how the work was carried out and open the chat I care about.
21. As a user, I want associated notes and calendar events listed with their
    existing open behavior, and associated links listed in the detail and in the
    right sidebar Links category, so that the detail remains the hub of a todo's
    artifacts.
22. As a user, I want the todo's activity history available in the detail, so
    that I can see how it progressed. The History section lists entries newest
    first; the trace payloads (`GET /api/trace/chats`, `GET /api/trace/share`)
    return them in that order, while stored history and `GET /api/todo/detail`
    stay chronological (todo 4026).
23. As a user, I want existing sharing actions to keep their current behavior
    and permissions, so that the migration does not widen or narrow what is
    shareable.
24. As a user on a narrow screen, I want the detail tab to remain usable and
    responsive, so that the todo detail works on mobile as the list does.

### Degraded and edge states

25. As a user opening a todo that no longer exists or was deleted, I want a
    clear unavailable state inside that record tab, so that I am never stranded
    on a broken view.
26. As a user whose restored workspace carries a malformed `todo:` key, I want
    it dropped during restore/serialization, so that a stale key cannot break
    the surface.
27. As a user when the Todo module is disabled or unpublished, I want restored
    `todo:<id>` tabs dropped with the normal dead-tab fallback, so that no dead
    tab remains and the next valid tab becomes active.
28. As a user viewing a todo with no chats, no notes, and no links, I want an
    honest empty presentation rather than a loading state that never resolves.
29. As a user viewing a todo with a large trace, many notes, or long progress
    text, I want the detail to remain readable and navigable.

### Retiring the standalone tab

30. As a user, I want every existing route to a todo's trace to end up in a
    record tab, so that the retired `trace.md` tab is not a second way to see
    the same thing.
31. As the maintainer, I want no orphaned host commands, `ui:todo` detail
    intent / consumed nonce, or tab classifications left behind, so that the
    retirement is a migration rather than an accumulation.
32. As a user with a previously persisted `trace.md` workspace tab, I want it
    to disappear rather than restore as a broken tab, so that saved workspace
    state stays coherent.
33. As a visitor to a public trace share, I want its URLs, access rules and
    read-only behavior preserved, so that shared links are unaffected by an
    internal navigation change.
34. As a user, I want the existing Shared and Public tabs of `ui:todo` to keep
    their current read-only detail behavior, so that this split changes only
    the authenticated todo detail.

## Implementation Decisions

**Overview and detail are separate workspace tabs.** `ui:todo` is the overview
only. A todo detail is a host-owned record tab keyed `todo:<id>`, opened through
the file preview opener (`handlePreviewFile(todoTabKey(id))`) exactly like a
link record tab (todo 4774). The host classifies `todo:<id>` as a special
workspace tab, not an ordinary file path, so restore/serialization keep it and
its preview/active state, and malformed `todo:` keys are dropped. The record
tab label and tooltip are `#<id>`; no todo title metadata table is introduced.

**Rendering uses the existing `detailContext` channel.** No new `@y/host`
export or contract version bump is needed. `FileViewer` mounts the Todo module
`detail` surface for `todo:<id>` and passes `{ todoId, active }` as
`detailContext`, plus that tab's own refresh registry and remount nonce. The
module reads `useDetailContext`: with a `todoId` it renders a single
`TodoTraceDetail` (no navigation-away action), and with no context it renders
the overview. Each record tab mounts independently, so its `ArtifactMount`,
`TraceView`, refresh and dirty state do not leak into another tab or the
overview.

**One authoritative detail remains a hard requirement.** The authenticated todo
detail is the host-owned `TraceView` exposed as an `@y/host` leaf (contract
v10, delivered by todo 3179) and mounted by the Todo module's detail surface.
No copy of the trace presentation is added to the module.

**Entry points are migrated, not duplicated.** The authenticated entry points
are `todo.openTrace`, `chat.openTrace`, the `/trace/:traceId` URL route, the
header trace chip, and the shared open-todo navigation used by the Todo panel
and tag drill-down. `todo.open` still resolves the latest chat first (todo
4279) and opens a `todo:<id>` record tab only when there is no chat; opening a
detail keeps the former `chat.setTraceFilter` side effect through host
`setChatListTraceId`. Every entry point validates the id and opens at most one
record tab; invalid or empty payloads open nothing. The old `ui:todo` detail
intent and consumed-nonce path retires, and no entry point writes a host
`selectedTraceId`.

**Legacy selection migrates once.** A persisted `viewSelection:todo.todoId`
turns into one `todo.openTrace` record tab on the first overview mount and is
cleared from the preference; `sharedShareId` stays for the Shared tab. After
that, only the workspace tab persistence restores open details.

**Module loss uses the dead-tab fallback.** When the Todo module is disabled
or unpublished, saved `todo:<id>` tabs are dropped on workspace reconciliation
with the usual fallback to the next valid tab or an empty workspace. A mounted
record tab for an unavailable module shows the same unavailable message used
by other module-bound tabs.

**Cutover is staged.** The y-agent host deploys first (it can route and open
`todo:<id>` and pass `detailContext`), followed by `y module publish todo`
with the previous version as the rollback target. Both repositories ship
separately under their own authorization.

**Payload boundaries apply.** The detail consumes trace and todo payloads that
may be stale or malformed, so it degrades to an unavailable or empty state
rather than throwing during render, consistent with the module UI payload
boundary rules already in force for this module.

## Testing Decisions

Test observable behavior at the surface boundary, not the internal state shape:

- **Record-tab routing**: key/parse boundaries, host-special classification,
  and workspace restore/serialization keep `todo:<id>` with its preview and
  active state while dropping malformed keys.
- **Entry-point dispatch** is host-side and unit-testable the way tag
  navigation already is: each entry point (`todo.openTrace`, `chat.openTrace`,
  deep link, header chip, `todo.open` no-chat fallback, tag drill-down) opens
  exactly one record tab for a valid id and opens nothing for an invalid or
  empty payload; `todo.open` keeps its latest-chat-first behavior.
- **Detail context and overview split**: the Todo module renders one detail
  when `detailContext.todoId` is present and the overview when it is absent;
  the legacy `viewSelection:todo.todoId` migration converts once and clears
  `todoId` while preserving `sharedShareId`.
- **Module loss**: a restored `todo:<id>` tab is dropped when the Todo module
  is disabled or unpublished; a loaded mount shows the unavailable message.
- **Degraded payloads**: stale, empty, and malformed trace/todo payloads render
  an unavailable or empty state. The module's existing payload-boundary tests
  are the prior art and the place these belong.
- **Public trace share behavior** is covered by its existing tests and must
  stay green through the cut.
- **Manual acceptance** covers the interaction the machine checks cannot:
  overview retaining its mode/filter/sort/page, preview replacement versus
  pinned tabs coexisting, reload restoration, closing one tab without
  affecting the overview or another tab, module-disabled fallback, and the
  one-time legacy selection migration.

## Right sidebar Links category

The selected todo's associated links show in two places, and both stay on that todo:

- The Todo detail Related Links section lists the links from the trace payload (`GET /api/trace/chats` and `GET /api/trace/share`). Those handlers resolve `link_todo_relation` by `activity_id`, newest activity first. A relation whose activity was deleted is omitted. A row with an `activity_id` opens the Link module detail through `link.open` (`activityId`, plus `contentKey` when the row has one) instead of a new browser tab. Public trace shares, and rows with no `activity_id`, stay external anchors to `base_url`. The section is absent when the list is empty.
- The right sidebar has a separate Links category. It mounts the link module panel in the right column, scoped to the selected todo, and is not embedded in Notes. A persisted right-panel key `links` restores this category. Switching the selected todo must not keep showing the previous todo's links. The category's Refresh revalidates that list, and the centre `todo:<id>` record tab's Refresh revalidates the detail list. The category does not add association editing, scraping, previews, or fetching.

## Chat section

The authenticated Todo Detail groups the unchanged waterfall and participant chat
rows inside one framed, collapsible `Chat (N)` section between Todo Detail and
Related Links. The border, header and spacing follow the neighboring sections.
It starts expanded and does not persist collapse state. An empty chat list still
shows `Chat (0)` and the existing empty message; loading, errors and unavailable
states remain outside the frame. Public trace shares use the same frame, header,
collapse behavior and empty state around their waterfall, without participant
rows or Context actions. Waterfall clicks still open the shared chat snapshot.

Chat rows follow the sidebar's two-line hierarchy: copyable chat ID, role and
non-duplicate skill badges, and a visible Context action above the title and
time. The display-only title strips one leading bracketed prefix, keeps the raw
title in its tooltip, and uses the chat ID when the title is empty. Stored titles and
history never change. Time is the latest segment's `end_unix` in milliseconds,
formatted like the sidebar; chats without segments show no time. No unread,
running or interrupted icons or new payload fields are added. Row clicks open
the chat; copy and Context actions do not also navigate. Metadata wraps on
narrow screens and titles truncate without changing waterfall interactions.
The most recent leader chat is pinned first; all remaining chats, including
older leaders, follow in reverse chronological order by latest segment end.
Chats without segments sort last within the remaining rows, and equal times
preserve payload order. This is display-only ordering; the waterfall and source
payload keep their original order.

## Out of Scope

- **Redesigning the todo detail.** This feature relocates and unifies an existing
  presentation; a new look for the todo detail is separate work with its own
  design phase.
- **Redesigning the Todo overview list.** Table and kanban modes, their filters,
  and sorting are unchanged apart from keeping the overview mounted while a
  record tab opens. The module-owned detail activity rail is removed in todo
  3582; stored history and the host History section stay. The Load view mode,
  completion promises and overdue grouping are owned by
  [todo-admission-sla](todo-admission-sla.md); the existing table, kanban and
  Load behavior is unchanged by that feature.
- **Turning Shared or Public detail into record tabs.** Those tabs keep their
  existing read-only detail behavior.
- **Changing `todo.open`'s chat-first behavior or overview row/card clicks.**
- **Todo names as record-tab titles.** This round fixes the label at `#<id>`;
  a title metadata table can follow if needed.
- **New todo actions or permission changes.** Existing actions carry over with
  identical permissions; nothing is added, widened, or narrowed.
- **Changing the public trace share page's own contract.** Its token-scoped,
  read-only projection and share/password rules stay owned by their existing
  feature.
- **Other reserved host tabs.** `link.md`, `entity.md`, `email.md`, and the rest
  keep their current shape; only the authenticated todo/trace tab is retired here.
- **The browser and backend contract mechanism itself.** The versioning,
  loader, and rollback rules governing it stay owned by
  [module-system](module-system.md) and
  [ui-dynamic-artifacts](ui-dynamic-artifacts.md); this PRD owns only the
  requirement that one authoritative detail implementation exists.
- **A todo detail URL of its own.** Record tabs restore as persisted workspace
  tabs; the existing `/trace/:id` deep link is the only URL contract in scope.

## List payload

`GET /api/todo/list` is a summary. The response omits `history` unless the caller passes `include_history=true`, which returns the same full history the list returned before todo 3788. `GET /api/todo/detail` is unchanged and still returns full history. In-process `list_todos` (repository and service) keeps `include_history=True` by default, so existing Python callers still receive history. The CLI dashboard passes `include_history=true` on both of its list calls, because Recent Operations is aggregated from those histories. The CLI `todo list` command and the Todo module's list views do not request history; they never read it.

For `status=awaiting` or `active`, trace running/unread flags are computed in the list query; response fields, filters, ordering, and history opt-in remain unchanged. Other list shapes keep the aggregate query and separate flags lookup.
