// Host-side navigation into a Todo workspace record tab (todo 4816).
// Every authenticated entry point (todo.openTrace, chat.openTrace, /trace/:id,
// header trace chip, todo.open no-chat fallback) funnels through `openTodoTab`,
// which sets the chat trace filter side effect and opens the `todo:<id>`
// record tab through the file preview opener (`handlePreviewFile`). One click
// takes over the italic preview slot; a second pins it (todo 4774 mechanism).
import { traceIdFromPayload } from "./chatHost";
import { parseTodoTab, todoTabKey } from "./todoTab";

export interface TodoRecordTabDeps {
  handlePreviewFile: (path: string) => void;
  /** Preserve the former `chat.setTraceFilter` side effect on detail open. */
  setChatListTraceId?: (id: string | null) => void;
}

/** Open the authenticated Todo record tab for `todoId`. Returns false for an
 * invalid/empty id (no tab, no filter side effect). */
export function openTodoTab(todoId: string, deps: TodoRecordTabDeps): boolean {
  const id = parseTodoTab(todoTabKey(todoId));
  if (!id) return false;
  deps.setChatListTraceId?.(id);
  deps.handlePreviewFile(todoTabKey(id));
  return true;
}

/** Parse `{ todoId }` from a host-command payload; null means malformed. */
export function todoIdFromPayload(payload: unknown): string | null {
  if (!payload || typeof payload !== "object") return null;
  const { todoId } = payload as { todoId?: unknown };
  return typeof todoId === "string" ? todoId : null;
}

/** `todo.openTrace` body: open the record tab, never host selectedTraceId. */
export function handleTodoOpenTrace(payload: unknown, deps: TodoRecordTabDeps): void {
  const todoId = todoIdFromPayload(payload);
  if (!todoId) return;
  openTodoTab(todoId, deps);
}

/** `chat.openTrace` body: same destination as todo.openTrace. */
export function handleChatOpenTrace(payload: unknown, deps: TodoRecordTabDeps): void {
  const traceId = traceIdFromPayload(payload);
  if (!traceId) return;
  openTodoTab(traceId, deps);
}

/**
 * `/trace/:traceId` deep-link body. Opens the record tab (+ optional sidebar
 * focus). Must not accept or call a `setSelectedTraceId`; the host entry point
 * keeps the trace-filter side effect.
 */
export function openTodoDetailFromDeepLink(
  urlTraceId: string | null | undefined,
  deps: TodoRecordTabDeps & { setSidebarPanel?: (panel: "artifact:todo") => void },
): void {
  if (!urlTraceId) return;
  if (!openTodoTab(urlTraceId, deps)) return;
  deps.setSidebarPanel?.("artifact:todo");
}

/** Header trace-chip body: open the filtered todo's record tab. */
export function openTodoDetailFromHeaderChip(
  chatListTraceId: string | null,
  deps: TodoRecordTabDeps,
): void {
  if (!chatListTraceId) return;
  openTodoTab(chatListTraceId, deps);
}
