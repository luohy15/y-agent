import { useState, useEffect, useLayoutEffect, useMemo, useRef } from "react";
import useSWR from "swr";
import { API, authFetch, clearToken, jsonFetcher as fetcher } from "../api";
import { runHostCommand } from "../host/commands";
import { type TraceChat } from "./WaterfallChart";
import { statusBadgeClass, statusLabel } from "./badges";
import TraceSection from "./TraceSection";
import SharePopover, { type ExistingShare } from "./SharePopover";
import TodoSharePanel, { type OutgoingGrant } from "./TodoSharePanel";
import TraceTodoDetail, { type TodoInfo, type TodoPatch } from "./TraceTodoDetail";
import { formatDate, formatDateTime, formatTime, useI18n, type Language, type TFunction } from "../i18n";
import { formatSize } from "../utils/formatSize";

export type { TraceChat } from "./WaterfallChart";
export type { TodoInfo, TodoPatch } from "./TraceTodoDetail";

export interface TraceViewProps {
  isLoggedIn: boolean;
  selectedTraceId: string | null;
  defaultWorkDir?: string;
  onSelectChat?: (chatId: string, todoId?: string) => void;
  onPreviewLink?: (activityId: string) => void;
  onSelectCalendarEvent?: (startTime: string) => void;
  onOpenFile?: (path: string) => void;
  onTraceTodoDirtyChange?: (dirty: boolean) => void;
  // Public trace projection: when supplied, TraceView renders read-only from this
  // injected payload and never self-fetches `/api/trace/chats` or `/api/trace/share/mine`
  // (both JWT-only). The trace SharePopover + per-note NoteShareButton are hidden, and
  // note clicks call `onOpenNote` (open as a public FileViewer tab) instead of `onOpenFile`.
  injectedData?: TraceChatsResponse | null;
  onOpenNote?: (note: TraceNote) => void;
  /** Always-visible back affordance for in-place module detail (todo 3179). */
  onBack?: () => void;
  /**
   * When true, a successful authenticated payload without a valid `todo` is treated
   * as unavailable (stale selection) rather than an empty detail. Public
   * injected mode ignores this flag.
   */
  requireTodo?: boolean;
  /**
   * Fired when `requireTodo` resolves the selection as missing/malformed.
   * Latched once per `selectedTraceId` while unavailable holds; callers should
   * still treat the callback as idempotent (todo 3179 M3).
   */
  onUnavailable?: () => void;
}

export interface TraceLink {
  link_id: string;
  base_url: string;
  title?: string;
  download_status?: string | null;
  activity_id?: string;
  content_key?: string | null;
}

/** One direct child of an associated directory (todo 4778). */
export interface TraceNoteEntry {
  /** Path relative to the agent home, usable as a FileViewer target. */
  path: string;
  name: string;
  kind: "file" | "dir";
  size_bytes?: number | null;
  /** Milliseconds since epoch. */
  mtime?: number | null;
}

export interface TraceNote {
  note_id: string;
  content_key: string;
  front_matter?: Record<string, any> | null;
  created_at?: string;
  share_id?: string;
  has_password?: boolean;
  /** Public projection: the share can serve this note's sealed body. */
  openable?: boolean;
  // Read-time metadata for non-Markdown paths (todo 4778). A `.md` row omits
  // all of it, so its payload and rendering stay unchanged.
  kind?: "file" | "dir" | null;
  exists?: boolean | null;
  size_bytes?: number | null;
  /** File mtime in milliseconds since epoch. */
  mtime?: number | null;
  /** The node could not be asked; `kind`/`exists` are unknown. */
  unavailable?: boolean;
  file_count?: number;
  dir_count?: number;
  truncated?: boolean;
  entries?: TraceNoteEntry[];
}

export interface TraceCalendarEvent {
  event_id: string;
  summary: string;
  start_time: string;
  end_time?: string;
  description?: string;
  all_day: boolean;
  status: string;
  source?: string;
}

export interface TraceChatsResponse {
  chats: TraceChat[];
  todo_name: string | null;
  todo_status: string | null;
  todo: TodoInfo | null;
  links?: TraceLink[];
  notes?: TraceNote[];
  calendar_events?: TraceCalendarEvent[];
}

// Stable empty fallback so normalizeTraceData failures do not mint a new chats
// identity on every parent render (WaterfallChart memos on `chats`).
const EMPTY_TRACE: TraceChatsResponse = {
  chats: [],
  todo_name: null,
  todo_status: null,
  todo: null,
  links: [],
  notes: [],
  calendar_events: [],
};

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function asArray<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value as T[]) : [];
}

/** Normalize a trace payload so malformed fields cannot throw during render. */
export function normalizeTraceData(raw: unknown): TraceChatsResponse | null {
  const obj = asRecord(raw);
  if (!obj) return null;
  const todoRaw = asRecord(obj.todo);
  const todoId = todoRaw && typeof todoRaw.todo_id === "string" ? todoRaw.todo_id : null;
  const todo: TodoInfo | null = todoRaw && todoId
    ? {
        ...(todoRaw as unknown as TodoInfo),
        todo_id: todoId,
        name: typeof todoRaw.name === "string" ? todoRaw.name : todoId,
        status: typeof todoRaw.status === "string" ? todoRaw.status : "pending",
      }
    : null;
  return {
    chats: asArray<TraceChat>(obj.chats),
    todo_name: typeof obj.todo_name === "string" ? obj.todo_name : null,
    todo_status: typeof obj.todo_status === "string" ? obj.todo_status : null,
    todo,
    links: asArray<TraceLink>(obj.links),
    notes: asArray<TraceNote>(obj.notes),
    calendar_events: asArray<TraceCalendarEvent>(obj.calendar_events),
  };
}

function getDomain(url: string): string {
  try {
    return new URL(url).hostname;
  } catch {
    return url;
  }
}

export function linkRowLabel(link: Pick<TraceLink, "title" | "base_url">): string {
  return link.title || getDomain(link.base_url);
}

/** Canonical `link.open` body. Null when the row has neither a link id nor an
 * activity to open. Todo 4774: the link id and title ride along so the host
 * opens a labelled record tab instead of the aggregate `ui:link` tab. */
export function openLinkCommand(
  link: Pick<TraceLink, "activity_id" | "content_key" | "link_id" | "title">,
): { activityId?: string; linkId?: string; contentKey?: string; title?: string } | null {
  const activityId = typeof link.activity_id === "string" ? link.activity_id.trim() : "";
  const linkId = typeof link.link_id === "string" ? link.link_id.trim() : "";
  if (!activityId && !linkId) return null;
  const contentKey = typeof link.content_key === "string" ? link.content_key.trim() : "";
  const title = typeof link.title === "string" ? link.title.trim() : "";
  return {
    ...(activityId ? { activityId } : {}),
    ...(linkId ? { linkId } : {}),
    ...(contentKey ? { contentKey } : {}),
    ...(title ? { title } : {}),
  };
}

function formatEventTime(ev: TraceCalendarEvent, language: Language): string {
  if (ev.all_day) return formatDate(ev.start_time, language);
  const startStr = formatDateTime(ev.start_time, language, { style: "short" });
  if (!ev.end_time) return startStr;
  const sameDay = new Date(ev.start_time).toDateString() === new Date(ev.end_time).toDateString();
  const endStr = sameDay
    ? formatTime(ev.end_time, language)
    : formatDateTime(ev.end_time, language, { style: "short" });
  return `${startStr} – ${endStr}`;
}

// --- Associated path rows (todo 4778) -------------------------------------
// Non-Markdown notes carry read-time metadata; `.md` rows omit it and keep the
// plain note row. Metadata comes from the payload's batch `stat`, so a row is
// only described, never probed by the browser.

function noteExtension(contentKey: string): string {
  const name = contentKey.replace(/\/+$/, "").split("/").pop() ?? "";
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot + 1).toLowerCase() : "";
}

const IMAGE_EXTENSIONS = new Set(["png", "jpg", "jpeg", "gif", "webp", "svg", "bmp", "heic"]);

function noteIcon(note: TraceNote): string {
  if (note.kind === "dir") return "📁";
  if (IMAGE_EXTENSIONS.has(noteExtension(note.content_key))) return "🖼";
  return "📄";
}

function joinNoteMeta(parts: Array<string | null>): string {
  return parts.filter((part): part is string => !!part).join(" · ");
}

function fileCountLabel(t: TFunction, count: number): string {
  return count === 1 ? t("trace.assetOneFile") : t("trace.assetFiles", { count });
}

function dirCountLabel(t: TFunction, count: number): string {
  return count === 1 ? t("trace.assetOneDir") : t("trace.assetDirs", { count });
}

/** Right-aligned descriptor: `dir · 3 files · 1 dirs · 1.2 MB · time`, a file's
 * `png · 48 KB · time`, or a degraded `(missing)` / `(unavailable)`. */
function noteMetaLabel(note: TraceNote, t: TFunction, language: Language): string {
  if (note.unavailable) return `(${t("trace.assetUnavailable")})`;
  if (note.exists === false) return `(${t("trace.assetMissing")})`;
  if (note.kind === "dir") {
    return joinNoteMeta([
      typeof note.file_count === "number" ? fileCountLabel(t, note.file_count) : null,
      note.dir_count ? dirCountLabel(t, note.dir_count) : null,
      typeof note.size_bytes === "number" ? formatSize(note.size_bytes) : null,
      note.mtime != null ? formatDateTime(note.mtime, language) : null,
    ]);
  }
  if (note.kind === "file") {
    return joinNoteMeta([
      noteExtension(note.content_key) || t("trace.assetFile"),
      typeof note.size_bytes === "number" ? formatSize(note.size_bytes) : null,
      note.mtime != null ? formatDateTime(note.mtime, language) : null,
    ]);
  }
  return "";
}

/** A directory child is a file with size/time, or a subdirectory labelled `dir`. */
function entryMetaLabel(entry: TraceNoteEntry, t: TFunction, language: Language): string {
  if (entry.kind === "dir") return t("trace.assetDir");
  return joinNoteMeta([
    formatSize(entry.size_bytes),
    entry.mtime != null ? formatTime(entry.mtime, language) : null,
  ]);
}

function NoteShareButton({ noteId, existingShare, mutateTrace }: { noteId: string; existingShare: ExistingShare | null; mutateTrace: () => Promise<TraceChatsResponse | undefined> }) {
  const createNoteShare = async (opts: { password?: string; generate_password?: boolean }) => {
    const res = await authFetch(`${API}/api/note/share`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ note_id: noteId, ...opts }),
    });
    if (!res.ok) throw new Error("share failed");
    const result = await res.json();
    await mutateTrace();
    return result;
  };

  const deleteNoteShare = async (shareId: string) => {
    const res = await authFetch(`${API}/api/note/share?share_id=${encodeURIComponent(shareId)}`, {
      method: "DELETE",
    });
    if (!res.ok) throw new Error("delete failed");
    await mutateTrace();
  };

  return (
    <SharePopover
      onCreate={createNoteShare}
      buildUrl={(shareId) => `${window.location.origin}/n/${shareId}`}
      buttonClassName="text-[0.6rem] font-mono px-1.5 py-0.5 rounded cursor-pointer bg-sol-base02 text-sol-base01 hover:text-sol-base0"
      align="right"
      existingShare={existingShare}
      onRefresh={() => createNoteShare({})}
      onDelete={deleteNoteShare}
    />
  );
}

export default function TraceView({
  isLoggedIn,
  selectedTraceId,
  defaultWorkDir,
  onSelectChat,
  onPreviewLink,
  onSelectCalendarEvent,
  onOpenFile,
  onTraceTodoDirtyChange,
  injectedData,
  onOpenNote,
  onBack,
  requireTodo = false,
  onUnavailable,
}: TraceViewProps) {
  const { t, language } = useI18n();
  // Public projection: render read-only from the injected payload, skip all JWT fetches.
  const publicMode = injectedData != null;
  // Authenticated todo detail reverts to the pre-4996 styling; public share pages
  // keep the current styling (decision-5043-style boundary).
  const st = (legacy: string, current: string) => (publicMode ? current : legacy);

  // Fetch chats for selected trace (authed only; skipped when data is injected)
  const traceChatsKey = selectedTraceId && isLoggedIn && !publicMode ? `${API}/api/trace/chats?trace_id=${encodeURIComponent(selectedTraceId)}` : null;
  const {
    data: fetchedTraceData,
    error: fetchError,
    mutate: mutateTrace,
  } = useSWR<TraceChatsResponse>(traceChatsKey, fetcher, { revalidateOnFocus: false });
  // Injected public payloads stay as-provided for the existing projection;
  // authenticated fetches are normalized so a malformed field cannot throw.
  // Memoized on the fetched payload so chats/links/notes keep stable identity
  // across parent re-renders (WaterfallChart memos on `chats`).
  const authedTraceData = useMemo(() => {
    if (publicMode || fetchedTraceData === undefined) return undefined;
    return normalizeTraceData(fetchedTraceData) ?? EMPTY_TRACE;
  }, [publicMode, fetchedTraceData]);

  // Fetch current share (if any) for this trace
  const myShareKey = selectedTraceId && isLoggedIn && !publicMode ? `${API}/api/trace/share/mine?trace_id=${encodeURIComponent(selectedTraceId)}` : null;
  const { data: myShare, error: shareError, mutate: mutateMyShare } = useSWR<ExistingShare | null>(
    myShareKey,
    async (url: string) => {
      const res = await authFetch(url);
      if (res.status === 404) return null;
      if (res.status === 401) { clearToken(); throw new Error("Unauthorized"); }
      if (!res.ok) throw new Error("fetch failed");
      return res.json();
    },
    { revalidateOnFocus: false },
  );

  const loaded = publicMode ? injectedData != null : fetchedTraceData !== undefined;
  const fetchFailed = !publicMode && !!fetchError && !loaded;
  const traceChats = publicMode ? injectedData?.chats : authedTraceData?.chats;
  const todoName = publicMode ? injectedData?.todo_name : (authedTraceData?.todo_name ?? null);
  const todoStatus = publicMode ? injectedData?.todo_status : (authedTraceData?.todo_status ?? null);
  const todoInfo = publicMode ? (injectedData?.todo ?? null) : (authedTraceData?.todo ?? null);
  const traceLinks = publicMode ? injectedData?.links : (authedTraceData?.links ?? []);
  const traceNotes = publicMode ? injectedData?.notes : (authedTraceData?.notes ?? []);
  const traceEvents = publicMode ? injectedData?.calendar_events : (authedTraceData?.calendar_events ?? []);
  // Chat entries inside a todo detail carry this todo as their target context
  // (todo 4996), so the host gate and trace filter agree; public shares keep
  // their injected callback.
  const selectTraceChat = (chatId: string, todoId?: string) => {
    if (publicMode) {
      // Public shares only carry the chats in the payload; never select a
      // chat that is not part of this share (it would render an empty pane).
      if (onSelectChat && (traceChats ?? []).some((chat) => chat.chat_id === chatId)) {
        onSelectChat(chatId);
      }
      return;
    }
    const targetTodo = todoId ?? selectedTraceId ?? undefined;
    runHostCommand("chat.open", { chatId, ...(targetTodo ? { traceId: targetTodo } : {}) });
  };
  // A degraded batch (node unreachable) is explained once above the list; the
  // individual rows still carry their `(unavailable)` tag.
  const hasUnavailableNote = !publicMode && (traceNotes ?? []).some((note) => note.unavailable);
  const hasValidTodo = !!(todoInfo && typeof todoInfo.todo_id === "string" && todoInfo.todo_id);
  // A soft-deleted todo stays viewable in the authenticated detail (todo 5063),
  // but sharing it stays disabled because the backend refuses shares on deleted
  // rows (todo 4468).
  const todoDeleted = !publicMode && !!todoInfo && todoInfo.status === "deleted";
  const { data: outgoing, error: grantsError, mutate: mutateGrants } = useSWR<OutgoingGrant[]>(
    !publicMode && isLoggedIn && hasValidTodo && !todoDeleted ? `${API}/api/todo/shares` : null, fetcher,
  );
  const grants = outgoing?.filter(row => row.todo_id === selectedTraceId) ?? [];
  // A public payload without a live todo is unavailable (the server 404s one);
  // an authed trace only enforces that when the caller requires a todo.
  const unavailable = loaded && !fetchFailed && (
    publicMode ? !hasValidTodo : (requireTodo && !hasValidTodo)
  );

  const [todoDetailOpen, setTodoDetailOpen] = useState(true);
  const [linksOpen, setLinksOpen] = useState(true);
  const [notesOpen, setNotesOpen] = useState(true);
  const [eventsOpen, setEventsOpen] = useState(true);
  const [historyOpen, setHistoryOpen] = useState(false);
  // Expanded associated directories, keyed by note id. Collapsed again when the
  // viewer switches todo so one trace's expansion never leaks into another.
  const [expandedNotes, setExpandedNotes] = useState<Set<string>>(() => new Set());
  // Latch onUnavailable once per selectedTraceId while unavailable holds, so an
  // inline module closure identity change cannot re-fire it every render.
  const unavailableNotifiedForRef = useRef<string | null>(null);

  const [todoIdCopied, setTodoIdCopied] = useState(false);
  const todoIdCopiedTimerRef = useRef<number | null>(null);
  // Guards the deferred `writeText().then(...)` completion below: if the user
  // navigates away while the clipboard write is still pending, this flips to
  // false before the promise resolves, so the callback skips both the state
  // update and creating a fresh, now-uncleared timeout.
  const todoIdCopiedMountedRef = useRef(true);
  useEffect(() => {
    todoIdCopiedMountedRef.current = true;
    return () => {
      todoIdCopiedMountedRef.current = false;
      if (todoIdCopiedTimerRef.current !== null) window.clearTimeout(todoIdCopiedTimerRef.current);
    };
  }, []);

  useEffect(() => {
    setExpandedNotes(new Set());
  }, [selectedTraceId]);

  // Module detail: a required todo that resolved missing/malformed is
  // unavailable. Transient fetch failures never fire this (parent keeps the
  // selection for retry). A layout effect lets the caller clear a restored
  // selection before the unavailable panel paints, so a stale local id degrades
  // silently instead of flashing (todo 4468).
  useLayoutEffect(() => {
    if (!unavailable) {
      unavailableNotifiedForRef.current = null;
      return;
    }
    if (unavailableNotifiedForRef.current === selectedTraceId) return;
    unavailableNotifiedForRef.current = selectedTraceId;
    onUnavailable?.();
  }, [unavailable, onUnavailable, selectedTraceId]);

  const createTraceShare = async (opts: { password?: string; generate_password?: boolean }) => {
    if (!selectedTraceId) throw new Error("no trace");
    const res = await authFetch(`${API}/api/trace/share`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        trace_id: selectedTraceId,
        ...opts,
      }),
    });
    if (!res.ok) throw new Error("share failed");
    const result = await res.json();
    mutateMyShare();
    return result;
  };
  const deleteTraceShare = async (shareId: string) => {
    const res = await authFetch(`${API}/api/trace/share?share_id=${encodeURIComponent(shareId)}`, {
      method: "DELETE",
    });
    if (!res.ok) throw new Error("delete failed");
    // The backend DELETE cascades: it revokes the assoc'd notes' shares too, so the
    // trace and its notes fully revert to private. Refresh the trace payload to clear
    // the now-stale share_id badges, then the trace-share state.
    await mutateTrace();
    mutateMyShare();
  };
  const buildTraceShareUrl = (shareId: string) => `${window.location.origin}/t/${shareId}`;

  const toggleNoteExpanded = (noteId: string) => {
    setExpandedNotes((prev) => {
      const next = new Set(prev);
      if (next.has(noteId)) next.delete(noteId);
      else next.add(noteId);
      return next;
    });
  };

  const headerBack = onBack ? (
    <button
      type="button"
      onClick={onBack}
      className={st("inline-flex items-center gap-1 text-[0.7rem] text-sol-base01 hover:text-sol-base0 cursor-pointer shrink-0", "inline-flex items-center gap-1 text-xs text-sol-base1 hover:text-sol-base2 cursor-pointer shrink-0 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue")}
      data-testid="trace-back"
    >
      <span aria-hidden="true">←</span>
      <span>{t("trace.back")}</span>
    </button>
  ) : null;

  return (
    <div className="h-full overflow-y-auto bg-sol-base03 p-3">
      {!selectedTraceId && !publicMode ? (
        <div className={st("flex flex-col items-center justify-center h-full gap-2 text-sol-base01 italic text-sm", "flex flex-col items-center justify-center h-full gap-2 text-sol-base1 italic text-sm")}>
          {headerBack}
          <span>{t("trace.selectTodo")}</span>
        </div>
      ) : fetchFailed ? (
        <div className="flex flex-col items-center justify-center h-full gap-3 text-sm" data-testid="trace-error">
          {headerBack}
          <span className={st("text-sol-base01", "text-sol-base1")}>{t("trace.loadFailed")}</span>
          <button
            type="button"
            onClick={() => { void mutateTrace(); }}
            className={st("text-[0.75rem] font-mono px-2 py-1 rounded cursor-pointer bg-sol-base02 text-sol-base0 hover:text-sol-base1", "text-xs font-mono px-2 py-1 rounded cursor-pointer bg-sol-base02/50 text-sol-base1 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue")}
            data-testid="trace-retry"
          >
            {t("trace.retry")}
          </button>
        </div>
      ) : unavailable ? (
        <div className="flex flex-col items-center justify-center h-full gap-3 text-sm" data-testid="trace-unavailable">
          {headerBack}
          <span className={st("text-sol-base01", "text-sol-base1")}>{t("trace.unavailable")}</span>
          {onBack && (
            <button
              type="button"
              onClick={onBack}
              className={st("text-[0.75rem] font-mono px-2 py-1 rounded cursor-pointer bg-sol-base02 text-sol-base0 hover:text-sol-base1", "text-xs font-mono px-2 py-1 rounded cursor-pointer bg-sol-base02/50 text-sol-base1 hover:underline")}
            >
              {t("trace.backToList")}
            </button>
          )}
        </div>
      ) : !traceChats ? (
        <div className={st("flex items-center justify-center h-full text-sol-base01 italic text-sm", "flex items-center justify-center h-full text-sol-base1 italic text-sm")}>
          {t("list.loading")}
        </div>
      ) : (
        <div>
          {/* Header */}
          <div className="mb-4">
            <div className="flex items-center gap-2 mb-1 pt-1 min-w-0">
              {headerBack}
              <span className={st("text-[0.7rem] font-mono text-sol-base01 shrink-0", "text-xs font-mono text-sol-base1 shrink-0")}>
                #{todoInfo?.todo_id || selectedTraceId}
              </span>
              <span className="text-sol-base1 text-sm font-medium min-w-0 flex-1 break-words">
                {todoName || selectedTraceId}
              </span>
              {todoStatus && (
                publicMode ? (
                  <span
                    className="inline-flex items-center gap-1 text-xs px-1.5 py-0.5 rounded shrink-0 bg-sol-base02/50 text-sol-base1"
                    title={statusLabel(todoStatus, language)}
                  >
                    <span aria-hidden="true">
                      {({ active: "▶", awaiting: "◷", pending: "…", completed: "✓", deleted: "×" } as Record<string, string>)[todoStatus] ?? "•"}
                    </span>
                    <span>{statusLabel(todoStatus, language)}</span>
                  </span>
                ) : (
                  <span className={`text-[0.6rem] px-1 rounded shrink-0 ${statusBadgeClass(todoStatus)}`} title={statusLabel(todoStatus, language)}>
                    {statusLabel(todoStatus, language)}
                  </span>
                )
              )}
              {!publicMode && loaded && hasValidTodo && !todoDeleted && <SharePopover
                key={selectedTraceId}
                onCreate={createTraceShare}
                buildUrl={buildTraceShareUrl}
                buttonClassName="cursor-pointer"
                iconOnly
                align="right"
                existingShare={myShare ?? null}
                onDelete={deleteTraceShare}
                hasGrants={grants.length > 0}
                ownerPanel={
                  shareError || grantsError ? <span>{t("trace.sharesError")}</span> :
                  myShare === undefined || !outgoing ? <span>{t("trace.loadingShares")}</span> :
                  <TodoSharePanel todoId={selectedTraceId!} publicShare={myShare} grants={grants}
                    options={{
                      // Linked archive chats are not trace participants and are not
                      // selectable in public shares (todo 4988).
                      chat: (traceChats ?? []).filter(chat => !chat.linked).map(chat => ({ id: chat.chat_id, label: chat.title || chat.chat_id })),
                      // Directories cannot be snapshotted into a share (todo 4778).
                      note: (traceNotes ?? []).filter(note => note.kind !== "dir").map(note => ({ id: note.note_id, label: note.content_key })),
                      link: (traceLinks ?? []).flatMap(link => link.activity_id
                        ? [{ id: link.activity_id, label: link.title || link.base_url }] : []),
                    }}
                    refresh={() => Promise.all([mutateTrace(), mutateMyShare(), mutateGrants()])} />
                }
              />}
              <button
                type="button"
                onClick={() => {
                  navigator.clipboard.writeText(todoInfo?.todo_id || selectedTraceId || "").then(() => {
                    if (!todoIdCopiedMountedRef.current) return;
                    setTodoIdCopied(true);
                    if (todoIdCopiedTimerRef.current !== null) window.clearTimeout(todoIdCopiedTimerRef.current);
                    todoIdCopiedTimerRef.current = window.setTimeout(() => setTodoIdCopied(false), 1200);
                  });
                }}
                className={publicMode ? "shrink-0 cursor-pointer text-sol-base1 hover:text-sol-base2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue" : `shrink-0 cursor-pointer ${todoIdCopied ? "text-sol-green" : "text-sol-base01 hover:text-sol-base0"}`}
                title={todoIdCopied ? t("trace.copied") : t("trace.copyTodoId")}
                aria-label={todoIdCopied ? t("trace.copied") : t("trace.copyTodoId")}
              >
                {todoIdCopied ? (
                  <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <polyline points="20 6 9 17 4 12" />
                  </svg>
                ) : (
                  <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
                    <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
                  </svg>
                )}
              </button>
            </div>

            {/* Todo detail section */}
            {todoInfo && (
              <TraceTodoDetail
                todoInfo={todoInfo}
                open={todoDetailOpen}
                setOpen={setTodoDetailOpen}
                historyOpen={historyOpen}
                setHistoryOpen={setHistoryOpen}
                onDirtyChange={publicMode ? undefined : onTraceTodoDirtyChange}
                onSelectChat={selectTraceChat}
                modernStyle={publicMode}
                onSave={publicMode ? undefined : async (patch: TodoPatch) => {
                  const res = await authFetch(`${API}/api/todo/update`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ todo_id: todoInfo.todo_id, ...patch }),
                  });
                  if (!res.ok) throw new Error("update failed");
                  await mutateTrace();
                }}
              />
            )}

            <TraceSection
              chats={traceChats}
              todoId={todoInfo?.todo_id ?? selectedTraceId ?? undefined}
              onSelectChat={selectTraceChat}
              showChatRows={!publicMode}
              modernStyle={publicMode}
            />

            {/* Related Links */}
            {traceLinks && traceLinks.length > 0 && (
              <div className="mt-3 border border-sol-base02 rounded">
                <button
                  type="button"
                  onClick={() => setLinksOpen((v) => !v)}
                  aria-expanded={linksOpen}
                  className={st("w-full flex items-center gap-2 px-2 py-1 text-xs text-sol-base01 hover:text-sol-base0 cursor-pointer", "w-full flex items-center gap-2 px-2 py-1 text-xs text-sol-base1 hover:text-sol-base2 cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-sol-blue")}
                >
                  <span className={st("text-[0.6rem]", "text-xs")} aria-hidden="true">{linksOpen ? "▼" : "▶"}</span>
                  <svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" /><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
                  </svg>
                  <span className={st("font-medium text-sol-base0", "font-medium text-sol-base1")}>{t("trace.relatedLinks", { count: traceLinks.length })}</span>
                </button>
                {linksOpen && (
                  <div className="px-2 pb-2 space-y-1">
                    {traceLinks.map((link) => {
                      const label = linkRowLabel(link);
                      const command = publicMode ? null : openLinkCommand(link);
                      return (
                      <div key={link.activity_id || link.link_id} className="flex items-center gap-1.5 py-0.5 group">
                        <img
                          src={`https://www.google.com/s2/favicons?domain=${getDomain(link.base_url)}&sz=16`}
                          alt=""
                          className="w-3.5 h-3.5 shrink-0"
                          loading="lazy"
                        />
                        {command ? (
                          <button
                            type="button"
                            onClick={() => runHostCommand("link.open", command)}
                            className={st("text-sol-base0 hover:text-sol-blue truncate text-[0.7rem] min-w-0 flex-1 text-left cursor-pointer", "text-sol-base1 hover:text-sol-base2 truncate text-sm min-w-0 flex-1 text-left cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue")}
                            title={link.base_url}
                          >
                            {label}
                          </button>
                        ) : (
                          <a
                            href={link.base_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className={st("text-sol-base0 hover:text-sol-blue truncate text-[0.7rem] min-w-0 flex-1", "text-sol-base1 hover:text-sol-base2 truncate text-sm min-w-0 flex-1 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue")}
                            title={link.base_url}
                          >
                            {label}
                          </a>
                        )}
                        {link.download_status === "done" && link.activity_id && onPreviewLink && (
                          <button
                            type="button"
                            onClick={() => onPreviewLink(link.activity_id!)}
                            className={st("shrink-0 w-4 h-4 flex items-center justify-center text-sol-base01 opacity-0 group-hover:opacity-100 hover:text-sol-cyan cursor-pointer", "shrink-0 w-4 h-4 flex items-center justify-center text-sol-base1 opacity-0 group-hover:opacity-100 focus-visible:opacity-100 hover:text-sol-base2 cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue")}
                            title={t("trace.previewContent")}
                            aria-label={t("trace.previewContent")}
                          >
                            <svg className="w-3 h-3" viewBox="0 0 20 20" fill="currentColor">
                              <path d="M10 12a2 2 0 100-4 2 2 0 000 4z"/>
                              <path fillRule="evenodd" d="M.458 10C1.732 5.943 5.522 3 10 3s8.268 2.943 9.542 7c-1.274 4.057-5.064 7-9.542 7S1.732 14.057.458 10zM14 10a4 4 0 11-8 0 4 4 0 018 0z" clipRule="evenodd"/>
                            </svg>
                          </button>
                        )}
                      </div>
                      );
                    })}
                  </div>
                )}
              </div>
            )}

            {/* Related Notes. Authenticated views keep the section so an empty
                list still offers the link-existing-note entry (todo 5002);
                public shares never show that entry and stay hidden when empty. */}
            {(!publicMode || (traceNotes && traceNotes.length > 0)) && (
              <div className="mt-3 border border-sol-base02 rounded">
                <button
                  type="button"
                  onClick={() => setNotesOpen((v) => !v)}
                  aria-expanded={notesOpen}
                  className={st("w-full flex items-center gap-2 px-2 py-1 text-xs text-sol-base01 hover:text-sol-base0 cursor-pointer", "w-full flex items-center gap-2 px-2 py-1 text-xs text-sol-base1 hover:text-sol-base2 cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-sol-blue")}
                >
                  <span className={st("text-[0.6rem]", "text-xs")} aria-hidden="true">{notesOpen ? "▼" : "▶"}</span>
                  <svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" /><polyline points="14 2 14 8 20 8" /><line x1="16" y1="13" x2="8" y2="13" /><line x1="16" y1="17" x2="8" y2="17" />
                  </svg>
                  <span className={st("font-medium text-sol-base0", "font-medium text-sol-base1")}>{t("trace.notesCount", { count: traceNotes?.length ?? 0 })}</span>
                </button>
                {notesOpen && (
                  <div className="px-2 pb-2 space-y-1">
                    {hasUnavailableNote && (
                      <div className={st("rounded border border-dashed border-sol-base02 px-2 py-1 text-[0.65rem] text-sol-base01", "rounded border border-dashed border-sol-base02 px-2 py-1 text-xs text-sol-base1")}>
                        {t("trace.assetUnavailableHint")}
                      </div>
                    )}
                    {!publicMode && (traceNotes ?? []).length === 0 && (
                      <div className="flex items-center gap-2 text-[0.65rem] text-sol-base01">
                        <span className="italic">{t("trace.noLinkedNotes")}</span>
                        <button
                          type="button"
                          onClick={() => {
                            const todoId = todoInfo?.todo_id ?? selectedTraceId;
                            if (todoId) runHostCommand("note.openAssociate", { todoId });
                          }}
                          className="text-[0.6rem] font-mono px-1.5 py-0.5 rounded cursor-pointer bg-sol-base02 text-sol-base01 hover:text-sol-base0"
                        >
                          {t("trace.linkExistingNote")}
                        </button>
                      </div>
                    )}
                    {(traceNotes ?? []).map((note) => {
                      const isDirectory = note.kind === "dir";
                      const unavailable = !!note.unavailable;
                      const missing = note.exists === false;
                      // Unknown or absent metadata keeps the row inert: there is
                      // no confirmed path to open and no directory to expand.
                      const degraded = unavailable || missing;
                      // Public mode: only notes the share can serve (item snapshot or
                      // legacy note_share snapshot) are openable as FileViewer tabs.
                      const publicOpenable = !!note.openable;
                      const openable = isDirectory
                        ? !degraded
                        : (publicMode ? publicOpenable : !!onOpenFile) && !degraded;
                      const expanded = isDirectory && expandedNotes.has(note.note_id);
                      const meta = noteMetaLabel(note, t, language);
                      return (
                      <div
                        key={note.note_id}
                        title={isDirectory ? t("trace.assetToggleDir") : undefined}
                        className={st(`bg-sol-base02/50 rounded px-2 py-1 ${openable ? "cursor-pointer hover:bg-sol-base02" : ""} ${degraded ? "opacity-60" : ""}`, `bg-sol-base02/50 rounded px-2 py-1 ${openable ? "cursor-pointer hover:bg-sol-base02/70" : ""} ${degraded ? "border border-dashed border-sol-base02" : ""}`)}
                        onClick={() => {
                          if (isDirectory) {
                            // Expanding is the directory's only action: it never opens a tab.
                            if (openable) toggleNoteExpanded(note.note_id);
                            return;
                          }
                          if (!openable) return;
                          if (publicMode) {
                            if (note.openable) onOpenNote?.(note);
                          } else {
                            onOpenFile?.(defaultWorkDir ? `${defaultWorkDir}/${note.content_key}` : note.content_key);
                          }
                        }}
                      >
                        <div className="flex items-center gap-1.5">
                          {isDirectory && (
                            <span className={st("text-[0.55rem] text-sol-base01 shrink-0", "text-xs text-sol-base1 shrink-0")} aria-hidden="true">{expanded ? "▾" : "▸"}</span>
                          )}
                          <span className={st("text-[0.7rem] leading-none shrink-0", "text-xs leading-none shrink-0 text-sol-base1")} aria-hidden="true">{noteIcon(note)}</span>
                          <span className={st("text-[0.6rem] text-sol-base01 min-w-0 truncate", "text-xs text-sol-base1 min-w-0 truncate")}>#{note.note_id}</span>
                          {note.front_matter?.tags?.map((tag: string) => (
                            <span key={tag} className={st("text-[0.55rem] bg-sol-base02 text-sol-base0 px-1 rounded shrink-0", "text-xs bg-sol-base02/50 text-sol-base1 px-1 rounded shrink-0 break-all")}>{tag}</span>
                          ))}
                          {/* Directories never get a share; files keep the existing one. */}
                          {!publicMode && !isDirectory && (
                            <div className="ml-auto shrink-0" onClick={(event) => event.stopPropagation()}>
                              <NoteShareButton
                                noteId={note.note_id}
                                existingShare={note.share_id ? { share_id: note.share_id, has_password: !!note.has_password } : null}
                                mutateTrace={mutateTrace}
                              />
                            </div>
                          )}
                        </div>
                        <div className="flex items-baseline gap-2 mt-0.5">
                          <p className={publicMode ? "text-sm whitespace-pre-wrap min-w-0 break-words text-sol-base1" : `text-[0.7rem] whitespace-pre-wrap min-w-0 break-words ${degraded ? "text-sol-base00" : "text-sol-base1"}`}>
                            {note.content_key}{isDirectory ? "/" : ""}
                          </p>
                          {meta && <span className={st("ml-auto shrink-0 text-[0.6rem] font-mono text-sol-base01", "ml-auto shrink-0 text-xs font-mono text-sol-base1")}>{meta}</span>}
                        </div>
                        {isDirectory && expanded && (
                          <div className="pl-4 pt-1 space-y-0.5">
                            {(note.entries ?? []).map((entry) => {
                              const entryOpenable = !publicMode && entry.kind === "file" && !!onOpenFile;
                              return (
                                <div
                                  key={entry.path}
                                  className={st(`flex items-center gap-2 ${entryOpenable ? "cursor-pointer hover:bg-sol-base02" : ""}`, `flex items-center gap-2 ${entryOpenable ? "cursor-pointer hover:bg-sol-base02/70" : ""}`)}
                                  onClick={(event) => {
                                    // A subdirectory row has no action; still keep
                                    // the click from collapsing/expanding its parent.
                                    event.stopPropagation();
                                    if (!entryOpenable) return;
                                    onOpenFile?.(defaultWorkDir ? `${defaultWorkDir}/${entry.path}` : entry.path);
                                  }}
                                >
                                  <span className={st("text-[0.65rem] text-sol-base1 min-w-0 truncate", "text-sm text-sol-base1 min-w-0 truncate")} title={`${entry.name}${entry.kind === "dir" ? "/" : ""}`}>{entry.name}{entry.kind === "dir" ? "/" : ""}</span>
                                  <span className={st("ml-auto shrink-0 text-[0.6rem] font-mono text-sol-base01", "ml-auto shrink-0 text-xs font-mono text-sol-base1")}>{entryMetaLabel(entry, t, language)}</span>
                                </div>
                              );
                            })}
                            {(note.entries ?? []).length === 0 && (
                              <div className={st("text-[0.6rem] text-sol-base01 italic", "text-xs text-sol-base1 italic")}>{t("trace.assetEmptyDir")}</div>
                            )}
                            {note.truncated && (
                              <div className={st("text-[0.6rem] text-sol-base01 italic", "text-xs text-sol-base1 italic")}>
                                {t("trace.assetTruncated", { count: note.entries?.length ?? 0 })}
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                      );
                    })}
                  </div>
                )}
              </div>
            )}

            {/* Calendar Events */}
            {traceEvents && traceEvents.length > 0 && (
              <div className="mt-3 border border-sol-base02 rounded">
                <button
                  type="button"
                  onClick={() => setEventsOpen((v) => !v)}
                  aria-expanded={eventsOpen}
                  className={st("w-full flex items-center gap-2 px-2 py-1 text-xs text-sol-base01 hover:text-sol-base0 cursor-pointer", "w-full flex items-center gap-2 px-2 py-1 text-xs text-sol-base1 hover:text-sol-base2 cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-sol-blue")}
                >
                  <span className={st("text-[0.6rem]", "text-xs")} aria-hidden="true">{eventsOpen ? "▼" : "▶"}</span>
                  <svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <rect x="3" y="4" width="18" height="18" rx="2" ry="2" /><line x1="16" y1="2" x2="16" y2="6" /><line x1="8" y1="2" x2="8" y2="6" /><line x1="3" y1="10" x2="21" y2="10" />
                  </svg>
                  <span className={st("font-medium text-sol-base0", "font-medium text-sol-base1")}>{t("trace.calendarEvents", { count: traceEvents.length })}</span>
                </button>
                {eventsOpen && (
                  <div className="px-2 pb-2 space-y-1">
                    {traceEvents.map((ev) => (
                      <div
                        key={ev.event_id}
                        className={st(`bg-sol-base02/50 rounded px-2 py-1 ${onSelectCalendarEvent ? "cursor-pointer hover:bg-sol-base02" : ""}`, `bg-sol-base02/50 rounded px-2 py-1 ${onSelectCalendarEvent ? "cursor-pointer hover:bg-sol-base02/70" : ""}`)}
                        onClick={onSelectCalendarEvent ? () => onSelectCalendarEvent(ev.start_time) : undefined}
                        title={onSelectCalendarEvent ? t("trace.openInCalendar") : undefined}
                      >
                        <div className="flex items-center gap-1.5">
                          <span className={st("text-[0.7rem] text-sol-base1 truncate min-w-0 flex-1", "text-sm text-sol-base1 truncate min-w-0 flex-1")} title={ev.summary}>{ev.summary}</span>
                          {ev.source && (
                            <span className={st("text-[0.55rem] bg-sol-base02 text-sol-base0 px-1 rounded shrink-0", "text-xs bg-sol-base02/50 text-sol-base1 px-1 rounded shrink-0 break-all")}>{ev.source}</span>
                          )}
                        </div>
                        <div className={st("text-[0.65rem] text-sol-base01 mt-0.5", "text-xs text-sol-base1 mt-0.5")}>
                          {formatEventTime(ev, language)}{ev.all_day ? ` · ${t("trace.allDay")}` : ""}
                        </div>
                        {ev.description && (
                          <p className={st("text-[0.65rem] text-sol-base0 whitespace-pre-wrap mt-0.5", "text-sm text-sol-base1 whitespace-pre-wrap break-words mt-0.5")}>{ev.description}</p>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
