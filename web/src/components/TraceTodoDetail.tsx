import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import useSWR from "swr";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { API, jsonFetcher } from "../api";
import { actionBadgeClass, actionLabel, priorityColorClass, priorityLabel, statusLabel } from "./badges";
import { DEFAULT_LANGUAGE, formatDateTime, translate, useI18n, type Language } from "../i18n";
import TagsEditor from "./TagsEditor";
import { tagVocabularyKey, toTagSuggestions } from "./tagVocabulary";

export interface TodoHistoryEntry {
  timestamp: string;
  action: string;
  note?: string;
}

export interface TodoNoteInfo {
  note_id: string;
  content_key: string;
  front_matter?: Record<string, unknown> | null;
  share_id?: string;
  has_password?: boolean;
  /** Public projection: the share can serve this note's sealed body. */
  openable?: boolean;
}

export interface TodoInfo {
  todo_id: string;
  name: string;
  status: string;
  desc?: string;
  tags?: string[];
  priority?: string;
  /** Optional per-task language: absent/null inherits the account preference. */
  language?: string | null;
  /** Read-only. Resolved language and where it came from (todo / account). */
  effective_language?: string;
  language_source?: string;
  due_date?: string;
  progress?: string;
  completed_at?: string;
  handle_chat?: string | null;
  /** Read-only. Chat to open: the handle while it is live, else newest leader/newest chat. */
  open_chat?: string | null;
  /** Read-only. Earliest outstanding wakeup, milliseconds. Not part of a save. */
  next_wakeup_at_unix?: number | null;
  /** Read-only. Same-owner pending publication waiter. Not part of a save. */
  has_pending_release_waiter?: boolean | null;
  created_at?: string;
  updated_at?: string;
  history?: TodoHistoryEntry[];
  notes?: TodoNoteInfo[];
}

export interface TodoPatch {
  name?: string;
  status?: string;
  desc?: string | null;
  tags?: string[] | null;
  priority?: string | null;
  due_date?: string | null;
  progress?: string | null;
  language?: string | null;
}

interface TraceTodoDetailProps {
  todoInfo: TodoInfo;
  open: boolean;
  setOpen: (v: boolean) => void;
  historyOpen: boolean;
  setHistoryOpen: (v: boolean) => void;
  /** When provided, the panel becomes editable; on Save we forward the patch (only dirty
   *  fields). When undefined, the panel is read-only (share / public view). */
  onSave?: (patch: TodoPatch) => Promise<void>;
  /** Notify parent when the dirty state of the patch buffer flips. Used to put a
   *  navigation guard on todo switches. */
  onDirtyChange?: (dirty: boolean) => void;
  /** When provided, a plain left-click on a shared-note link calls this instead of
   *  navigating (the `href`/new-tab still works for cmd-click / right-click). */
  onOpenNote?: (note: TodoNoteInfo) => void;
  /** Authenticated navigation to the handle or awaiting reply chat. Carries the
   * todo id so the host opens the chat filtered to this todo (todo 4996). */
  onSelectChat?: (chatId: string, todoId?: string) => void;
  /** Public share pages keep the current (post-4996) styling. */
  modernStyle?: boolean;
}

/** Same wording as the todo module: overdue only once the receipt is past due. */
export function wakeupLabel(
  todo: TodoInfo,
  nowMs: number = Date.now(),
  language: Language = DEFAULT_LANGUAGE,
): string | null {
  if (todo.status !== "active") return null;
  const ms = todo.next_wakeup_at_unix;
  if (typeof ms !== "number" || !Number.isFinite(ms)) return null;
  const stamp = formatDateTime(ms, language);
  return translate(
    language,
    ms < nowMs ? "todoDetail.wakeupOverdue" : "todoDetail.wakeupScheduled",
    { stamp },
  );
}

/** Same strictness as the CLI: only an active todo and a real boolean true. */
export function releaseSlotLabel(
  todo: TodoInfo,
  language: Language = DEFAULT_LANGUAGE,
): string | null {
  if (todo.status !== "active") return null;
  if (todo.has_pending_release_waiter !== true) return null;
  return translate(language, "todoDetail.waitingRelease");
}

const STATUS_OPTIONS = ["pending", "active", "awaiting", "completed", "deleted"] as const;
const PRIORITY_OPTIONS = ["none", "high", "medium", "low"] as const;
/** Per-task language choices (todo 4687); "" inherits the account preference. */
const LANGUAGE_OPTIONS = ["", "en", "zhs"] as const;

/** Priority is expressed as base1 text plus a colored dot (todo 4996 r2 repair):
 * Solarized semantic colors fail 4.5:1 as small text in light and dark, so the
 * dot/border carries the hue while the label stays base1. */
function priorityDotClass(priority: string): string {
  if (priority === "high") return "bg-sol-red";
  if (priority === "medium") return "bg-sol-yellow";
  if (priority === "low") return "bg-sol-green";
  return "bg-sol-base1";
}

/** Read-only Markdown prose tokens pinned to base1 so light/dark body, code
 * and pre text pass 4.5:1 without touching the global .prose defaults. */
const detailProseStyle = {
  "--tw-prose-body": "var(--color-sol-base1)",
  "--tw-prose-headings": "var(--color-sol-base1)",
  "--tw-prose-links": "var(--color-sol-base1)",
  "--tw-prose-bold": "var(--color-sol-base1)",
  "--tw-prose-counters": "var(--color-sol-base1)",
  "--tw-prose-bullets": "var(--color-sol-base1)",
  "--tw-prose-quotes": "var(--color-sol-base1)",
  "--tw-prose-code": "var(--color-sol-base1)",
  "--tw-prose-pre-code": "var(--color-sol-base1)",
  "--tw-prose-pre-bg": "transparent",
  "--tw-prose-th-borders": "var(--color-sol-base02)",
  "--tw-prose-td-borders": "var(--color-sol-base02)",
} as CSSProperties;

const legacyInputClass = "y-field w-full text-sol-base1 rounded px-2 py-1 text-xs";
const modernInputClass = "y-field w-full text-sol-base1 rounded px-2 py-1 text-sm placeholder:text-sol-base1";
const modernBodyInputClass = "y-field w-full text-sol-base1 rounded px-2 py-1 text-sm leading-normal placeholder:text-sol-base1";

// Cap auto-grow so a huge field still scrolls instead of taking over the panel.
const MAX_EXPANDED_HEIGHT = 600;

const getTextareaRowsHeight = (el: HTMLTextAreaElement) => {
  const styles = window.getComputedStyle(el);
  const rows = el.rows || 1;
  const fontSize = Number.parseFloat(styles.fontSize) || 12;
  const lineHeight = Number.parseFloat(styles.lineHeight) || fontSize * 1.2;
  const padding =
    (Number.parseFloat(styles.paddingTop) || 0) +
    (Number.parseFloat(styles.paddingBottom) || 0);
  const border =
    styles.boxSizing === "border-box"
      ? (Number.parseFloat(styles.borderTopWidth) || 0) +
        (Number.parseFloat(styles.borderBottomWidth) || 0)
      : 0;

  return Math.ceil(lineHeight * rows + padding + border);
};

const autoResize = (el: HTMLTextAreaElement | null) => {
  if (!el) return;
  el.style.height = "auto";
  const minHeight = getTextareaRowsHeight(el);
  const nextHeight = Math.min(Math.max(el.scrollHeight, minHeight), MAX_EXPANDED_HEIGHT);
  el.style.height = `${nextHeight}px`;
};

export default function TraceTodoDetail({
  todoInfo,
  open,
  setOpen,
  historyOpen,
  setHistoryOpen,
  onSave,
  onDirtyChange,
  onOpenNote,
  onSelectChat,
  modernStyle = false,
}: TraceTodoDetailProps) {
  const { t, language } = useI18n();
  const st = (legacy: string, current: string) => (modernStyle ? current : legacy);
  const inputClass = modernStyle ? modernInputClass : legacyInputClass;
  const bodyInputClass = modernStyle ? modernBodyInputClass : legacyInputClass;
  const labelCls = st("text-sol-base01", "text-sol-base1");
  const valueCls = st("text-sol-base0", "text-sol-base1");
  const editable = !!onSave;
  const [patch, setPatch] = useState<TodoPatch>({});
  const [tagsEditorKey, setTagsEditorKey] = useState(0);
  const [saving, setSaving] = useState(false);
  const descRef = useRef<HTMLTextAreaElement>(null);
  const progressRef = useRef<HTMLTextAreaElement>(null);

  const dirty = Object.keys(patch).length > 0;
  const { data: tagVocabulary } = useSWR(
    tagVocabularyKey(API, editable),
    jsonFetcher,
    { revalidateOnFocus: false },
  );
  const tagSuggestions = useMemo(() => toTagSuggestions(tagVocabulary), [tagVocabulary]);

  // Drop the patch buffer when we navigate to a different todo. The parent confirms
  // discard-on-switch via onDirtyChange before actually updating todoInfo.todo_id.
  useEffect(() => {
    setPatch({});
    setTagsEditorKey((k) => k + 1);
  }, [todoInfo.todo_id]);

  // Mirror dirty state to parent so it can install a navigation guard.
  useEffect(() => {
    onDirtyChange?.(dirty);
    return () => onDirtyChange?.(false);
  }, [dirty, onDirtyChange]);

  const handleCancel = () => {
    setPatch({});
    setTagsEditorKey((k) => k + 1);
  };

  // Effective values: patch overrides server value
  const nameValue = patch.name ?? todoInfo.name ?? "";
  const statusValue = patch.status ?? todoInfo.status ?? "pending";
  const descValue = patch.desc !== undefined ? (patch.desc ?? "") : (todoInfo.desc ?? "");
  const priorityValue = patch.priority !== undefined ? (patch.priority ?? "") : (todoInfo.priority ?? "");
  const languageValue = patch.language !== undefined ? (patch.language ?? "") : (todoInfo.language ?? "");
  // "" inherits the account preference; the account value is only on the payload
  // when it is the current source, so the hint omits the number otherwise.
  const languageAccountValue = todoInfo.language_source === "account" ? (todoInfo.effective_language ?? "") : "";
  const languageLabel = languageValue
    ? t("todoDetail.languageSourceTodo")
    : t("todoDetail.languageSourceAccount");
  const languageEffective = languageValue || languageAccountValue;
  const dueValue = patch.due_date !== undefined ? (patch.due_date ?? "") : (todoInfo.due_date ?? "");
  const tagsValue: string[] = patch.tags !== undefined ? (patch.tags ?? []) : (todoInfo.tags ?? []);
  const progressValue = patch.progress !== undefined ? (patch.progress ?? "") : (todoInfo.progress ?? "");
  const sharedNotes = (todoInfo.notes ?? []).filter((note) => note.share_id);
  const talkChat = todoInfo.open_chat ?? todoInfo.handle_chat;
  const wakeupText = editable ? wakeupLabel(todoInfo, Date.now(), language) : null;
  const releaseText = editable ? releaseSlotLabel(todoInfo, language) : null;

  // Auto-grow the textareas to fit their content. Recompute on content change, todo
  // switch, and panel open (the textarea only mounts when open).
  useLayoutEffect(() => {
    autoResize(descRef.current);
    const frame = requestAnimationFrame(() => autoResize(descRef.current));
    return () => cancelAnimationFrame(frame);
  }, [descValue, todoInfo.todo_id, open, editable]);
  useLayoutEffect(() => {
    autoResize(progressRef.current);
    const frame = requestAnimationFrame(() => autoResize(progressRef.current));
    return () => cancelAnimationFrame(frame);
  }, [progressValue, todoInfo.todo_id, open, editable]);

  // Set a field on the patch, or drop it if it matches the original server value.
  const setNullableField = (key: "desc" | "priority" | "due_date" | "progress", value: string | null) => {
    setPatch((p) => {
      const next = { ...p };
      const orig = (todoInfo[key] ?? null) as string | null;
      if ((value ?? null) === orig) {
        delete next[key];
      } else {
        next[key] = value;
      }
      return next;
    });
  };

  const handleName = (v: string) => {
    setPatch((p) => {
      const next = { ...p };
      if (v === todoInfo.name) delete next.name;
      else next.name = v;
      return next;
    });
  };
  const handleStatus = (v: string) => {
    setPatch((p) => {
      const next = { ...p };
      if (v === todoInfo.status) delete next.status;
      else next.status = v;
      return next;
    });
  };
  const handleLanguage = (v: string) => {
    setPatch((p) => {
      const next = { ...p };
      const orig = todoInfo.language ?? null;
      if ((v || null) === orig) delete next.language;
      else next.language = v || null;
      return next;
    });
  };
  const handleDesc = (v: string) => setNullableField("desc", v.length ? v : null);
  const handlePriority = (v: string) => setNullableField("priority", v === "none" || v === "" ? null : v);
  const handleDue = (v: string) => setNullableField("due_date", v.length ? v : null);
  const handleProgress = (v: string) => setNullableField("progress", v.length ? v : null);

  const sameTags = (a: string[], b: string[]) => a.length === b.length && a.every((v, i) => v === b[i]);
  const commitTags = (next: string[]) => {
    setPatch((p) => {
      const orig = todoInfo.tags ?? [];
      const stored = next.length ? next : null;
      const np = { ...p };
      if (sameTags(next, orig)) {
        delete np.tags;
      } else {
        np.tags = stored;
      }
      return np;
    });
  };
  const handleSave = async () => {
    if (!onSave || !dirty) return;
    setSaving(true);
    try {
      await onSave(patch);
      setPatch({});
      setTagsEditorKey((k) => k + 1);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="mb-3 border border-sol-base02 rounded">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className={st("w-full flex items-center gap-2 px-2 py-1 text-xs text-sol-base01 hover:text-sol-base0 cursor-pointer", "w-full flex items-center gap-2 px-2 py-1 text-xs text-sol-base1 hover:text-sol-base2 cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-sol-blue")}
      >
        <span className={st("text-[0.6rem]", "text-xs")} aria-hidden="true">{open ? "▼" : "▶"}</span>
        <span className={st("font-medium text-sol-base0", "font-medium text-sol-base1")}>{t("todoDetail.title")}</span>
      </button>
      {open && (
        <>
          <div className="px-2 pb-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
            {editable ? (
              <>
                <span className={`${labelCls} pt-1`}>{t("todoDetail.name")}</span>
                <input
                  value={nameValue}
                  onChange={(e) => handleName(e.target.value)}
                  className={inputClass}
                />

                <span className={`${labelCls} pt-1`}>{t("todoDetail.status")}</span>
                <select
                  value={statusValue}
                  onChange={(e) => handleStatus(e.target.value)}
                  className={inputClass}
                >
                  {STATUS_OPTIONS.map((s) => (
                    <option key={s} value={s}>{statusLabel(s, language)}</option>
                  ))}
                </select>

                {wakeupText && (
                  <>
                    <span className={`${labelCls} pt-1`}>{t("todoDetail.wakeup")}</span>
                    <span className={valueCls}>{wakeupText}</span>
                  </>
                )}

                {releaseText && (
                  <>
                    <span className={`${labelCls} pt-1`}>{t("todoDetail.release")}</span>
                    <span className={valueCls}>{releaseText}</span>
                  </>
                )}

                <span className={`${labelCls} pt-1`}>{t("todoDetail.desc")}</span>
                <textarea
                  ref={descRef}
                  value={descValue}
                  onChange={(e) => handleDesc(e.target.value)}
                  rows={3}
                  placeholder={t("todoDetail.addDescription")}
                  className={`${modernStyle ? bodyInputClass : inputClass} resize-none w-full overflow-y-auto`}
                />


                <span className={`${labelCls} pt-1`}>{t("todoDetail.priority")}</span>
                <select
                  value={priorityValue || "none"}
                  onChange={(e) => handlePriority(e.target.value)}
                  className={inputClass}
                >
                  {PRIORITY_OPTIONS.map((p) => (
                    <option key={p} value={p}>{priorityLabel(p, language)}</option>
                  ))}
                </select>

                <span className={`${labelCls} pt-1`}>{t("todoDetail.language")}</span>
                <div className="flex items-center gap-1 min-w-0">
                  <select
                    value={languageValue}
                    onChange={(e) => handleLanguage(e.target.value)}
                    className={`${inputClass} shrink-0`}
                  >
                    <option value="">{t("todoDetail.languageInherit")}</option>
                    {LANGUAGE_OPTIONS.filter((v) => v).map((v) => (
                      <option key={v} value={v}>{v}</option>
                    ))}
                  </select>
                  <span className={st("text-[0.6rem] text-sol-base01 truncate", "text-xs text-sol-base1 truncate")}>
                    {languageEffective ? `${languageEffective} (${languageLabel})` : `(${languageLabel})`}
                  </span>
                </div>

                <span className={`${labelCls} pt-1`}>{t("todoDetail.due")}</span>
                <div className="flex items-center gap-1">
                  <input
                    type="date"
                    value={dueValue}
                    onChange={(e) => handleDue(e.target.value)}
                    className={`${inputClass} flex-1`}
                  />
                  {dueValue && (
                    <button
                      type="button"
                      onClick={() => handleDue("")}
                      className={st("px-1.5 py-0.5 rounded text-[0.6rem] text-sol-base01 hover:text-sol-base0 cursor-pointer", "px-1.5 py-0.5 rounded text-xs text-sol-base1 hover:text-sol-base2 cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue")}
                      title={t("todoDetail.clear")}
                      aria-label={t("todoDetail.clear")}
                    >
                      ×
                    </button>
                  )}
                </div>

                <span className={`${labelCls} pt-1`}>{t("todoDetail.tags")}</span>
                <TagsEditor
                  key={`${todoInfo.todo_id}-${tagsEditorKey}`}
                  value={tagsValue}
                  onChange={commitTags}
                  suggestions={tagSuggestions}
                  allowNew={false}
                />

                <span className={`${labelCls} pt-1`}>{t("todoDetail.progress")}</span>
                <textarea
                  ref={progressRef}
                  value={progressValue}
                  onChange={(e) => handleProgress(e.target.value)}
                  rows={2}
                  placeholder={t("todoDetail.addProgress")}
                  className={`${modernStyle ? bodyInputClass : inputClass} resize-none w-full overflow-y-auto`}
                />

              </>
            ) : (
              <>
                {todoInfo.desc && (
                  <>
                    <span className={labelCls}>{t("todoDetail.desc")}</span>
                    {modernStyle ? (
                      <div
                        className="min-w-0 break-words text-sol-base1 prose prose-sm max-w-none text-sm [&_p]:text-sm [&_p]:my-1 [&_ul]:my-1 [&_ol]:my-1 [&_li]:text-sm [&_code]:text-sm [&_pre]:text-sm [&_pre]:my-1 [&_pre]:overflow-x-auto [&_pre]:border [&_pre]:border-sol-base02 [&_a]:underline [&_a]:decoration-sol-blue [&_h1]:text-base [&_h2]:text-base [&_h3]:text-sm"
                        style={detailProseStyle}
                      >
                        <ReactMarkdown remarkPlugins={[remarkGfm]}>{todoInfo.desc}</ReactMarkdown>
                      </div>
                    ) : (
                      <div className="min-w-0 break-words text-sol-base0 prose prose-sm prose-invert max-w-none [&_p]:my-1 [&_ul]:my-1 [&_ol]:my-1 [&_pre]:my-1 [&_pre]:overflow-x-auto [&_h1]:text-sm [&_h2]:text-sm [&_h3]:text-xs">
                        <ReactMarkdown remarkPlugins={[remarkGfm]}>{todoInfo.desc}</ReactMarkdown>
                      </div>
                    )}
                  </>
                )}
                {todoInfo.priority && (
                  <>
                    <span className={labelCls}>{t("todoDetail.priority")}</span>
                    {modernStyle ? (
                      <span className="inline-flex items-center gap-1 text-sol-base1">
                        <span aria-hidden="true" className={`inline-block w-1.5 h-1.5 rounded-full shrink-0 ${priorityDotClass(todoInfo.priority)}`} />
                        {priorityLabel(todoInfo.priority, language)}
                      </span>
                    ) : (
                      <span className={priorityColorClass(todoInfo.priority)}>{priorityLabel(todoInfo.priority, language)}</span>
                    )}
                  </>
                )}
                {todoInfo.due_date && (
                  <>
                    <span className={labelCls}>{t("todoDetail.due")}</span>
                    <span className={valueCls}>{todoInfo.due_date}</span>
                  </>
                )}
                {todoInfo.tags && todoInfo.tags.length > 0 && (
                  <>
                    <span className={labelCls}>{t("todoDetail.tags")}</span>
                    <div className="flex flex-wrap gap-1">
                      {todoInfo.tags.map((tag) => (
                        <span key={tag} className={st("bg-sol-base02 text-sol-base0 px-1.5 py-0.5 rounded text-[0.6rem]", "bg-sol-base02/50 text-sol-base1 px-1.5 py-0.5 rounded text-xs break-all")}>{tag}</span>
                      ))}
                    </div>
                  </>
                )}
                {todoInfo.progress && (
                  <>
                    <span className={labelCls}>{t("todoDetail.progress")}</span>
                    <span className={st("text-sol-base0 whitespace-pre-wrap", "text-sol-base1 text-sm whitespace-pre-wrap break-words min-w-0")}>{todoInfo.progress}</span>
                  </>
                )}
                {sharedNotes.length > 0 && (
                  <>
                    <span className={labelCls}>{t("todoDetail.notes")}</span>
                    <div className="flex flex-col gap-1 min-w-0">
                      {sharedNotes.map((note) => {
                        const title = typeof note.front_matter?.title === "string" && note.front_matter.title.trim()
                          ? note.front_matter.title.trim()
                          : note.content_key;
                        return (
                          <a
                            key={note.note_id}
                            href={`/n/${note.share_id}`}
                            target="_blank"
                            rel="noopener noreferrer"
                            onClick={(e) => {
                              if (!onOpenNote) return;
                              // Let cmd/ctrl/shift/middle-click keep their open-in-new-tab behavior.
                              if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
                              e.preventDefault();
                              onOpenNote(note);
                            }}
                            className={st("text-sol-blue hover:text-sol-cyan underline underline-offset-2 break-all", "text-sol-base1 underline underline-offset-2 decoration-sol-blue hover:decoration-sol-base1 break-all")}
                          >
                            {title}
                          </a>
                        );
                      })}
                    </div>
                  </>
                )}
              </>
            )}
            {talkChat && (
              <>
                <span className={labelCls}>{t("todoDetail.talkTo")}</span>
                {onSelectChat ? (
                  <button
                    type="button"
                    onClick={() => onSelectChat(talkChat, todoInfo.todo_id)}
                    className={st("font-mono text-sol-blue hover:text-sol-cyan underline underline-offset-2 break-all cursor-pointer", "font-mono text-sol-base1 underline underline-offset-2 decoration-sol-blue hover:decoration-sol-base1 break-all cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue")}
                    title={t("todoDetail.openChat", { chatId: talkChat })}
                  >
                    {talkChat}
                  </button>
                ) : (
                  <span className={st("font-mono text-sol-base0 break-all", "font-mono text-sol-base1 break-all")}>{talkChat}</span>
                )}
              </>
            )}
            {todoInfo.created_at && (
              <>
                <span className={labelCls}>{t("todoDetail.created")}</span>
                <span className={st("text-sol-base0 font-mono text-[0.65rem]", "text-sol-base1 font-mono text-xs")}>{formatDateTime(todoInfo.created_at, language, { seconds: true })}</span>
              </>
            )}
            {todoInfo.updated_at && (
              <>
                <span className={labelCls}>{t("todoDetail.updated")}</span>
                <span className={st("text-sol-base0 font-mono text-[0.65rem]", "text-sol-base1 font-mono text-xs")}>{formatDateTime(todoInfo.updated_at, language, { seconds: true })}</span>
              </>
            )}
            {todoInfo.completed_at && (
              <>
                <span className={labelCls}>{t("todoDetail.completed")}</span>
                <span className={st("text-sol-green font-mono text-[0.65rem]", "text-sol-base1 font-mono text-xs")}>{formatDateTime(todoInfo.completed_at, language, { seconds: true })}</span>
              </>
            )}
          </div>
          {editable && dirty && (
            <div className="px-2 pb-2 flex justify-end gap-1.5">
              <button
                type="button"
                onClick={handleCancel}
                disabled={saving}
                className={st("px-3 py-0.5 rounded text-[0.65rem] bg-sol-base02 text-sol-base0 hover:opacity-90 cursor-pointer disabled:opacity-50", "px-3 py-0.5 rounded text-xs bg-sol-base02/50 text-sol-base1 hover:underline cursor-pointer disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue")}
              >
                {t("todoDetail.cancel")}
              </button>
              <button
                type="button"
                onClick={handleSave}
                disabled={saving}
                className={st("px-3 py-0.5 rounded text-[0.65rem] bg-sol-blue text-sol-base03 hover:opacity-90 cursor-pointer disabled:opacity-50", "px-3 py-0.5 rounded text-xs bg-sol-base1 text-sol-base03 hover:underline cursor-pointer disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue")}
              >
                {saving ? t("todoDetail.saving") : t("todoDetail.save")}
              </button>
            </div>
          )}
          {todoInfo.history && todoInfo.history.length > 0 && (
            <div className="px-2 pb-2">
              <button
                type="button"
                onClick={() => setHistoryOpen(!historyOpen)}
                aria-expanded={historyOpen}
                className={st("flex items-center gap-1.5 text-[0.65rem] text-sol-base01 hover:text-sol-base0 cursor-pointer mb-1", "flex items-center gap-1.5 text-xs text-sol-base1 hover:text-sol-base2 cursor-pointer mb-1 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue")}
              >
                <span className={st("text-[0.55rem]", "text-xs")} aria-hidden="true">{historyOpen ? "▼" : "▶"}</span>
                <span>{t("todoDetail.history", { count: todoInfo.history.length })}</span>
              </button>
              {historyOpen && (
                <div className="ml-1 border-l border-sol-base02 pl-2 space-y-1.5">
                  {todoInfo.history.map((h, i) => (
                    <div key={i} className="flex items-start gap-1.5 relative">
                      <div className={`absolute -left-[calc(0.5rem+1px)] top-1 w-1.5 h-1.5 rounded-full border border-sol-base02 ${st("bg-sol-base01", "bg-sol-base1")}`} />
                      <span className={st("text-[0.6rem] text-sol-base01 font-mono shrink-0", "text-xs text-sol-base1 font-mono shrink-0")}>
                        {formatDateTime(h.timestamp, language, { style: "short" })}
                      </span>
                      <span className={modernStyle ? "text-xs px-1 rounded shrink-0 bg-sol-base02/50 text-sol-base1" : `text-[0.55rem] px-1 rounded shrink-0 ${actionBadgeClass(h.action)}`}>{actionLabel(h.action, language)}</span>
                      {h.note && <span className={st("text-[0.6rem] text-sol-base0 break-all", "text-xs text-sol-base1 break-words min-w-0")}>{h.note}</span>}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
