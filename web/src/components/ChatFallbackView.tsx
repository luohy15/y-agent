// Degraded host chat surface (plan-3042-chatview.md D1f / V4). Read + send only:
// snapshot + live SSE over host `/api/chat/messages`, HostMessageView, and a
// plain send box posting `/api/chat/message`. No steer / export / TOC / share
// chrome. Used when the module shell is disabled or fails to load.
import { useCallback, useEffect, useRef, useState } from "react";
import { API, authFetch, getToken } from "../api";
import { runHostCommand } from "../host/commands";
import { useArtifactIntent } from "../host/intents";
import { useReaderLayout } from "../host/readerLayout";
import { useI18n } from "../i18n";
import { enterIsImeConfirm, usesNewlineOnEnter } from "./enter-policy";
import HostMessageView, {
  filterTrailingEmptyAssistantMessages,
  parseChatMessages,
  parseRawChatMessage,
  type HostMessage,
} from "./HostMessageView";

interface ChatFallbackViewProps {
  chatId: string | null;
  vmName?: string | null;
  botName?: string | null;
  onChatCreated?: (chatId: string) => void;
}

interface FallbackTarget {
  kind: "todo" | "chat";
  id: string;
}

interface FallbackChatIntent {
  kind?: string;
  pending?: FallbackTarget | null;
  error?: { target?: FallbackTarget | null; message?: string } | null;
  targetTodoId?: string | null;
}

function parseFallbackTarget(raw: unknown): FallbackTarget | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as { kind?: unknown; id?: unknown };
  if ((obj.kind !== "todo" && obj.kind !== "chat") || typeof obj.id !== "string" || !obj.id) return null;
  return { kind: obj.kind, id: obj.id };
}

function fallbackTargetLabel(target: FallbackTarget): string {
  return target.kind === "todo" ? `#${target.id}` : `chat ${target.id.slice(0, 8)}`;
}

export default function ChatFallbackView({
  chatId,
  vmName,
  botName,
  onChatCreated,
}: ChatFallbackViewProps) {
  const { t } = useI18n();
  const intent = useArtifactIntent<FallbackChatIntent>("chat");
  const pendingTarget = intent?.kind === "selected"
    ? parseFallbackTarget(intent.pending)
    : null;
  const rawError = intent?.kind === "selected" && intent.error && typeof intent.error === "object"
    ? intent.error
    : null;
  const intentError = rawError
    ? {
      target: parseFallbackTarget(rawError.target),
      message: typeof rawError.message === "string" ? rawError.message.trim() : "",
    }
    : null;
  const navBusy = Boolean(pendingTarget || intentError);
  // While a host target resolves or failed, mask the old conversation and
  // never load/send against it (todo 4996 fallback parity with the shell).
  const activeChatId = navBusy ? null : chatId;
  const [messages, setMessages] = useState<HostMessage[]>([]);
  const [completed, setCompleted] = useState(false);
  const [loadedChatId, setLoadedChatId] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  // Only the main entry chat accepts input (todo 5200). Fail closed to no
  // composer until the chat detail confirms `role === "entry"`.
  const [isEntryChat, setIsEntryChat] = useState(false);
  // Drafts stay per chat id ("" is the empty new-chat composer), so switching
  // chats never carries one conversation's draft into another (todo 4996).
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);
  const composingRef = useRef(false);
  const esRef = useRef<EventSource | null>(null);
  const chatIdRef = useRef(chatId);
  chatIdRef.current = chatId;
  const activeChatIdRef = useRef(activeChatId);
  activeChatIdRef.current = activeChatId;
  const navBusyRef = useRef(navBusy);
  navBusyRef.current = navBusy;
  const idxRef = useRef(0);
  const scrollRef = useRef<HTMLDivElement>(null);
  const displayMessages = filterTrailingEmptyAssistantMessages(messages);
  const draftKey = chatId ?? "";
  const draft = drafts[draftKey] ?? "";
  const setDraft = useCallback((value: string) => {
    setDrafts((prev) => ({ ...prev, [draftKey]: value }));
  }, [draftKey]);

  const addMessage = useCallback((msg: HostMessage) => {
    setMessages((prev) => [...prev, msg]);
  }, []);

  const updateToolMessage = useCallback((toolCallId: string, updates: Partial<HostMessage>) => {
    setMessages((prev) =>
      prev.map((m) => (m.toolCallId === toolCallId ? { ...m, ...updates } : m)),
    );
  }, []);

  const connectSSE = useCallback(
    (id: string, fromIndex: number) => {
      if (esRef.current) esRef.current.close();
      setCompleted(false);

      const token = getToken();
      const tokenParam = token ? `&token=${encodeURIComponent(token)}` : "";
      const es = new EventSource(
        `${API}/api/chat/messages?chat_id=${id}&last_index=${fromIndex}${tokenParam}`,
      );
      esRef.current = es;

      const handleMessage = (raw: string) => {
        if (activeChatIdRef.current !== id) return;
        try {
          const evt = JSON.parse(raw);
          idxRef.current = (evt.index ?? idxRef.current) + 1;
          for (const m of parseRawChatMessage(evt)) {
            if ((m.role === "tool_result" || m.role === "tool_denied") && m.toolCallId) {
              updateToolMessage(m.toolCallId, {
                role: m.role,
                content: m.content,
                ...(m.toolName ? { toolName: m.toolName } : {}),
                ...(m.arguments ? { arguments: m.arguments } : {}),
              });
            } else {
              addMessage(m);
            }
          }
        } catch {
          /* ignore malformed SSE frames */
        }
      };

      es.addEventListener("message", (e) => handleMessage(e.data));
      for (const t of ["text", "tool_use", "tool_result"]) {
        es.addEventListener(t, (e) => handleMessage((e as MessageEvent).data));
      }
      es.addEventListener("done", () => {
        if (activeChatIdRef.current !== id) {
          es.close();
          if (esRef.current === es) esRef.current = null;
          return;
        }
        setCompleted(true);
        es.close();
        if (esRef.current === es) esRef.current = null;
        authFetch(`${API}/api/chat/messages/snapshot?chat_id=${encodeURIComponent(id)}`)
          .then((r) => r.json())
          .then((data) => {
            if (activeChatIdRef.current !== id) return;
            const rawMessages = data.messages || [];
            setMessages(parseChatMessages(rawMessages));
            idxRef.current = rawMessages.length;
          })
          .catch(() => {});
      });
      es.addEventListener("error", () => {});
    },
    [addMessage, updateToolMessage],
  );

  useEffect(() => {
    if (!activeChatId) {
      setMessages([]);
      setCompleted(false);
      setLoadedChatId(null);
      setLoadError(null);
      setIsEntryChat(false);
      idxRef.current = 0;
      return;
    }
    const loadingId = activeChatId;
    setMessages([]);
    setCompleted(false);
    setLoadedChatId(null);
    setLoadError(null);
    setIsEntryChat(false);
    idxRef.current = 0;
    let cancelled = false;

    authFetch(`${API}/api/chat/messages/snapshot?chat_id=${encodeURIComponent(loadingId)}`)
      .then(async (r) => {
        if (r.status === 404 || r.status === 403) {
          // A restored chat that no longer exists (or is no longer accessible)
          // degrades silently to no selection; never fall through to SSE or an
          // error surface (todo 4468).
          if (!cancelled && activeChatIdRef.current === loadingId) {
            setMessages([]);
            setCompleted(false);
            setLoadedChatId(null);
            idxRef.current = 0;
            runHostCommand("chat.cleared", {});
          }
          return null;
        }
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json();
      })
      .then((data) => {
        if (!data || cancelled || activeChatIdRef.current !== loadingId) return;
        setMessages(parseChatMessages(data.messages || []));
        idxRef.current = data.messages?.length ?? 0;
        if (data.interrupted) {
          setCompleted(true);
        } else if (data.running) {
          connectSSE(loadingId, idxRef.current);
        } else if ((data.messages?.length ?? 0) > 0) {
          setCompleted(true);
        }
        setLoadedChatId(loadingId);
        const detailRole = typeof data.detail?.role === "string" ? data.detail.role : null;
        if (detailRole !== null) {
          setIsEntryChat(detailRole === "entry");
        } else {
          // Older snapshot payloads may omit the detail block; ask
          // /api/chat/detail and stay fail-closed until the role is confirmed.
          authFetch(`${API}/api/chat/detail?chat_id=${encodeURIComponent(loadingId)}`)
            .then((r) => (r.ok ? r.json() : null))
            .then((detailData) => {
              if (cancelled || activeChatIdRef.current !== loadingId) return;
              setIsEntryChat(detailData?.role === "entry");
            })
            .catch(() => {});
        }
      })
      .catch((err: unknown) => {
        // Load failure stays a failure: never connect SSE or release sending,
        // and expose a retry that keeps the per-chat draft (todo 4996).
        if (cancelled || activeChatIdRef.current !== loadingId) return;
        setLoadedChatId(null);
        setLoadError(err instanceof Error && err.message ? err.message : t("chat.shell.loadFailed"));
      });

    return () => {
      cancelled = true;
      if (esRef.current) {
        esRef.current.close();
        esRef.current = null;
      }
    };
  }, [activeChatId, connectSSE, reloadKey, t]);

  const send = useCallback(async () => {
    if (navBusy || navBusyRef.current || loadError) return;
    const targetChatId = activeChatId;
    const key = targetChatId ?? "";
    const text = (drafts[key] ?? "").trim();
    if (!text || sending || sendingRef.current) return;
    // Sending is gated on the loaded conversation for an existing chat; the
    // empty composer (chatId null) creates a new chat without a load step.
    if (targetChatId && loadedChatId !== targetChatId) return;
    sendingRef.current = true;
    setSending(true);
    try {
      if (!targetChatId) {
        if (!onChatCreated) return;
        const res = await authFetch(`${API}/api/chat`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            prompt: text,
            ...(vmName ? { vm_name: vmName } : {}),
            ...(botName ? { bot_name: botName } : {}),
          }),
        });
        if (!res.ok) return;
        const data = await res.json();
        setDrafts((prev) => (prev[key] ? { ...prev, [key]: "" } : prev));
        onChatCreated(data.chat_id);
        return;
      }
      const res = await authFetch(`${API}/api/chat/message`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          chat_id: targetChatId,
          prompt: text,
          ...(vmName ? { vm_name: vmName } : {}),
          ...(botName ? { bot_name: botName } : {}),
        }),
      });
      if (!res.ok) return;
      // Leave the draft when the send fails so the user can retry (todo 4996).
      setDrafts((prev) => (prev[key] ? { ...prev, [key]: "" } : prev));
      // A send that resolves after the user switched chats (or a target gate
      // became active) must not connect the old chat's SSE into the new view.
      if (activeChatIdRef.current !== targetChatId || navBusyRef.current) return;
      connectSSE(targetChatId, idxRef.current);
    } catch {
      // Leave the draft. Callers already ignore non-OK responses; a rejected
      // fetch must release the same-tick lock without a second post.
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  }, [drafts, sending, activeChatId, loadedChatId, loadError, navBusy, vmName, botName, onChatCreated, connectSSE]);

  const { expanded: readerExpanded } = useReaderLayout();
  const chatLoading = Boolean(activeChatId) && loadedChatId !== activeChatId;

  const composer = (
    <div className="mx-4 border-t border-sol-base02 shrink-0">
      <div className="flex items-start px-2 py-1.5 border-b border-sol-base02">
        <span className="text-sm text-sol-base1 font-mono mr-2 select-none leading-[1.4]">
          &gt;
        </span>
        <textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onCompositionStart={() => { composingRef.current = true; }}
          onCompositionEnd={() => { composingRef.current = false; }}
          onKeyDown={(e) => {
            const submit = e.key === "Enter" && !e.shiftKey && !enterIsImeConfirm(e, composingRef.current) && !usesNewlineOnEnter();
            if (submit) {
              e.preventDefault();
              void send();
            }
          }}
          enterKeyHint="enter"
          rows={1}
          disabled={sending || chatLoading}
          placeholder={chatId ? t("chatFallback.sendMessage") : t("chatFallback.startChat")}
          className="flex-1 min-w-0 bg-transparent text-sol-base1 text-sm font-mono outline-none resize-none leading-[1.4] placeholder:text-sol-base1 disabled:opacity-50"
        />
        <button
          type="button"
          aria-label={t("chatFallback.send")}
          onClick={() => void send()}
          disabled={sending || chatLoading || !draft.trim()}
          className="ml-2 self-center h-5 max-h-5 px-2 leading-none bg-sol-base1 text-sol-base03 rounded text-xs font-semibold cursor-pointer disabled:opacity-40 disabled:cursor-default shrink-0 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sol-base1"
        >
          {sending ? "…" : t("chatFallback.send")}
        </button>
      </div>
    </div>
  );

  const readOnlyFooter = (
    <div className="mx-4 border-t border-sol-base02 shrink-0">
      <div className="px-2 py-2 text-xs text-sol-base1">
        {t("chat.shell.entryOnlyInput")}
      </div>
    </div>
  );

  const showComposer = Boolean(activeChatId) && isEntryChat;
  const footer = showComposer ? composer : activeChatId ? readOnlyFooter : null;

  const degradedBanner = (
    <div className="px-3 py-1 text-xs font-mono text-sol-base1 border-b border-sol-base02 bg-sol-base03 shrink-0">
      Degraded chat (module shell unavailable)
    </div>
  );

  if (navBusy) {
    const activeTarget = pendingTarget ?? intentError?.target ?? null;
    return (
      <div className="flex-1 flex flex-col min-w-0 min-h-0 overflow-x-hidden h-full">
        {degradedBanner}
        <div
          className="flex-1 flex flex-col items-center justify-center gap-2 p-4 text-center"
          role={intentError ? "alert" : "status"}
          aria-live="polite"
        >
          {activeTarget && (
            <span className="font-mono text-xs text-sol-base1" title={activeTarget.id}>
              {fallbackTargetLabel(activeTarget)}
            </span>
          )}
          {intentError ? (
            <>
              <p className="text-sm text-sol-base1 break-words max-w-xl">
                {t("chat.shell.loadFailed")}
              </p>
              {intentError.message && (
                <p className="text-xs text-sol-base1 break-words max-w-xl">{intentError.message}</p>
              )}
              {intentError.target && (
                <button
                  type="button"
                  onClick={() => {
                    const target = intentError.target;
                    if (!target) return;
                    if (target.kind === "todo") runHostCommand("todo.open", { todoId: target.id });
                    else runHostCommand("chat.open", { chatId: target.id });
                  }}
                  className="px-2.5 py-1 text-xs font-semibold rounded bg-sol-base02/50 text-sol-base1 hover:underline cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sol-blue"
                >
                  {t("trace.retry")}
                </button>
              )}
            </>
          ) : (
            <p className="text-sm text-sol-base1">
              {pendingTarget
                ? t("chat.shell.opening", { target: fallbackTargetLabel(pendingTarget) })
                : t("chat.shell.loadingConversation", { id: (chatId ?? "").slice(0, 8) })}
            </p>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="flex-1 flex flex-col min-w-0 min-h-0 overflow-x-hidden h-full">
      {degradedBanner}
      {loadError && activeChatId ? (
        <div className="flex-1 flex flex-col items-center justify-center gap-2 p-4 text-center" role="alert">
          <p className="text-sm text-sol-base1 break-words max-w-xl">{t("chat.shell.loadFailed")}</p>
          <p className="text-xs text-sol-base1 break-words max-w-xl">{loadError}</p>
          <button
            type="button"
            onClick={() => { setLoadError(null); setReloadKey((k) => k + 1); }}
            className="px-2.5 py-1 text-xs font-semibold rounded bg-sol-base02/50 text-sol-base1 hover:underline cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sol-blue"
          >
            {t("trace.retry")}
          </button>
        </div>
      ) : activeChatId ? (
        <div className="flex-1 flex min-h-0 relative">
          <HostMessageView
            messages={displayMessages}
            running={!completed}
            scopeId={activeChatId}
            scrollContainerRef={scrollRef}
          />
        </div>
      ) : (
        <div
          className="flex-1 flex flex-col items-center justify-center gap-2 p-4 text-center"
          role="status"
          aria-live="polite"
        >
          <p className="text-sm text-sol-base1 break-words max-w-xl">
            {t("chat.shell.entryOnlyEmpty")}
          </p>
        </div>
      )}
      {/* Expanded reading column (todo 4689): the composer follows the same
          measure as the chat module footer; its mx-4 inset stays inside. */}
      {footer && (readerExpanded ? <div className="y-reading-column">{footer}</div> : footer)}
    </div>
  );
}
