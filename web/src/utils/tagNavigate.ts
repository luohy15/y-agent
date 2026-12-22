// Tag module click-to-navigate dispatch, lifted out of App.tsx so the 10-way
// carrier dispatch can be unit-tested with a mocked `authFetch`.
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
}

// Only the most recent openTodo lookup may act, so a late answer for todo A
// cannot navigate (or reload) after todo B was opened (todo 3715).
let openTodoSeq = 0;

// Shared by the Todo artifact's host command and tag-module navigation: filter
// the chat list by the todo, then either land on its latest chat or open its
// `todo:<id>` record tab. When the latest chat is already the selected one, a
// caller-supplied `requestChatRefresh` reloads it instead.
export function openTodo(todoId: string, deps: OpenTodoDeps): boolean {
  const id = parseTodoTab(todoTabKey(todoId));
  if (!id) return false;
  const seq = ++openTodoSeq;
  deps.setChatListTraceId(id);
  authFetch(`${API}/api/trace/latest_chat?trace_id=${encodeURIComponent(id)}`)
    .then((r) => r.json())
    .then((d) => {
      if (seq !== openTodoSeq) return;
      if (d.chat_id) {
        if (deps.requestChatRefresh && deps.getSelectedChatId?.() === d.chat_id) deps.requestChatRefresh();
        else deps.setSelectedChatId(d.chat_id);
        deps.setChatHide(false);
      }
      // The trace filter was already set above; only open the record tab.
      else openTodoTab(id, { handlePreviewFile: deps.handlePreviewFile });
    })
    .catch(() => {});
  return true;
}

export interface TagNavigateDeps extends OpenTodoDeps {
  handleOpenFile: (path: string) => void;
  defaultWorkDir?: string | null;
  setSidebarPanel: (panel: SidebarPanel) => void;
  /** Current authorized catalog. Absent means module types stay a no-op. */
  moduleCatalog?: readonly ModuleCatalogRow[];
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
    case "note":
      deps.handlePreviewFile(deps.defaultWorkDir ? `${deps.defaultWorkDir}/${item.title || ""}` : (item.title || ""));
      break;
    case "chat":
      deps.setSelectedChatId(item.id);
      deps.setChatHide(false);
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
