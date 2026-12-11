// Chat view back/forward stacks (todo 4736). The chat shell header renders the
// same chevron pair as the file viewer's tab strip, but only the host sees
// every chat-selection path, so the stacks live here beside `fileWorkspace.ts`'s
// `TabHistory`. Session-scoped, one pair per browser tab: kept in App state, not
// persisted, and it dies with the reload (R5).

/** One conversation shown in the chat surface; `null` is the empty new-chat
 * composer, which is itself a step (R3/R6). */
export type ChatHistoryEntry = string | null;

export interface ChatHistory {
  back: ChatHistoryEntry[];
  forward: ChatHistoryEntry[];
}

/** Availability of both arrows, published to the chat shell through the
 * selected-chat intent. It never depends on a loading state (R8). */
export interface ChatHistoryAvailability {
  back: boolean;
  forward: boolean;
}

/** Cap on entries per stack; oldest entries drop first, same as the file
 * viewer (R5). */
export const CHAT_HISTORY_DEPTH_CAP = 32;

export const EMPTY_CHAT_HISTORY: ChatHistory = { back: [], forward: [] };

export function chatHistoryAvailability(history: ChatHistory): ChatHistoryAvailability {
  return { back: history.back.length > 0, forward: history.forward.length > 0 };
}

/**
 * Record a navigation step from `current` to `next`. Reselecting the chat
 * already shown is not a step (R4), and any step clears forward so back and
 * forward stay symmetric.
 */
export function recordChatStep(
  history: ChatHistory,
  current: ChatHistoryEntry,
  next: ChatHistoryEntry,
): ChatHistory {
  if (current === next) return history;
  return {
    back: [...history.back, current].slice(-CHAT_HISTORY_DEPTH_CAP),
    forward: [],
  };
}

/**
 * R6: a chat created from the empty composer replaces that entry in place
 * instead of pushing it, so back from the new chat returns to the chat the
 * user came from rather than to the empty composer. The stacks hold no entry
 * for the shown conversation, so replacing it means "record nothing here";
 * only a stale forward list is dropped (a new conversation was reached).
 */
export function replaceChatEntry(history: ChatHistory): ChatHistory {
  return history.forward.length === 0 ? history : { ...history, forward: [] };
}

/**
 * Step one entry back or forward: the current conversation moves onto the
 * opposite stack. Returns null when that direction has nothing to step to.
 */
export function stepChatHistory(
  history: ChatHistory,
  current: ChatHistoryEntry,
  direction: "back" | "forward",
): { history: ChatHistory; chatId: ChatHistoryEntry } | null {
  const source = direction === "back" ? history.back : history.forward;
  if (source.length === 0) return null;
  const target = source[source.length - 1];
  const remaining = source.slice(0, -1);
  const destination = direction === "back" ? history.forward : history.back;
  const nextDestination = [...destination, current].slice(-CHAT_HISTORY_DEPTH_CAP);
  return {
    history: direction === "back"
      ? { back: remaining, forward: nextDestination }
      : { back: nextDestination, forward: remaining },
    chatId: target,
  };
}
