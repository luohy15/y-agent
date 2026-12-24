// Tag module click-to-navigate dispatch, lifted out of App.tsx so the 10-way
// carrier dispatch can be unit-tested with a mocked `authFetch`.
import { flushSync } from "react-dom";
import { API, authFetch } from "../api";
import type { SidebarPanel } from "../components/ActivityBar";
import { artifactPanelKey, artifactTabKey } from "../host/artifacts";
import { setArtifactIntent } from "../host/intents";
import { openCalendarFocusDate } from "./calendarNavigate";
import { openEmailThread } from "./emailNavigate";
import { openEntity } from "./entityNavigate";
import { openLink, openLinkList } from "./linkNavigate";
import { parseTodoTab, todoTabKey } from "./todoTab";
import { openTodoTab } from "./todoDetailNavigate";
import { latchModuleOpenRecord, resolveTagOpenRecord, type ModuleCatalogRow } from "./moduleOpenRecord";
import { DEFAULT_LANGUAGE, translate } from "../i18n";
import type { ChatNavState } from "./chatHost";

export interface TagResultItem {
  id: string;
  title?: string;
}

export function moduleContextTag(slug: string): string {
  return `y-agent-${slug}`;
}

export function openTagDetail(tag: string, handleOpenFile: (path: string) => void): void {
  setArtifactIntent("tag", { kind: "select-tag", tag, nonce: Date.now() });
  handleOpenFile(artifactTabKey("tag"));
}

export interface OpenTodoDeps {
  setChatListTraceId: (id: string | null) => void;
  setSelectedChatId: (id: string | null) => void;
  setChatHide: (hide: boolean) => void;
  handlePreviewFile: (path: string) => void;
  /** Todo row-body re-open (todo 3715): the chat selected when the lookup
   * resolves, and the reload request used when it resolved to that same chat.
   * Both optional; without them a same-chat resolve is a plain no-op select. */
  getSelectedChatId?: () => string | null;
  requestChatRefresh?: () => void;
  /** Target-loading gate (todo 4996): publish pending/error on the selected-
   * chat intent while the latest_chat lookup is in flight, cleared on resolve. */
  setChatNav?: (state: ChatNavState) => void;
  /** Localized fallback when a lookup rejects without a message (todo 4996 r2). */
  requestFailedLabel?: string;
}

// Only the most recent openTodo lookup may act, so a late answer for todo A
// cannot navigate (or reload) after todo B was opened (todo 3715).
let openTodoSeq = 0;

/** Invalidate any in-flight openTodo lookup (a direct chat selection wins). */
export function cancelOpenTodo(): void {
  openTodoSeq += 1;
}

function openTodoError(err: unknown, fallbackLabel: string): string {
  if (err instanceof Error && err.message) return err.message;
  return fallbackLabel;
}

// Shared by the Todo artifact's host command and tag-module navigation: filter
// the chat list by the todo, switch the centre to the target loading state and
// publish the pending target gate (todo 4996 r2: the old detail must be masked
// in the same frame as the click), then either land on its latest chat or open
// its `todo:<id>` record tab. A failed lookup publishes the error target for
// the caller's retry action instead of staying silent. When the latest chat is
// already the selected one, a caller-supplied `requestChatRefresh` reloads it
// instead.
export function openTodo(todoId: string, deps: OpenTodoDeps): boolean {
  const id = parseTodoTab(todoTabKey(todoId));
  if (!id) return false;
  const seq = ++openTodoSeq;
  const target = { kind: "todo" as const, id };
  const fallbackLabel = deps.requestFailedLabel || translate(DEFAULT_LANGUAGE, "chat.shell.requestFailed");
  // Todo 4996 r3: commit the filter, centre mode and pending gate in one
  // synchronous update so the old detail unmounts before the click returns.
  flushSync(() => {
    deps.setChatListTraceId(id);
    deps.setChatHide(false);
    deps.setChatNav?.({ pending: target, error: null, targetTodoId: null });
  });
  authFetch(`${API}/api/trace/latest_chat?trace_id=${encodeURIComponent(id)}`)
    .then((r) => {
      if (r.ok === false) throw new Error(`HTTP ${r.status}`);
      return r.json();
    })
    .then((d) => {
      if (seq !== openTodoSeq) return;
      flushSync(() => {
        if (d.chat_id) {
          deps.setChatNav?.({ pending: null, error: null, targetTodoId: id });
          if (deps.requestChatRefresh && deps.getSelectedChatId?.() === d.chat_id) deps.requestChatRefresh();
          else deps.setSelectedChatId(d.chat_id);
        } else {
          deps.setChatNav?.({ pending: null, error: null, targetTodoId: null });
          // The trace filter was already set above; only open the record tab.
          openTodoTab(id, { handlePreviewFile: deps.handlePreviewFile });
        }
      });
    })
    .catch((err) => {
      if (seq !== openTodoSeq) return;
      flushSync(() => {
        deps.setChatNav?.({
          pending: null,
          error: { target, message: openTodoError(err, fallbackLabel) },
          targetTodoId: null,
        });
      });
    });
  return true;
}

export interface TagNavigateDeps extends OpenTodoDeps {
  handleOpenFile: (path: string) => void;
  defaultWorkDir?: string | null;
  setSidebarPanel: (panel: SidebarPanel) => void;
  /** Current authorized catalog. Absent means module types stay a no-op. */
  moduleCatalog?: readonly ModuleCatalogRow[];
  /** Clear any pending/error/target-todo gate before a direct chat selection. */
  clearChatNav?: () => void;
}

// One type-dispatch callback covering all 10 tag carriers, reusing each
// type's existing viewer/detail path rather than duplicating cards.
// calendar_event needs a detail fetch because the tag drill-down result omits
// start time metadata. Email result ids are canonical thread keys, so they open
// directly. Invalid payloads or failures fall back to the owning panel.
export function navigateTag(entityType: string, item: TagResultItem, deps: TagNavigateDeps): void {
  switch (entityType) {
    case "todo":
      openTodo(item.id, deps);
      break;
    case "note": {
      // Note references carry the note_id as id; the visible label arrives in
      // title (todo 5011 module composer) and is never a preview path. Resolve
      // the owner-scoped note's content_key by id before opening its file.
      authFetch(`${API}/api/reference/note-path?note_id=${encodeURIComponent(item.id)}`)
        .then((r) => {
          if (r.ok === false) throw new Error(`HTTP ${r.status}`);
          return r.json();
        })
        .then((d) => {
          const contentKey = typeof d?.content_key === "string" ? d.content_key.trim() : "";
          if (!contentKey) return;
          deps.handlePreviewFile(
            deps.defaultWorkDir ? `${deps.defaultWorkDir}/${contentKey}` : contentKey,
          );
        })
        .catch(() => { /* unresolved note reference stays a no-op */ });
      break;
    }
    case "chat":
      flushSync(() => {
        deps.clearChatNav?.();
        deps.setSelectedChatId(item.id);
        deps.setChatHide(false);
      });
      break;
    case "entity":
      openEntity(item.id, deps.handleOpenFile);
      break;
    case "link":
      openLink({ activityId: item.id, linkId: null, contentKey: null }, deps.handleOpenFile);
      break;
    case "rss_feed":
      // Todo 4797: the RSS detail tab is retired; open the unified link list
      // filtered to this feed as author with the RSS source and moved notice.
      openLinkList({ source: "rss", authorId: item.id, notice: "rss-moved", reset: false }, deps.handleOpenFile);
      break;
    case "calendar_event":
      authFetch(`${API}/api/calendar/detail?event_id=${encodeURIComponent(item.id)}`)
        .then((r) => r.json())
        .then((d) => {
          if (d.start_time) openCalendarFocusDate(d.start_time, deps.handleOpenFile);
          else deps.setSidebarPanel(artifactPanelKey("calendar"));
        })
        .catch(() => { deps.setSidebarPanel(artifactPanelKey("calendar")); });
      break;
    case "email":
      if (typeof item.id === "string" && item.id) {
        try {
          openEmailThread(item.id, "", deps.handleOpenFile);
        } catch {
          deps.setSidebarPanel(artifactPanelKey("email"));
        }
      } else {
        deps.setSidebarPanel(artifactPanelKey("email"));
      }
      break;
    case "reminder":
      deps.setSidebarPanel(artifactPanelKey("reminder"));
      break;
    case "routine":
      deps.setSidebarPanel(artifactPanelKey("routine"));
      break;
    default: {
      const target = resolveTagOpenRecord({
        entityType,
        id: item.id,
        title: item.title,
        catalog: deps.moduleCatalog || [],
      });
      if (!target) break;
      latchModuleOpenRecord(target);
      deps.handleOpenFile(target.tab);
      break;
    }
  }
}
