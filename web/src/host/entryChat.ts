import { createContext, useContext } from "react";

// The user's live entry chat id (gateway surface, todo 5208). App provides it
// from `/api/chat/entry`; public/share views sit outside that provider and see
// null, so only the entry chat switches to the left/right bubble layout while
// every other chat keeps the single-column timeline.
export const EntryChatIdContext = createContext<string | null>(null);

export function useIsEntryChat(scopeId: string): boolean {
  const entryChatId = useContext(EntryChatIdContext);
  return entryChatId !== null && scopeId === entryChatId;
}
