---
title: Todo Detail View
type: prd
project: y-agent
feature: todo-detail-view
status: active
---

# Todo Detail View

## Motivation

The Todo full view is the todo overview (kanban, Load, table, Shared, Public). Before this feature, opening one todo's detail replaced the whole overview tab in place: the list disappeared, returning needed a dedicated action, and two details could never coexist. The detail was also not an ordinary workspace tab like file and link record tabs. Reimplementing the trace presentation inside the Todo module would create a second copy on a different release clock, so the real detail could diverge depending on how it was opened.

## Decisions

- `ui:todo` keeps only the overview. Every todo detail opens in an independent workspace record tab keyed `todo:<id>`, label and tooltip `#<id>`, reusing the file/link record-tab preview and pin mechanism (todo 4774): one click opens or replaces the italic preview slot so single clicks do not pile up tabs; opening an already pinned or same preview tab only activates it; double-click pins it so several details can stay open. Open/preview/active state rides the existing file-workspace preference and cache so reload restores them; closing a record tab removes only that key and leaves the overview untouched. Malformed keys drop during restore/serialization.
- Each record tab mounts the Todo module's `detail` surface through the existing detail-context channel; no new host export or contract bump is added. With a todo id it renders one detail, without a context the overview. Every record tab mounts independently with its own refresh and dirty registry, so scroll, expansion, edits, and refreshing stay isolated.
- The authenticated todo detail keeps **one authoritative implementation** (the host-owned trace view exposed through the host SDK, todo 3179), not a module copy. Detail content and permissions stay unchanged: metadata and permitted edits, progress, activity history, trace tree of chats, associated notes, calendar events, links, sharing, and the unsaved-changes guard.
- Every entry point converges on the record tab (`todo.openTrace`, `chat.openTrace`, the `/trace/:id` deep link, the header trace chip, and the no-chat fallback of `todo.open`). `todo.open` still tries the latest chat first (todo 4279); overview row/card clicks keep their meaning; opening a detail preserves the former chat trace-filter side effect. The old overview detail intent/consumed-nonce path retires.
- A persisted legacy `viewSelection:todo.todoId` converts once on overview mount into one record tab and clears `todoId` while preserving `sharedShareId`. When the Todo module is disabled or unpublished, restored `todo:<id>` tabs drop with the normal dead-tab fallback; a loaded mount shows the standard unavailable message. Cutover is staged: host first, then module publish with the previous version as rollback target.
- Right sidebar Links: the selected todo's associated links show in the detail's Related Links section and in a separate right-sidebar Links category mounting the link module panel scoped to the selected todo (not embedded in Notes, restored by a persisted panel key). A relation whose activity was deleted is omitted; a row with an activity id opens the Link module detail rather than a new browser tab; public trace shares and rows without an activity id stay external anchors. The section is absent when empty. Switching the selected todo never keeps showing the previous todo's links. The sidebar Refresh revalidates that list; the detail tab's Refresh revalidates the detail list. No association editing, scraping, previews, or fetching is added.
- Chat section: the authenticated detail groups the waterfall and participant chat rows in one framed, collapsible `Chat (N)` section between Todo Detail and Related Links; it starts expanded and does not persist collapse. An empty list still shows `Chat (0)`. Public trace shares use the same frame around their waterfall without participant rows or context actions. Chat rows use the sidebar's two-line hierarchy with copyable id, role/skill badges, visible context action, display-only title (raw title stays in tooltip; empty uses id), and latest segment end time; no unread/running icons or new fields. The most recent leader chat is pinned first, remaining chats reverse-chronologically, chats without segments last, ties preserve payload order; this ordering is display-only and does not change the waterfall payload.
- List payload: the todo list is a summary that omits history unless the caller passes `include_history=true` (returning the same full history as before); the detail endpoint is unchanged and in-process `list_todos` keeps history by default. The CLI dashboard passes `include_history=true` for Recent Operations; the CLI list command and module list views never request history. For `status=awaiting` or `active`, trace running/unread flags are computed in the list query; other list shapes keep the aggregate query and separate flags lookup.

## Out of Scope

- Redesigning the todo detail or the overview list (tabs, filters, sorting unchanged).
- Turning Shared or Public detail into record tabs; changing `todo.open`'s chat-first behavior or overview row/card clicks.
- Todo names as record-tab titles (label stays `#<id>`; a metadata table can follow if needed).
- New todo actions or permission changes; widening or narrowing sharing.
- Changing the public trace share page's own contract; other reserved host tabs.
- The browser/backend contract mechanism itself (owned by [module-system](module-system.md) and [ui-dynamic-artifacts](ui-dynamic-artifacts.md)).
- A todo detail URL of its own (record tabs restore as persisted tabs; `/trace/:id` is the only URL contract in scope).
- Load view modes, completion promises, overdue grouping (owned by [todo-admission-sla](todo-admission-sla.md)); the module-owned detail activity rail was removed in todo 3582 while stored history and the host History section stay.
