import { useCallback, useRef, useState } from "react";
import { API, authFetch } from "../api";
import { runHostCommand } from "../host/commands";

// Shared module Manager entry action (todo 4959): ensure the fixed Manager
// chat for a module slug and open it through the host command channel.
export async function openModuleManagerChat(slug: string): Promise<void> {
  try {
    const res = await authFetch(`${API}/api/chat/manager/ensure`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ identity: slug }),
    });
    if (!res.ok) return;
    const data = await res.json();
    if (data?.chat_id) runHostCommand("chat.open", { chatId: data.chat_id });
  } catch {
    // Keep the current module view when ensure fails.
  }
}

export function useOpenModuleManagerChat(): { opening: boolean; open: (slug: string) => Promise<void> } {
  const [opening, setOpening] = useState(false);
  const openingRef = useRef(false);
  const open = useCallback(async (slug: string) => {
    if (!slug || openingRef.current) return;
    openingRef.current = true;
    setOpening(true);
    try {
      await openModuleManagerChat(slug);
    } finally {
      openingRef.current = false;
      setOpening(false);
    }
  }, []);
  return { opening, open };
}
