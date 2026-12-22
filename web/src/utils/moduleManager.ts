import { useCallback, useRef, useState } from "react";
import { API, authFetch } from "../api";
import { runHostCommand } from "../host/commands";

// Shared module Manager entry action (todo 4959): ensure the fixed Manager
// chat for a module slug and open it through the host command channel.
async function ensureModuleManagerChat(slug: string): Promise<string | null> {
  try {
    const res = await authFetch(`${API}/api/chat/manager/ensure`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ identity: slug }),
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
  open: (slug: string) => Promise<void>;
  prefetch: (slug: string) => void;
} {
  const [opening, setOpening] = useState(false);
  const openingRef = useRef(false);
  // In-flight (and briefly settled) ensure results by slug, so hover/focus
  // can pay the cross-region round trip before the click arrives (todo 4981).
  const prefetchRef = useRef(new Map<string, Promise<string | null>>());
  const prefetch = useCallback((slug: string) => {
    if (!slug || prefetchRef.current.has(slug)) return;
    let tracked: Promise<string | null>;
    tracked = ensureModuleManagerChat(slug).then((chatId) => {
      if (!chatId && prefetchRef.current.get(slug) === tracked) {
        prefetchRef.current.delete(slug);
      }
      return chatId;
    });
    prefetchRef.current.set(slug, tracked);
    // A hover far ahead of the click should not leave a stale session id cached.
    window.setTimeout(() => {
      if (prefetchRef.current.get(slug) === tracked) prefetchRef.current.delete(slug);
    }, 15000);
  }, []);
  const open = useCallback(async (slug: string) => {
    if (!slug || openingRef.current) return;
    openingRef.current = true;
    setOpening(true);
    try {
      const pending = prefetchRef.current.get(slug);
      prefetchRef.current.delete(slug);
      const chatId = await (pending ?? ensureModuleManagerChat(slug));
      if (chatId) runHostCommand("chat.open", { chatId });
    } finally {
      openingRef.current = false;
      setOpening(false);
    }
  }, []);
  return { opening, open, prefetch };
}
