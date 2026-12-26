import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useParams, useSearchParams } from "react-router";
import { API, authFetch, getToken } from "../api";
import ChatSnapshotView from "./ChatSnapshotView";
import ChatList from "./ChatList";
import FileViewer from "./FileViewer";
import PublicNoteList from "./PublicNoteList";
import PublicLinkList, { type Link } from "./PublicLinkList";
import ErrorBoundary from "./ErrorBoundary";
import { type TraceChat } from "./WaterfallChart";
import { type TodoInfo, type TodoNoteInfo } from "./TraceTodoDetail";
import { topicBadgeClass, statusBadgeClass, statusLabel } from "./badges";
import { useI18n } from "../i18n";
import { LazyActivity } from "./shell/LazyActivity";
import { useViewportWidth } from "./shell/mobileDrawers";
import { rightPanelSurfaces } from "./shell/mobileSurface";

// Reserved special-view tab for the public trace page (todo detail + waterfall +
// related links/notes). Authenticated host FileViewer no longer has this tab
// (todo 3179 H3); this permanent public tab is intentionally unchanged.
const TRACE_TAB = "trace.md";

// Per-share localStorage key so the projection's opened files / active tab /
// mode / selected chat survive a refresh without clobbering other shared traces.
const storageKey = (id: string) => `publicTrace:${id}`;

interface TraceShareResponse {
  chats: TraceChat[];
  todo_name: string | null;
  todo_status: string | null;
  todo: TodoInfo | null;
  notes?: TodoNoteInfo[];
  links?: Link[];
}

type RightPanel = "chats" | "notes" | "links";

const GithubIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 24 24" fill="currentColor"><path d="M12 0C5.37 0 0 5.37 0 12c0 5.31 3.435 9.795 8.205 11.385.6.105.825-.255.825-.57 0-.285-.015-1.23-.015-2.235-3.015.555-3.795-.735-4.035-1.41-.135-.345-.72-1.41-1.23-1.695-.42-.225-1.02-.78-.015-.795.945-.015 1.62.87 1.845 1.23 1.08 1.815 2.805 1.305 3.495.99.105-.78.42-1.305.765-1.605-2.67-.3-5.46-1.335-5.46-5.925 0-1.305.465-2.385 1.23-3.225-.12-.3-.54-1.53.12-3.18 0 0 1.005-.315 3.3 1.23.96-.27 1.98-.405 3-.405s2.04.135 3 .405c2.295-1.56 3.3-1.23 3.3-1.23.66 1.65.24 2.88.12 3.18.765.84 1.23 1.905 1.23 3.225 0 4.605-2.805 5.625-5.475 5.925.435.375.81 1.095.81 2.22 0 1.605-.015 2.895-.015 3.3 0 .315.225.69.825.57A12.02 12.02 0 0 0 24 12c0-6.63-5.37-12-12-12z"/></svg>
);

export default function PublicTraceApp() {
  const { shareId } = useParams<{ shareId: string }>();
  const [searchParams] = useSearchParams();
  const sharePassword = searchParams.get("p") || undefined;

  const { t, language } = useI18n();
  const [data, setData] = useState<TraceShareResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [passwordRequired, setPasswordRequired] = useState(false);
  const [passwordInput, setPasswordInput] = useState("");
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [verifying, setVerifying] = useState(false);
  // Password the payload was unlocked with; shared note tabs use the same gate.
  const [activePassword, setActivePassword] = useState<string | undefined>(sharePassword);

  const [selectedChatId, setSelectedChatId] = useState<string | null>(null);
  // chatHide: true → FileViewer (trace.md / note tabs) center pane; false → snapshot
  // ChatView pane. Default to FileViewer/trace.md, matching the authed app's default.
  const [chatHide, setChatHide] = useState(true);
  // FileViewer tabs: the permanent `trace.md` tab plus note tabs keyed by `share_id ?? note_id`.
  const [openFiles, setOpenFiles] = useState<string[]>([TRACE_TAB]);
  const [activeFile, setActiveFile] = useState<string>(TRACE_TAB);
  const [rightPanel, setRightPanel] = useState<RightPanel>("chats");
  const [rightPanelOpen, setRightPanelOpen] = useState(false); // mobile drawer
  const viewportWidth = useViewportWidth();
  const rightSurfaces = rightPanelSurfaces(viewportWidth, false, rightPanelOpen);
  const [linkCopied, setLinkCopied] = useState(false);
  const [idCopied, setIdCopied] = useState(false); // left-rail trace-id chip feedback
  // Tracks which shareId the current view state was hydrated for. Gates the
  // persistence write effect (never write before hydration / under a new share)
  // and ensures hydration runs once per shareId.
  const hydratedShareRef = useRef<string | null>(null);

  const fetchShare = useCallback(async (password?: string) => {
    if (!shareId) return;
    const url = `${API}/api/trace/share?share_id=${encodeURIComponent(shareId)}${password ? `&password=${encodeURIComponent(password)}` : ""}`;
    const r = await fetch(url);
    if (r.status === 401) { setPasswordRequired(true); setLoading(false); return; }
    if (r.status === 403) { setPasswordError("Wrong password"); return; }
    if (r.status === 429) { setPasswordError("Too many attempts — try again later"); return; }
    if (!r.ok) throw new Error("Shared chat not found");
    const d: TraceShareResponse = await r.json();
    setData(d);
    setActivePassword(password);
    if (d.todo && getToken()) {
      void authFetch(`${API}/api/todo/visit`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ share_id: shareId }),
      }).catch(() => undefined);
    }
    setPasswordRequired(false);
    setPasswordError(null);
    setSelectedChatId((prev) => (prev && d.chats.some((c) => c.chat_id === prev)) ? prev : (d.chats[0]?.chat_id ?? null));
    // Hydrate persisted view state once per shareId, validated against the fresh
    // payload. Malformed / absent localStorage is ignored (try/catch).
    if (hydratedShareRef.current !== shareId) {
      try {
        const raw = localStorage.getItem(storageKey(shareId));
        if (raw) {
          const saved = JSON.parse(raw);
          const validNoteIds = new Set(
            (d.notes ?? []).filter((n) => n.openable).map((n) => n.share_id ?? n.note_id),
          );
          // openFiles: always keep TRACE_TAB; plus saved note tabs that still exist.
          const savedOpen: string[] = Array.isArray(saved.openFiles) ? saved.openFiles : [];
          const keptNotes = savedOpen.filter((f) => f !== TRACE_TAB && validNoteIds.has(f));
          const nextOpen = [TRACE_TAB, ...keptNotes];
          setOpenFiles(nextOpen);
          // activeFile: restore only if it's TRACE_TAB or a kept note tab; else trace.md.
          setActiveFile(typeof saved.activeFile === "string" && nextOpen.includes(saved.activeFile) ? saved.activeFile : TRACE_TAB);
          // chatHide: restore boolean; default true.
          setChatHide(typeof saved.chatHide === "boolean" ? saved.chatHide : true);
          // selectedChatId: restore only if it still exists; else keep first-chat default.
          if (typeof saved.selectedChatId === "string" && d.chats.some((c) => c.chat_id === saved.selectedChatId)) {
            setSelectedChatId(saved.selectedChatId);
          }
        }
      } catch { /* ignore malformed / absent localStorage */ }
      hydratedShareRef.current = shareId;
    }
  }, [shareId]);

  // Persist view state under the per-shareId key whenever it changes. Gated on
  // hydration having completed for the current shareId so we never write defaults
  // before restore, nor leak one share's state into another's key.
  useEffect(() => {
    if (!shareId || hydratedShareRef.current !== shareId) return;
    try {
      localStorage.setItem(storageKey(shareId), JSON.stringify({ openFiles, activeFile, chatHide, selectedChatId }));
    } catch { /* ignore quota / disabled storage */ }
  }, [shareId, openFiles, activeFile, chatHide, selectedChatId]);

  useEffect(() => {
    if (!shareId) return;
    setLoading(true);
    setError(null);
    fetchShare(sharePassword)
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [shareId, sharePassword, fetchShare]);

  const handleRefresh = useCallback(() => {
    // Reuse whatever password unlocked the page, not just the URL one, so a
    // manually unlocked share does not re-prompt on refresh.
    fetchShare(activePassword).catch((e) => setError(e.message));
  }, [fetchShare, activePassword]);

  // Ctrl+` toggles the center FileViewer <-> ChatView, matching the authed app.
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (e.ctrlKey && e.key === "`") {
        e.preventDefault();
        setChatHide((v) => !v);
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, []);

  const onSubmitPassword = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!passwordInput || verifying) return;
    setVerifying(true);
    setPasswordError(null);
    try {
      await fetchShare(passwordInput);
    } catch (err) {
      setPasswordError(err instanceof Error ? err.message : "Error");
    } finally {
      setVerifying(false);
    }
  };

  const noteMeta = useMemo(() => {
    const m: Record<string, { note_id: string; content_key: string; front_matter?: Record<string, unknown> | null }> = {};
    for (const n of data?.notes ?? []) {
      m[n.share_id ?? n.note_id] = { note_id: n.note_id, content_key: n.content_key, front_matter: n.front_matter };
    }
    return m;
  }, [data]);

  const openNote = useCallback((note: TodoNoteInfo) => {
    // No snapshot on either side → not openable (graceful no-op).
    if (!note.openable) return;
    const key = note.share_id ?? note.note_id;
    setOpenFiles((prev) => prev.includes(key) ? prev : [...prev, key]);
    setActiveFile(key);
    setChatHide(true);
    setRightPanelOpen(false);
  }, []);

  const closeFile = useCallback((file: string) => {
    if (file === TRACE_TAB) return; // the trace.md tab is permanent
    setOpenFiles((prev) => {
      const idx = prev.indexOf(file);
      const next = prev.filter((s) => s !== file);
      setActiveFile((cur) => cur !== file ? cur : next[Math.min(idx, next.length - 1)] ?? TRACE_TAB);
      return next;
    });
  }, []);

  const selectChat = useCallback((chatId: string) => {
    setSelectedChatId(chatId);
    setChatHide(false);
    setRightPanelOpen(false);
  }, []);

  if (loading) {
    return (
      <div className="h-dvh flex items-center justify-center bg-sol-base03">
        <span className="text-sol-base01 text-sm">{t("public.loading")}</span>
      </div>
    );
  }

  if (passwordRequired) {
    return (
      <div className="h-dvh flex items-center justify-center bg-sol-base03 px-4">
        <form onSubmit={onSubmitPassword} className="w-full max-w-sm flex flex-col gap-3">
          <span className="text-sol-base01 text-sm">{t("public.passwordProtected")}</span>
          <input
            type="password"
            autoFocus
            value={passwordInput}
            onChange={(e) => setPasswordInput(e.target.value)}
            placeholder={t("public.passwordPlaceholder")}
            className="w-full px-3 py-2 bg-sol-base02 text-sol-base1 rounded text-sm outline-none"
          />
          {passwordError && <span className="text-sol-red text-xs">{passwordError}</span>}
          <button
            type="submit"
            disabled={verifying || !passwordInput}
            className="px-3 py-2 bg-sol-blue text-sol-base03 rounded text-sm font-semibold cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {verifying ? "..." : t("public.unlock")}
          </button>
        </form>
      </div>
    );
  }

  if (error || !data) {
    return (
      <div className="h-dvh flex items-center justify-center bg-sol-base03">
        <span className="text-sol-red text-sm">{error || t("public.failedToLoad")}</span>
      </div>
    );
  }

  const selectedChat = data.chats.find((c) => c.chat_id === selectedChatId);
  const skills = [...new Set(data.chats.map((c) => (c.skill && c.skill.trim()) || c.role || "").filter(Boolean))];

  const modeBtnClass = (active: boolean) =>
    `p-1.5 sm:p-1 rounded cursor-pointer ${active ? "text-sol-base1 bg-sol-base02" : "text-sol-base01 hover:text-sol-base1"}`;
  const tabBtnClass = (active: boolean) =>
    `px-2 py-1 text-[0.65rem] rounded cursor-pointer ${active ? "text-sol-base1 bg-sol-base02" : "text-sol-base01 hover:text-sol-base1"}`;

  const rightPanelBody = (
    <div className="h-full min-h-0 flex flex-col">
      <div className="flex items-center gap-1 px-2 py-2 border-b border-sol-base02 shrink-0">
        <button onClick={() => setRightPanel("chats")} className={tabBtnClass(rightPanel === "chats")} title={t("public.chatsTab")}>
          <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
        </button>
        <button onClick={() => setRightPanel("notes")} className={tabBtnClass(rightPanel === "notes")} title={t("public.notesTab")}>
          <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/><polyline points="10 9 9 9 8 9"/></svg>
        </button>
        <button onClick={() => setRightPanel("links")} className={tabBtnClass(rightPanel === "links")} title={t("public.linksTab")}>
          <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>
        </button>
        <button onClick={handleRefresh} className="ml-auto p-1 text-sol-base01 hover:text-sol-base1 rounded cursor-pointer" title={t("public.refresh")}>
          <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>
        </button>
        <button onClick={() => setRightPanelOpen(false)} className="md:hidden p-1 text-sol-base01 hover:text-sol-base1 rounded cursor-pointer" title={t("public.close")}>
          <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
        </button>
      </div>
      <div className="flex-1 min-h-0 overflow-hidden">
        {rightPanel === "chats" ? (
          <ChatList
            isLoggedIn={false}
            hideFilters
            items={data.chats}
            selectedChatId={selectedChatId}
            onSelectChat={(id) => { if (id) selectChat(id); }}
          />
        ) : rightPanel === "notes" ? (
          <PublicNoteList
            items={data.notes ?? []}
            onSelectNote={openNote}
          />
        ) : (
          <PublicLinkList items={data.links ?? []} />
        )}
      </div>
    </div>
  );

  return (
    <ErrorBoundary className="h-dvh">
    <div className="h-dvh flex flex-col overflow-hidden bg-sol-base03">
      {/* Full-width page header: centered todo title + badges, above the center|right split */}
      <div className="flex flex-wrap items-center justify-center gap-1.5 px-2 pt-2.5 pb-2 bg-sol-base03 shrink-0">
        <span className="text-sol-base1 text-sm font-medium truncate">{data.todo_name || t("public.chatMode")}</span>
        {data.todo_status && <span className={`text-[0.6rem] px-1 rounded ${statusBadgeClass(data.todo_status)}`}>{statusLabel(data.todo_status, language)}</span>}
        <div className="flex flex-wrap gap-0.5">
          {skills.map((s) => <span key={s} className={`text-[0.6rem] ${topicBadgeClass(s)}`}>{s}</span>)}
        </div>
      </div>
      <div className="flex flex-1 min-h-0">
        {/* Left rail (desktop only) — balances the right panel; presentational, all
            from the existing share payload (no fetch). Hidden on mobile. */}
        <aside className="hidden md:flex flex-col shrink-0 w-[230px] border-r border-sol-base02 bg-sol-base03 overflow-y-auto">
          <div className="flex flex-col gap-4 px-4 py-4 flex-1 min-h-0">
            {/* Brand */}
            <div>
              <div className="text-sol-base1 font-semibold text-base leading-tight">y-agent</div>
              <div className="text-sol-base01 text-xs">{t("public.sharedChat")}</div>
            </div>
            {/* Trace meta: copyable #todo_id chip + status badge */}
            {(data.todo?.todo_id || data.todo_status) && (
              <div className="flex flex-wrap items-center gap-1.5">
                {data.todo?.todo_id && (
                  <button
                    onClick={() => { navigator.clipboard.writeText(data.todo!.todo_id); setIdCopied(true); setTimeout(() => setIdCopied(false), 1500); }}
                    className={`font-mono text-[0.7rem] px-2 py-0.5 rounded cursor-pointer ${idCopied ? "bg-sol-green text-sol-base03" : "bg-sol-base02 text-sol-base01 hover:text-sol-base1"}`}
                    title={t("public.copyTodoId")}
                  >
                    {idCopied ? t("share.copiedBang") : `#${data.todo.todo_id}`}
                  </button>
                )}
                {data.todo_status && <span className={`text-[0.6rem] px-1 rounded ${statusBadgeClass(data.todo_status)}`}>{statusLabel(data.todo_status, language)}</span>}
              </div>
            )}
            {/* Optional blurb from the todo description */}
            {data.todo?.desc && (
              <p className="text-sol-base01 text-xs leading-snug line-clamp-3">{data.todo.desc}</p>
            )}
            {/* Counts row */}
            <div className="text-sol-base01 text-xs">
              {t("public.counts", { chats: data.chats.length, notes: data.notes?.length ?? 0, links: data.links?.length ?? 0 })}
            </div>
            {/* Bottom: GitHub link + attribution */}
            <div className="mt-auto flex flex-col gap-1.5">
              <a href="https://github.com/luohy15/y-agent" target="_blank" rel="noopener noreferrer" className="flex items-center gap-2 text-sol-base01 hover:text-sol-base1 text-xs">
                <GithubIcon /><span>GitHub</span>
              </a>
              <span className="text-sol-base01 text-[0.65rem]">{t("public.poweredBy")}</span>
            </div>
          </div>
        </aside>
        {/* Center column */}
        <div className="flex-1 flex flex-col min-w-0 min-h-0">
          {/* Toolbar: mode switcher (left) + mobile right-panel toggle (right) */}
          <div className="flex items-center gap-1 px-2 py-2 bg-sol-base03 shrink-0 border-b border-sol-base02">
            <button onClick={() => setChatHide(true)} className={modeBtnClass(chatHide)} title={t("public.notesMode")}>
              <svg className="w-4 h-4 sm:w-3.5 sm:h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" /><polyline points="14 2 14 8 20 8" /><line x1="16" y1="13" x2="8" y2="13" /><line x1="16" y1="17" x2="8" y2="17" /><polyline points="10 9 9 9 8 9" /></svg>
            </button>
            <button onClick={() => setChatHide(false)} className={modeBtnClass(!chatHide)} title={t("public.chatMode")}>
              <svg className="w-4 h-4 sm:w-3.5 sm:h-3.5" viewBox="0 0 16 16" fill="currentColor"><path d="M2 2a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2.586l1.707 1.707a1 1 0 0 0 1.414 0L9.414 14H14a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H2zm2 3h8v1H4V5zm0 3h6v1H4V8z"/></svg>
            </button>
            {/* Mobile right-panel toggle */}
            <button onClick={() => setRightPanelOpen(true)} className="md:hidden ml-auto p-1.5 text-sol-base01 hover:text-sol-base1 bg-sol-base02 rounded cursor-pointer" title={t("public.chatsAndContext")}>
              <svg className="w-4 h-4" viewBox="0 0 16 16" fill="currentColor"><path d="M2 2a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2.586l1.707 1.707a1 1 0 0 0 1.414 0L9.414 14H14a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H2z"/></svg>
            </button>
          </div>
          {/* Center two-mode pane: each mode mounts on first activation and
              pauses effects while hidden (todo 5083). */}
          <div className="flex-1 min-w-0 min-h-0 flex flex-col overflow-hidden relative">
            {/* FileViewer (trace.md + note tabs), shown when chatHide */}
            <div className={`absolute inset-0 ${chatHide ? "" : "hidden"}`}>
              <LazyActivity active={chatHide}>
                <FileViewer
                  mode="public"
                  openFiles={openFiles}
                  activeFile={activeFile}
                  onSelectFile={(s) => setActiveFile(s)}
                  onCloseFile={closeFile}
                  onReorderFiles={setOpenFiles}
                  noteMeta={noteMeta}
                  traceData={data}
                  shareId={shareId}
                  sharePassword={activePassword}
                  onSelectChat={selectChat}
                  onOpenNote={openNote}
                />
              </LazyActivity>
            </div>
            {/* Snapshot chat, shown when !chatHide */}
            <div className={`absolute inset-0 flex flex-col ${chatHide ? "hidden" : ""}`}>
              <LazyActivity active={!chatHide}>
                {selectedChat ? (
                  <ChatSnapshotView
                    key={selectedChat.chat_id}
                    chatId={selectedChat.chat_id}
                    messages={(selectedChat.messages as unknown[]) || []}
                    onRefresh={handleRefresh}
                  />
                ) : (
                  <div className="flex-1 flex items-center justify-center text-sol-base01 text-sm italic">{t("public.noChatSelected")}</div>
                )}
              </LazyActivity>
            </div>
          </div>
        </div>
        {/* Right panel (desktop) */}
        <div className="hidden md:flex shrink-0 border-l border-sol-base02 bg-sol-base03 overflow-hidden flex-col w-[260px]">
          {rightSurfaces.desktopPaneMounted && (
            <LazyActivity active={rightSurfaces.desktopPaneActive}>{rightPanelBody}</LazyActivity>
          )}
        </div>
        {/* Right panel (mobile drawer) */}
        {rightSurfaces.mobileDrawerActive && (
          <div className="fixed inset-0 bg-black/40 z-20 md:hidden" onClick={() => setRightPanelOpen(false)} />
        )}
        <div className={`fixed inset-y-0 right-0 z-30 transform transition-transform duration-200 md:hidden shrink-0 border-l border-sol-base02 bg-sol-base03 overflow-hidden flex flex-col w-[280px] max-w-[85vw] ${rightPanelOpen ? "translate-x-0" : "translate-x-full"}`}>
          {rightSurfaces.mobileDrawerMounted && (
            <LazyActivity active={rightSurfaces.mobileDrawerActive}>{rightPanelBody}</LazyActivity>
          )}
        </div>
      </div>
      {/* Footer */}
      <div className="shrink-0 px-6 py-2 flex items-center justify-center gap-3 border-t border-sol-base02">
        <button
          onClick={() => { navigator.clipboard.writeText(window.location.href); setLinkCopied(true); setTimeout(() => setLinkCopied(false), 1500); }}
          className={`font-mono cursor-pointer px-2 py-0.5 rounded text-[0.7rem] font-semibold ${linkCopied ? "bg-sol-green text-sol-base03" : "bg-sol-base02 text-sol-base01"}`}
        >
          {linkCopied ? t("share.copiedBang") : t("share.share")}
        </button>
        <a href="https://github.com/luohy15/y-agent" target="_blank" rel="noopener noreferrer" className="flex items-center text-sol-base01 hover:text-sol-base1">
          <GithubIcon />
        </a>
      </div>
    </div>
    </ErrorBoundary>
  );
}
