// App-registration seam for authenticated Todo record-tab entry points (todo 4816).
// Host commands and deep-link/header chip handlers live here so tests can execute
// the same wiring App uses, and so payload/route/filter ids cannot be hard-coded
// at the App call site without editing this seam (which the suite covers).
import { registerHostCommand } from "../host/commands";
import { openTodo, type OpenTodoDeps } from "./tagNavigate";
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
  };
  const recordDeps = {
    handlePreviewFile: deps.handlePreviewFile,
    setChatListTraceId: deps.setChatListTraceId,
  };
  const unregisterOpen = registerHostCommand("todo.open", (payload) => {
    const todoId = todoIdFromPayload(payload);
    if (!todoId) return;
    if (openTodo(todoId, openTodoDeps)) deps.onAfterTodoOpen?.();
  });
  const unregisterOpenTrace = registerHostCommand("todo.openTrace", (payload) => {
    handleTodoOpenTrace(payload, recordDeps);
  });
  const unregisterChatOpenTrace = registerHostCommand("chat.openTrace", (payload) => {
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
  deps: Pick<TodoDetailEntryPointDeps, "handlePreviewFile" | "setChatListTraceId" | "setSidebarPanel">,
): void {
  openTodoDetailFromDeepLink(urlTraceId, deps);
}

/** Header trace-chip body. App must pass chatListTraceId as-is. */
export function applyTodoHeaderChip(
  chatListTraceId: string | null,
  deps: Pick<TodoDetailEntryPointDeps, "handlePreviewFile" | "setChatListTraceId">,
): void {
  openTodoDetailFromHeaderChip(chatListTraceId, deps);
}
