import { useCallback, useRef, useState } from "react";
import { API, authFetch } from "../api";
import { runHostCommand } from "../host/commands";

// Shared tag Manager entry action (todo 4959, tag-unified in 5051): ensure the
// fixed Manager chat for a tag (a module name equals its tag) and open it
// through the host command channel.
async function ensureManagerChat(tag: string): Promise<string | null> {
  try {
    const res = await authFetch(`${API}/api/chat/manager/ensure`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tag }),
    });
    if (!res.ok) return null;
    const data = await res.json();
    return typeof data?.chat_id === "string" && data.chat_id ? data.chat_id : null;
  } catch {
    // Keep the current module view when ensure fails.
    return null;
  }
}

export function useOpenModuleManagerChat(): {
  opening: boolean;
  open: (slug: string) => Promise<boolean>;
  prefetch: (slug: string) => void;
} {
  const [opening, setOpening] = useState(false);
  const openingRef = useRef(false);
  // In-flight (and briefly settled) ensure results by tag, so hover/focus
  // can pay the cross-region round trip before the click arrives (todo 4981).
  const prefetchRef = useRef(new Map<string, Promise<string | null>>());
  const prefetch = useCallback((tag: string) => {
    if (!tag || prefetchRef.current.has(tag)) return;
    let tracked: Promise<string | null>;
    tracked = ensureManagerChat(tag).then((chatId) => {
      if (!chatId && prefetchRef.current.get(tag) === tracked) {
        prefetchRef.current.delete(tag);
      }
      return chatId;
    });
    prefetchRef.current.set(tag, tracked);
    // A hover far ahead of the click should not leave a stale session id cached.
    window.setTimeout(() => {
      if (prefetchRef.current.get(tag) === tracked) prefetchRef.current.delete(tag);
    }, 15000);
  }, []);
  const open = useCallback(async (tag: string): Promise<boolean> => {
    if (!tag || openingRef.current) return false;
    openingRef.current = true;
    setOpening(true);
    try {
      const pending = prefetchRef.current.get(tag);
      prefetchRef.current.delete(tag);
      const chatId = await (pending ?? ensureManagerChat(tag));
      if (!chatId) return false;
      runHostCommand("chat.open", { chatId });
      return true;
    } finally {
      openingRef.current = false;
      setOpening(false);
    }
  }, []);
  return { opening, open, prefetch };
}
