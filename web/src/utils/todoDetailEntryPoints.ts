// App-registration seam for authenticated Todo record-tab entry points (todo 4816).
// Host commands and deep-link/header chip handlers live here so tests can execute
// the same wiring App uses, and so payload/route/filter ids cannot be hard-coded
// at the App call site without editing this seam (which the suite covers).
import { flushSync } from "react-dom";
import { registerHostCommand } from "../host/commands";
import type { ChatNavState } from "./chatHost";
import { cancelOpenTodo, openTodo, type OpenTodoDeps } from "./tagNavigate";
import {
  handleChatOpenTrace,
  handleTodoOpenTrace,
  openTodoDetailFromDeepLink,
  openTodoDetailFromHeaderChip,
  todoIdFromPayload,
} from "./todoDetailNavigate";

export interface TodoDetailEntryPointDeps {
  handlePreviewFile: (path: string) => void;
  setChatListTraceId: (id: string | null) => void;
  setSelectedChatId: (id: string | null) => void;
  setChatHide: (hide: boolean) => void;
  /** todo.open only (todo 3715): reload the latest chat when it is already
   * selected. Tag navigation does not pass these. */
  getSelectedChatId?: () => string | null;
  requestChatRefresh?: () => void;
  /** Mobile drawer close after todo.open; optional so unit tests can omit it. */
  onAfterTodoOpen?: () => void;
  setSidebarPanel?: (panel: "artifact:todo") => void;
  /** Selected-chat pending/error gate (todo 4996). */
  setChatNav?: (state: ChatNavState) => void;
  /** Cancel a pending chat target / clear its error when a record tab opens
   * explicitly (todo 4996). */
  clearChatNav?: () => void;
  /** Localized fallback for a lookup rejection without a message. */
  requestFailedLabel?: string;
}

/**
 * Register todo.open / todo.openTrace / chat.openTrace. Every path routes to a
 * `todo:<id>` record tab through the preview opener; IDs come only from the
 * command payload.
 */
export function registerTodoDetailEntryPoints(deps: TodoDetailEntryPointDeps): () => void {
  const openTodoDeps: OpenTodoDeps = {
    setChatListTraceId: deps.setChatListTraceId,
    setSelectedChatId: deps.setSelectedChatId,
    setChatHide: deps.setChatHide,
    handlePreviewFile: deps.handlePreviewFile,
    getSelectedChatId: deps.getSelectedChatId,
    requestChatRefresh: deps.requestChatRefresh,
    setChatNav: deps.setChatNav,
    requestFailedLabel: deps.requestFailedLabel,
  };
  const recordDeps = {
    handlePreviewFile: deps.handlePreviewFile,
    setChatListTraceId: deps.setChatListTraceId,
  };
  const clearChatNav = () => {
    cancelOpenTodo();
    // Todo 4996 r3: clear any pending/error gate in the same synchronous
    // commit that opens the record tab, so the two never disagree for a frame.
    flushSync(() => {
      deps.clearChatNav?.();
    });
  };
  const unregisterOpen = registerHostCommand("todo.open", (payload) => {
    const todoId = todoIdFromPayload(payload);
    if (!todoId) return;
    if (openTodo(todoId, openTodoDeps)) deps.onAfterTodoOpen?.();
  });
  const unregisterOpenTrace = registerHostCommand("todo.openTrace", (payload) => {
    clearChatNav();
    handleTodoOpenTrace(payload, recordDeps);
  });
  const unregisterChatOpenTrace = registerHostCommand("chat.openTrace", (payload) => {
    clearChatNav();
    handleChatOpenTrace(payload, recordDeps);
  });
  return () => {
    unregisterOpen();
    unregisterOpenTrace();
    unregisterChatOpenTrace();
  };
}

/** `/trace/:traceId` deep-link body. App must pass the route param as-is. */
export function applyTodoDeepLink(
  urlTraceId: string | null | undefined,
  deps: Pick<TodoDetailEntryPointDeps, "handlePreviewFile" | "setChatListTraceId" | "setSidebarPanel" | "clearChatNav">,
): void {
  deps.clearChatNav?.();
  openTodoDetailFromDeepLink(urlTraceId, deps);
}

/** Header trace-chip body. App must pass chatListTraceId as-is. */
export function applyTodoHeaderChip(
  chatListTraceId: string | null,
  deps: Pick<TodoDetailEntryPointDeps, "handlePreviewFile" | "setChatListTraceId" | "clearChatNav">,
): void {
  deps.clearChatNav?.();
  openTodoDetailFromHeaderChip(chatListTraceId, deps);
}
