import { useState, useCallback, useRef, useEffect } from "react";
import useSWR from "swr";
import useSWRInfinite from "swr/infinite";
import { API, jsonFetcher as fetcher } from "../api";
import { TRACE_BADGE, CHAT_BADGE, topicBadgeClass, roleLabel, chatDisplayTitle } from "./badges";
import { ListEmpty, ListError, ListLoading } from "./ListStates";
import { formatDate, formatTime, useI18n } from "../i18n";
import { entryShortcutLabel } from "../utils/platform";

interface Chat {
  chat_id: string;
  title?: string;
  created_at?: string;
  updated_at?: string;
  role?: string;
  trace_id?: string;
  routine_id?: string;
  routine_name?: string;
  skill?: string;
  bot_name?: string;
  status?: string;
}

interface ChatListProps {
  isLoggedIn: boolean;
  selectedChatId: string | null;
  onSelectChat: (id: string | null) => void;
  refreshKey?: number;
  traceId?: string | null;
  onClearTraceId?: () => void;
  onSelectTrace?: (traceId: string) => void;
  hideFilters?: boolean;
  routineName?: string | null;
  onClearRoutineName?: () => void;
  routineOnly?: boolean;
  onToggleRoutineOnly?: () => void;
  onClearRoutineOnly?: () => void;
  // Injected-data path (public trace projection): when `items` is supplied and the
  // viewer is logged out, the list renders presentationally from this prop with no
  // self-fetch (SWR keys are null when !isLoggedIn), no filters, and no pagination.
  items?: Chat[];
}

const PAGE_SIZE = 50;

export default function ChatList({ isLoggedIn, selectedChatId, onSelectChat, refreshKey, traceId: externalTraceId, onClearTraceId, onSelectTrace, hideFilters, routineName: externalRoutineName, onClearRoutineName, routineOnly, onToggleRoutineOnly, onClearRoutineOnly, items }: ChatListProps) {
  const { t, language } = useI18n();
  const [search, setSearch] = useState("");
  const [spinning, setSpinning] = useState(false);
  const [internalTraceId, setInternalTraceId] = useState("");
  const [roleFilter, setRoleFilter] = useState("");
  const [skillFilter, setSkillFilter] = useState("");
  const [botFilter, setBotFilter] = useState("");
  const [internalRoutineName, setInternalRoutineName] = useState("");
  const [statusFilter, setStatusFilter] = useState<string>(() => hideFilters ? "" : (localStorage.getItem("chatStatusFilter") || ""));
  const traceId = externalTraceId || internalTraceId;
  const routineName = externalRoutineName || internalRoutineName;
  const queryParam = search.trim() ? `&query=${encodeURIComponent(search.trim())}` : "";
  const traceIdParam = traceId.trim() ? `&trace_id=${encodeURIComponent(traceId.trim())}` : "";
  const roleParam = roleFilter.trim() ? `&role=${encodeURIComponent(roleFilter.trim())}` : "";
  const skillParam = skillFilter.trim() ? `&skill=${encodeURIComponent(skillFilter.trim())}` : "";
  const botParam = botFilter.trim() ? `&bot_name=${encodeURIComponent(botFilter.trim())}` : "";
  const routineNameParam = routineName.trim() ? `&routine_name=${encodeURIComponent(routineName.trim())}` : "";
  const routineOnlyParam = routineOnly ? `&routine_only=true` : "";
  const statusParam = statusFilter ? `&status=${encodeURIComponent(statusFilter)}` : "";

  const getKey = (pageIndex: number, previousPageData: Chat[] | null) => {
    if (!isLoggedIn) return null;
    if (previousPageData && previousPageData.length < PAGE_SIZE) return null; // reached end
    return `${API}/api/module/chat/list?offset=${pageIndex * PAGE_SIZE}&limit=${PAGE_SIZE}${queryParam}${traceIdParam}${roleParam}${skillParam}${botParam}${routineNameParam}${routineOnlyParam}${statusParam}`;
  };

  const { data, error, isLoading, size, setSize, isValidating, mutate } = useSWRInfinite<Chat[]>(getKey, fetcher);

  // Separate fetch for pinned manager chat (always visible)
  const { data: pinnedManagerData, mutate: mutatePinnedManager } = useSWR<Chat[]>(
    isLoggedIn ? `${API}/api/module/chat/list?offset=0&limit=1&role=manager` : null,
    fetcher,
  );
  const pinnedManager = pinnedManagerData?.[0] ?? null;
  // Pinned entry chat (always points at the latest entry row)
  const { data: entryData, mutate: mutateEntry } = useSWR<{ chat_id: string }>(
    isLoggedIn ? `${API}/api/chat/entry` : null,
    fetcher,
  );
  const entryChatId = entryData?.chat_id ?? null;

  const allChats = data ? data.flat() : [];
  const chats = pinnedManager ? allChats.filter((c) => c.chat_id !== pinnedManager.chat_id) : allChats;
  const isLoadingMore = isLoading || (size > 0 && data && typeof data[size - 1] === "undefined");
  const isEmpty = data?.[0]?.length === 0;
  const isReachingEnd = isEmpty || (data && data[data.length - 1]?.length < PAGE_SIZE);

  const observer = useRef<IntersectionObserver | null>(null);
  const sentinelRef = useCallback(
    (node: HTMLDivElement | null) => {
      if (isValidating) return;
      if (observer.current) observer.current.disconnect();
      observer.current = new IntersectionObserver((entries) => {
        if (entries[0].isIntersecting && !isReachingEnd) {
          setSize((s) => s + 1);
        }
      });
      if (node) observer.current.observe(node);
    },
    [isValidating, isReachingEnd, setSize],
  );

  // Reset pagination when search or filter changes
  useEffect(() => {
    setSize(1);
  }, [search, traceId, externalTraceId, roleFilter, skillFilter, botFilter, externalRoutineName, internalRoutineName, routineOnly, statusFilter, setSize]);

  // Revalidate when parent signals a chat completed
  useEffect(() => {
    if (refreshKey === undefined || refreshKey === 0) return;
    mutate();
    mutatePinnedManager();
    mutateEntry();
  }, [refreshKey, mutate, mutatePinnedManager, mutateEntry]);

  // Badge click-to-filter: clicking a chat-row badge sets the matching filter to that
  // badge's value (clearing any externally-supplied filter first so the internal input
  // takes over) and lets the reset-pagination effect refetch the filtered list.
  // Under hideFilters the filter row (and its clear ✕ buttons) is not rendered, so a
  // badge-set internal filter would be stuck with no UI to clear it (and would collapse
  // a trace-bound list to a single role/skill); make every badge presentational-only
  // in that mode by no-op'ing the setters.
  const filterByTrace = (id: string) => { if (hideFilters) return; if (onClearTraceId) onClearTraceId(); setInternalTraceId(id); };
  const filterByRole = (t: string) => { if (hideFilters) return; setRoleFilter(t); };
  const filterBySkill = (s: string) => { if (hideFilters) return; setSkillFilter(s); };
  const filterByBot = (name: string) => { if (hideFilters) return; setBotFilter(name); };
  const filterByRoutine = (name: string) => { if (hideFilters) return; if (onClearRoutineName) onClearRoutineName(); setInternalRoutineName(name); };

  const handleClick = (id: string) => {
    onSelectChat(id);
  };

  // Injected-data path (public trace projection): render the same 2-line chat cards
  // presentationally from `items`, with no filters / pinned-manager / pagination. All
  // SWR hooks above stay null-keyed when !isLoggedIn, so this issues zero network calls.
  if (items !== undefined && !isLoggedIn) {
    return (
      <div className="h-full bg-sol-base03 flex flex-col text-xs">
        <div className="flex-1 overflow-y-auto p-1.5 space-y-0.5">
          {items.length === 0 ? (
            <ListEmpty label={t("list.subject.chats")} />
          ) : (
            items.map((c) => {
              const sel = c.chat_id === selectedChatId;
              const dt = c.updated_at || c.created_at ? new Date(c.updated_at || c.created_at!) : null;
              const date = dt ? formatDate(dt, language) : "";
              const time = dt ? formatTime(dt, language, { seconds: true }) : "";
              const displayTitle = chatDisplayTitle(c.title);
              const firstTraceId = c.trace_id;
              return (
                <div
                  key={c.chat_id}
                  onClick={() => onSelectChat(c.chat_id)}
                  className={`px-2 py-1.5 rounded cursor-pointer hover:bg-sol-base02 transition-colors ${
                    sel ? "ring-1 ring-sol-blue bg-sol-base02/50" : ""
                  }`}
                >
                  {(firstTraceId || c.chat_id || c.role) && (
                    <div className="flex items-center gap-1 mb-0.5">
                      {firstTraceId && (
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); if (onSelectTrace) onSelectTrace(firstTraceId); else navigator.clipboard.writeText(firstTraceId); }}
                          className={`text-[11px] cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue ${TRACE_BADGE}`}
                          title={`${t("chat.copyTodoId")}: ${firstTraceId}`}
                          aria-label={`${t("chat.copyTodoId")}: ${firstTraceId}`}
                        >
                          #{firstTraceId.slice(0, 8)}
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={(e) => { e.stopPropagation(); navigator.clipboard.writeText(c.chat_id); }}
                        className={`gap-0.5 text-[11px] cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue ${CHAT_BADGE}`}
                        title={`${t("chat.copyChatId")}: ${c.chat_id}`}
                        aria-label={`${t("chat.copyChatId")}: ${c.chat_id}`}
                      >
                        <svg className="w-2.5 h-2.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
                        {c.chat_id.slice(0, 8)}
                      </button>
                      {c.role && <span className={`text-[11px] truncate ${topicBadgeClass(c.role)}`}>{roleLabel(c.role, language)}</span>}
                      {c.skill && c.skill !== c.role && <span className="inline-flex items-center px-1 py-0.5 rounded font-mono font-medium shrink-0 text-[11px] bg-sol-base01/20 text-sol-base0">{c.skill}</span>}
                    </div>
                  )}
                  <div className="flex items-center gap-1.5">
                    {c.status === "running" && (
                      <svg className="w-3 h-3 text-sol-blue animate-spin shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-6.219-8.56" /></svg>
                    )}
                    {c.status === "interrupted" && (
                      <svg className="w-3 h-3 text-sol-orange shrink-0" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="6" y="4" width="4" height="16" rx="1" /><rect x="14" y="4" width="4" height="16" rx="1" /></svg>
                    )}
                    <span className="flex-1 truncate text-sol-base0" title={displayTitle}>{displayTitle}</span>
                    {dt && <span className="text-[11px] text-sol-base1 shrink-0 text-right">{date}<br/>{time}</span>}
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="h-full bg-sol-base03 flex flex-col text-xs">
      {!hideFilters && (
        // Filter row inputs: search, trace_id (todo), role, routine, skill, bot, status. routine_id
        // can be typed directly here or supplied externally via the routineId prop (e.g.
        // chat.setRoutineFilter); either way it renders in the routine input with a
        // clear button. Row badges also set these filters on click (filterBy* helpers).
        <div className="p-2 border-b border-sol-base02 flex flex-col gap-1.5">
          <div className="flex gap-1.5">
            <input
              type="text"
              placeholder={t("chat.search")}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="y-field flex-1 px-2 py-1 rounded"
            />
            <button
              onClick={() => { mutate(); mutatePinnedManager(); mutateEntry(); setSpinning(true); setTimeout(() => setSpinning(false), 600); }}
              className="px-1.5 py-1 bg-sol-base02 border border-sol-base01 rounded text-sol-base01 hover:text-sol-base0 hover:border-sol-base0 transition-colors cursor-pointer"
              title={t("shell.refresh")}
            >
              <svg className={`w-3.5 h-3.5 ${spinning ? "animate-spin" : ""}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/></svg>
            </button>
          </div>
          <div className="flex gap-1.5">
            <div className="relative flex-1">
              <input
                type="text"
                placeholder={t("chat.filter.todo")}
                value={traceId}
                onChange={(e) => setInternalTraceId(e.target.value)}
                className="y-field w-full px-2 py-1 rounded"
                readOnly={!!externalTraceId}
              />
              {(externalTraceId || internalTraceId) && (
                <button
                  onClick={() => { if (onClearTraceId) onClearTraceId(); setInternalTraceId(""); }}
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-sol-base01 hover:text-sol-base1 cursor-pointer"
                  title={t("chat.clear.todo")}
                >
                  ✕
                </button>
              )}
            </div>
            <div className="relative w-24">
              <input
                type="text"
                placeholder={t("chat.filter.role")}
                value={roleFilter}
                onChange={(e) => setRoleFilter(e.target.value)}
                className="y-field w-full px-2 py-1 rounded"
              />
              {roleFilter && (
                <button
                  onClick={() => setRoleFilter("")}
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-sol-base01 hover:text-sol-base1 cursor-pointer"
                  title={t("chat.clear.role")}
                >
                  ✕
                </button>
              )}
            </div>
          </div>
          <div className="flex gap-1.5">
            <div className="relative flex-1">
              <input type="text" placeholder={t("chat.filter.bot")} value={botFilter} onChange={(e) => setBotFilter(e.target.value)} className="y-field w-full px-2 py-1 rounded" />
              {botFilter && <button onClick={() => setBotFilter("")} className="absolute right-2 top-1/2 -translate-y-1/2 text-sol-base01 hover:text-sol-base1 cursor-pointer" title={t("chat.clear.bot")}>✕</button>}
            </div>
          </div>
          <div className="flex gap-1.5">
            <div className="relative flex-1">
              <input
                type="text"
                placeholder={t("chat.filter.routine")}
                value={routineName}
                onChange={(e) => setInternalRoutineName(e.target.value)}
                className="y-field w-full px-2 py-1 rounded"
                readOnly={!!externalRoutineName}
              />
              {(externalRoutineName || internalRoutineName) && (
                <button
                  onClick={() => { if (onClearRoutineName) onClearRoutineName(); setInternalRoutineName(""); }}
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-sol-base01 hover:text-sol-base1 cursor-pointer"
                  title={t("chat.clear.routine")}
                >
                  ✕
                </button>
              )}
            </div>
            <div className="relative w-24">
              <input
                type="text"
                placeholder={t("chat.filter.skill")}
                value={skillFilter}
                onChange={(e) => setSkillFilter(e.target.value)}
                className="y-field w-full px-2 py-1 rounded"
              />
              {skillFilter && (
                <button
                  onClick={() => setSkillFilter("")}
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-sol-base01 hover:text-sol-base1 cursor-pointer"
                  title={t("chat.clear.skill")}
                >
                  ✕
                </button>
              )}
            </div>
          </div>
          <div className="flex gap-1 items-center flex-wrap">
            <button
              onClick={() => { const v = statusFilter === "running" ? "" : "running"; setStatusFilter(v); localStorage.setItem("chatStatusFilter", v); }}
              className={`px-1.5 py-0.5 rounded text-[11px] cursor-pointer transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue ${statusFilter === "running" ? "bg-sol-blue/30 text-sol-blue" : "bg-sol-base02 text-sol-base1 hover:text-sol-base0"}`}
            >
              {t("chat.filter.running")}
            </button>
            {onToggleRoutineOnly && (
              <button
                onClick={() => onToggleRoutineOnly()}
                className={`px-1.5 py-0.5 rounded text-[11px] cursor-pointer transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue ${routineOnly ? "bg-sol-cyan/30 text-sol-cyan" : "bg-sol-base02 text-sol-base1 hover:text-sol-base0"}`}
              >
                {t("chat.filter.routineOnly")}
              </button>
            )}
          </div>
        </div>
      )}
      {entryChatId && (
        <div className="border-b border-sol-base02 p-1.5">
          <div
            role="button"
            tabIndex={0}
            aria-label={roleLabel("entry", language)}
            onClick={() => handleClick(entryChatId)}
            onKeyDown={(e) => {
              if (e.target !== e.currentTarget) return;
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                handleClick(entryChatId);
              }
            }}
            title={`${roleLabel("entry", language)} · #${entryChatId.slice(0, 8)}`}
            className={`px-2 py-1.5 rounded cursor-pointer hover:bg-sol-base02 transition-colors border-l-2 border-sol-cyan focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue ${
              entryChatId === selectedChatId ? "ring-1 ring-sol-blue bg-sol-base02/50" : ""
            }`}
          >
            <div className="flex items-center gap-1">
              <span className={`text-[11px] ${topicBadgeClass("entry")}`}>{roleLabel("entry", language)}</span>
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); navigator.clipboard.writeText(entryChatId); }}
                className={`gap-0.5 text-[11px] cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue ${CHAT_BADGE}`}
                title={`${t("chat.copyChatId")}: ${entryChatId}`}
                aria-label={`${t("chat.copyChatId")}: ${entryChatId}`}
              >
                <svg className="w-2.5 h-2.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
                {entryChatId.slice(0, 8)}
              </button>
              <kbd
                data-testid="entry-shortcut-hint"
                title={entryShortcutLabel()}
                className="ml-auto shrink-0 inline-flex items-center justify-center min-w-[18px] h-[17px] px-1 border border-sol-base01/40 rounded-[3px] bg-sol-base03 text-sol-base0 text-[10px] leading-none font-mono"
              >
                {entryShortcutLabel()}
              </kbd>
            </div>
          </div>
        </div>
      )}
      {pinnedManager && (
        <div className="border-b border-sol-base02 p-1.5">
          <div
            role="button"
            tabIndex={0}
            aria-label={chatDisplayTitle(pinnedManager.title) || pinnedManager.chat_id}
            onClick={() => handleClick(pinnedManager.chat_id)}
            onKeyDown={(e) => {
              if (e.target !== e.currentTarget) return;
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                handleClick(pinnedManager.chat_id);
              }
            }}
            title={[chatDisplayTitle(pinnedManager.title), `#${pinnedManager.chat_id.slice(0, 8)}`].filter(Boolean).join(" · ")}
            className={`px-2 py-1.5 rounded cursor-pointer hover:bg-sol-base02 transition-colors border-l-2 border-sol-blue focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue ${
              pinnedManager.chat_id === selectedChatId ? "ring-1 ring-sol-blue bg-sol-base02/50" : ""
            }`}
          >
            <div className="flex items-center gap-1 mb-0.5">
              <span className={`text-[11px] ${topicBadgeClass("manager")}`}>{roleLabel("manager", language)}</span>
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); navigator.clipboard.writeText(pinnedManager.chat_id); }}
                className={`gap-0.5 text-[11px] cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue ${CHAT_BADGE}`}
                title={`${t("chat.copyChatId")}: ${pinnedManager.chat_id}`}
                aria-label={`${t("chat.copyChatId")}: ${pinnedManager.chat_id}`}
              >
                <svg className="w-2.5 h-2.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
                {pinnedManager.chat_id.slice(0, 8)}
              </button>
            </div>
            <div className="flex items-center gap-1.5">
              {pinnedManager.status === "running" && (
                <svg className="w-3 h-3 text-sol-blue animate-spin shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-6.219-8.56" /></svg>
              )}
              {pinnedManager.status === "interrupted" && (
                <svg className="w-3 h-3 text-sol-orange shrink-0" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="6" y="4" width="4" height="16" rx="1" /><rect x="14" y="4" width="4" height="16" rx="1" /></svg>
              )}
              <span className="flex-1 truncate text-sol-base0" title={chatDisplayTitle(pinnedManager.title)}>{chatDisplayTitle(pinnedManager.title)}</span>
              {(() => {
                const dt = pinnedManager.updated_at || pinnedManager.created_at ? new Date(pinnedManager.updated_at || pinnedManager.created_at!) : null;
                if (!dt) return null;
                const date = formatDate(dt, language);
                const time = formatTime(dt, language, { seconds: true });
                return <span className="text-[11px] text-sol-base1 shrink-0 text-right">{date}<br/>{time}</span>;
              })()}
            </div>
          </div>
        </div>
      )}
      <div className="flex-1 overflow-y-auto p-1.5 space-y-0.5">
        {!isLoggedIn ? (
          <p className="text-sol-base01 italic p-2">{t("chat.signIn")}</p>
        ) : isLoading || isValidating ? (
          <ListLoading />
        ) : error && chats.length === 0 ? (
          <ListError error={error} />
        ) : chats.length === 0 ? (
          search ? <p className="text-sol-base01 italic p-2">{t("chat.noMatch")}</p> : <ListEmpty label={t("list.subject.tasks")} />
        ) : (
          <>
            {chats.map((c) => {
              const sel = c.chat_id === selectedChatId;
              const dt = c.updated_at || c.created_at ? new Date(c.updated_at || c.created_at!) : null;
              const date = dt ? formatDate(dt, language) : "";
              const time = dt ? formatTime(dt, language, { seconds: true }) : "";
              const displayTitle = chatDisplayTitle(c.title);
              const firstTraceId = c.trace_id;
              return (
                <div
                  key={c.chat_id}
                  role="button"
                  tabIndex={0}
                  aria-label={displayTitle || c.chat_id}
                  onClick={() => handleClick(c.chat_id)}
                  onKeyDown={(e) => {
                    if (e.target !== e.currentTarget) return;
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      handleClick(c.chat_id);
                    }
                  }}
                  title={[displayTitle, firstTraceId ? `#${firstTraceId}` : ""].filter(Boolean).join(" · ")}
                  className={`px-2 py-1.5 rounded cursor-pointer hover:bg-sol-base02 transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue ${
                    sel ? "ring-1 ring-sol-blue bg-sol-base02/50" : ""
                  }`}
                >
                  {(firstTraceId || c.chat_id || c.role) && (
                    <div className="flex items-center gap-1 mb-0.5">
                      {firstTraceId && (
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); filterByTrace(firstTraceId); }}
                          className={`text-[11px] cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue ${TRACE_BADGE}`}
                          title={t("chat.filterByTodo", { id: firstTraceId })}
                        >
                          #{firstTraceId.slice(0, 8)}
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={(e) => { e.stopPropagation(); navigator.clipboard.writeText(c.chat_id); }}
                        className={`gap-0.5 text-[11px] cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue ${CHAT_BADGE}`}
                        title={`${t("chat.copyChatId")}: ${c.chat_id}`}
                        aria-label={`${t("chat.copyChatId")}: ${c.chat_id}`}
                      >
                        <svg className="w-2.5 h-2.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
                        {c.chat_id.slice(0, 8)}
                      </button>
                      {c.role && (
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); filterByRole(c.role!); }}
                          className={`text-[11px] truncate cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue ${topicBadgeClass(c.role)}`}
                          title={t("chat.filterByRole", { role: c.role })}
                        >
                          {roleLabel(c.role, language)}
                        </button>
                      )}
                      {c.skill && c.skill !== c.role && (
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); filterBySkill(c.skill!); }}
                          className="inline-flex items-center px-1 py-0.5 rounded font-mono font-medium shrink-0 text-[11px] bg-sol-base01/20 text-sol-base0 cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue"
                          title={t("chat.filterBySkill", { skill: c.skill })}
                        >
                          {c.skill}
                        </button>
                      )}
                      {c.bot_name && (
                        <button type="button" onClick={(e) => { e.stopPropagation(); filterByBot(c.bot_name!); }} className="inline-flex items-center px-1 py-0.5 rounded font-mono font-medium shrink-0 text-[11px] bg-sol-violet/20 text-sol-violet cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue" title={t("chat.filterByBot", { bot: c.bot_name })}>
                          {c.bot_name}
                        </button>
                      )}
                      {c.routine_id && (
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); filterByRoutine(c.routine_name || ""); }}
                          className="inline-flex items-center px-1 py-0.5 rounded font-mono font-medium shrink-0 text-[11px] bg-sol-cyan/20 text-sol-cyan cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue"
                          title={t("chat.filterByRoutine", { name: c.routine_name || c.routine_id })}
                        >
                          {c.routine_name || t("chat.filter.routineOnly")}
                        </button>
                      )}
                    </div>
                  )}
                  <div className="flex items-center gap-1.5">
                    {c.status === "running" && (
                      <svg className="w-3 h-3 text-sol-blue animate-spin shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-6.219-8.56" /></svg>
                    )}
                    {c.status === "interrupted" && (
                      <svg className="w-3 h-3 text-sol-orange shrink-0" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="6" y="4" width="4" height="16" rx="1" /><rect x="14" y="4" width="4" height="16" rx="1" /></svg>
                    )}
                    <span className="flex-1 truncate text-sol-base0" title={displayTitle}>{displayTitle}</span>
                    <span className="text-[11px] text-sol-base1 shrink-0 text-right">{date}<br/>{time}</span>
                  </div>
                </div>
              );
            })}
            {!isReachingEnd && (
              <div ref={sentinelRef} className="py-2 text-center text-sol-base01 italic">
                {isLoadingMore ? t("list.loading") : ""}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
