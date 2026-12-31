// Host-side chat control-plane gestures for the future code/y-module/chat UI
// (plan P2, pages/plan-3042-control-plane.md). Pure helpers so App.tsx can
// wire host commands / selected-chat intent without bloating the shell, and so
// the verify unit tests can exercise shell-state movement without mounting App.
import { useLayoutEffect } from "react";
import { setArtifactIntent } from "../host/intents";
import type { ChatHistoryAvailability } from "./chatNavHistory";

export interface OpenChatDeps {
  selectedChatId?: string | null;
  setSelectedChatId: (id: string | null) => void;
  setChatHide: (hide: boolean) => void;
  setChatListOpen: (open: boolean) => void;
  /** Bump when the same chat is re-selected (mirrors handleSelectChat). */
  bumpChatRefresh?: () => void;
}

/** The target a host chat navigation is resolving (todo 4996). `todo` means
 * "resolve and open this todo's chat"; `chat` means "open this chat directly". */
export type ChatTargetKind = "todo" | "chat";

export interface ChatTarget {
  kind: ChatTargetKind;
  id: string;
}

/** Target-resolution failure published on the selected-chat intent (matches
 * the chat module's `ChatIntentError`, todo 4996). */
export interface ChatTargetError {
  target: ChatTarget;
  message: string;
}

export interface ChatNavState {
  pending: ChatTarget | null;
  error: ChatTargetError | null;
  /** Navigation target todo context (todo 4996), independent from the global
   * chat-list trace filter (`traceId`). Set only when a chat is opened through
   * todo context; ordinary chat selections clear it. */
  targetTodoId: string | null;
}

export const EMPTY_CHAT_NAV: ChatNavState = { pending: null, error: null, targetTodoId: null };

export function chatTargetsEqual(
  a: ChatTarget | null | undefined,
  b: ChatTarget | null | undefined,
): boolean {
  return !!a && !!b && a.kind === b.kind && a.id === b.id;
}

/** Select a chat and unhide the chat column (FileViewer onSelectChat body). */
export function openChat(chatId: string | null, deps: OpenChatDeps): void {
  if (chatId && chatId === deps.selectedChatId) deps.bumpChatRefresh?.();
  deps.setSelectedChatId(chatId);
  deps.setChatListOpen(false);
  deps.setChatHide(false);
}

/** Filter the host chat list by trace/todo id (`chatListTraceId`). */
export function setChatTraceFilter(
  traceId: string | null,
  setChatListTraceId: (id: string | null) => void,
): void {
  setChatListTraceId(traceId);
}

/** Host -> chat artifact focus intent published whenever selectedChatId,
 * botName, the host trace filter, or the same-chat refresh counter changes
 * (D-C, pages/decision-3042-chat-shell-host-seam.md: vmName and defaultWorkDir
 * already have working shell-side fallbacks, botName did not have any path
 * until that widening; traceId added by plan-3046-right-sidebar.md R7 so the
 * right chat panel can consume the host's `chatListTraceId` through this same
 * retained channel). `refreshKey` is the host's same-chat re-selection
 * counter (todo 3715): it is omitted unless the caller passes a number, so a
 * bot or trace-filter republish is not itself a reload request.
 * `todoOpenRefreshKey` is a separate counter bumped only when a Todo row-body
 * open (`todo.open`) resolves to the chat already selected; the chat shell
 * reloads on a change of this field alone, so it never doubles with the chat
 * module's own list-row reselect signal. Same omission rule. `chatHistory`
 * (todo 4736) is the availability of the host's chat back/forward stacks, which
 * the shell header renders as its arrow pair; omitted means both disabled. */
export function publishSelectedChatIntent(
  chatId: string | null,
  botName: string | null = null,
  traceId: string | null = null,
  refreshKey?: number,
  todoOpenRefreshKey?: number,
  chatHistory?: ChatHistoryAvailability,
  pending?: ChatTarget | null,
  error?: ChatTargetError | null,
  targetTodoId?: string | null,
): void {
  setArtifactIntent("chat", {
    kind: "selected",
    chatId,
    botName,
    traceId,
    ...(typeof refreshKey === "number" ? { refreshKey } : {}),
    ...(typeof todoOpenRefreshKey === "number" ? { todoOpenRefreshKey } : {}),
    ...(chatHistory ? { chatHistory } : {}),
    ...(pending ? { pending } : {}),
    ...(error ? { error } : {}),
    ...(targetTodoId ? { targetTodoId } : {}),
    nonce: Date.now(),
  });
}

/** Publish the selected-chat intent on every selectedChatId/botName/traceId/
 * refreshKey/todoOpenRefreshKey/chatHistory/pending/error change (including
 * null). Both counters are optional and only included in the payload when they
 * are numbers; `chatHistory` must be a stable object (memoized on the stacks)
 * so a re-render does not republish the intent. `pending`/`error` are the
 * host's target-loading gate (todo 4996): omitted when cleared. Uses a layout
 * effect so the target gate reaches the chat surface before paint (todo 4996
 * r2): the old session must not paint one frame with stale header/selection. */
export function usePublishSelectedChatIntent(
  selectedChatId: string | null,
  botName: string | null = null,
  traceId: string | null = null,
  refreshKey?: number,
  todoOpenRefreshKey?: number,
  chatHistory?: ChatHistoryAvailability,
  pending?: ChatTarget | null,
  error?: ChatTargetError | null,
  targetTodoId?: string | null,
  republishKey?: number,
): void {
  useLayoutEffect(() => {
    publishSelectedChatIntent(
      selectedChatId,
      botName,
      traceId,
      refreshKey,
      todoOpenRefreshKey,
      chatHistory,
      pending,
      error,
      targetTodoId,
    );
  }, [selectedChatId, botName, traceId, refreshKey, todoOpenRefreshKey, chatHistory, pending, error, targetTodoId, republishKey]);
}

/** Parse `{ chatId }` from a host-command payload; undefined means malformed. */
export function chatIdFromPayload(payload: unknown): string | null | undefined {
  if (!payload || typeof payload !== "object") return undefined;
  const { chatId } = payload as { chatId?: unknown };
  if (chatId === null) return null;
  if (typeof chatId === "string") return chatId;
  return undefined;
}

/** Parse `{ traceId }` from a host-command payload; undefined means malformed. */
export function traceIdFromPayload(payload: unknown): string | null | undefined {
  if (!payload || typeof payload !== "object") return undefined;
  const { traceId } = payload as { traceId?: unknown };
  if (traceId === null) return null;
  if (typeof traceId === "string") return traceId;
  return undefined;
}

/**
 * Parse `{ reason }` from a `chat.cleared` payload (todo 4736). Only an
 * explicit user clear is a history step; a chat that 404s on load reports
 * `"missing"` and anything unrecognized (including an older sender that
 * passes no payload) reads as `"missing"` too, because mistaking a dead chat
 * for a navigation destroys the forward stack, while the other direction only
 * loses one convenience step until both sides are updated.
 */
export function chatClearReasonFromPayload(payload: unknown): "user" | "missing" {
  if (!payload || typeof payload !== "object") return "missing";
  const { reason } = payload as { reason?: unknown };
  return reason === "user" ? "user" : "missing";
}
