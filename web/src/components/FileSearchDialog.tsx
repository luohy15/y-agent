import { Fragment, useState, useEffect, useRef, useCallback } from "react";
import { API, authFetch } from "../api";
import { runHostCommand } from "../host/commands";
import { useI18n } from "../i18n";
import {
  buildBackendResultEntries,
  buildPaletteEntries,
  highlightSegments,
  splitFilePath,
  type PaletteEntry,
  type PaletteGroup,
  type PaletteModule,
  type PaletteTabMeta,
} from "../utils/paletteEntries";
import { entryShortcutLabel, moduleChatShortcutLabel } from "../utils/platform";
import { roleLabel } from "./badges";
import type { RecentOpenedEntry } from "../utils/fileWorkspace";

interface FileSearchDialogProps {
  open: boolean;
  onClose: () => void;
  onSelectFile: (path: string) => void;
  vmName?: string | null;
  workDir?: string;
  openFiles?: string[];
  recentOpened?: RecentOpenedEntry[];
  modules?: PaletteModule[];
  tabMeta?: Record<string, PaletteTabMeta>;
  onOpenModuleChat?: (slug: string) => void;
  onPrefetchModuleChat?: (slug: string) => void;
  openingModuleChat?: boolean;
  onCloseAll?: () => void;
  onCloseFile?: (path: string) => void;
  entryChatId?: string | null;
  onSelectEntry?: () => void;
}

const FILE_ICON_PATH = "M6 4.5 2.5 8 6 11.5M10 4.5 13.5 8 10 11.5M9 2.5l-2 11";

export default function FileSearchDialog({
  open,
  onClose,
  onSelectFile,
  vmName,
  workDir,
  openFiles = [],
  recentOpened = [],
  modules = [],
  tabMeta = {},
  onOpenModuleChat,
  onPrefetchModuleChat,
  openingModuleChat = false,
  onCloseAll,
  onCloseFile,
  entryChatId,
  onSelectEntry,
}: FileSearchDialogProps) {
  const { t, language } = useI18n();
  const vmQuery = (vmName ? `&vm_name=${encodeURIComponent(vmName)}` : "") + (workDir ? `&work_dir=${encodeURIComponent(workDir)}` : "");
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<string[]>([]);
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [loading, setLoading] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const [searched, setSearched] = useState(false);
  const searchAbortRef = useRef<AbortController | null>(null);

  // Focus input when opened
  useEffect(() => {
    if (open) {
      setQuery("");
      setResults([]);
      setSelectedIndex(0);
      setSearched(false);
      setTimeout(() => inputRef.current?.focus(), 0);
    } else {
      searchAbortRef.current?.abort();
      searchAbortRef.current = null;
    }
  }, [open]);

  // Escape closes the dialog from any focus inside or outside it.
  useEffect(() => {
    if (!open) return;
    const handleEscape = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", handleEscape);
    return () => window.removeEventListener("keydown", handleEscape);
  }, [open, onClose]);

  const doSearch = useCallback(async (q: string) => {
    if (!q.trim()) {
      setResults([]);
      return;
    }
    searchAbortRef.current?.abort();
    const ac = new AbortController();
    searchAbortRef.current = ac;
    setLoading(true);
    setSearched(true);
    try {
      const searchPath = workDir || ".";
      // Module-owned search route (todo 3068 cut); host shell owns the dialog (todo 3084 H4).
      const res = await authFetch(`${API}/api/module/file/search?q=${encodeURIComponent(q.trim())}&path=${encodeURIComponent(searchPath)}${vmQuery}`, { signal: ac.signal });
      const data = await res.json();
      if (ac.signal.aborted) return;
      setResults(data.files || []);
      setSelectedIndex(0);
    } catch {
      if (ac.signal.aborted) return;
      setResults([]);
    } finally {
      if (!ac.signal.aborted) setLoading(false);
    }
  }, [vmQuery, workDir]);

  const moduleSlugOf = (entry: PaletteEntry): string | null => {
    if (entry.kind === "module") return entry.slug;
    return entry.kind === "tab" ? entry.moduleSlug ?? null : null;
  };

  const handleSelect = (entry: PaletteEntry) => {
    if (entry.kind === "entry") {
      onSelectEntry?.();
      onClose();
      return;
    }
    if (entry.kind === "module") {
      runHostCommand("module.openView", { slug: entry.slug });
    } else {
      onSelectFile(entry.path);
    }
    onClose();
  };

  const handleOpenModuleFullView = (entry: PaletteEntry, slug: string) => {
    if (entry.kind === "entry") return;
    if (entry.kind === "module") {
      runHostCommand("module.openView", { slug });
    } else {
      onSelectFile(entry.path);
    }
    onClose();
  };

  const handleOpenModuleChat = (slug: string) => {
    onOpenModuleChat?.(slug);
    onClose();
  };

  const pinnedEntry = entryChatId && onSelectEntry
    ? { label: roleLabel("entry", language), keywords: ["主入口", "入口", "entry", "gateway"] }
    : null;
  const displayList: PaletteEntry[] = searched
    ? buildBackendResultEntries(results, recentOpened, modules, query, tabMeta, openFiles, pinnedEntry)
    : buildPaletteEntries(openFiles, modules, query, tabMeta, recentOpened, pinnedEntry);
  const activeIndex = Math.min(selectedIndex, Math.max(0, displayList.length - 1));
  const chatShortcut = moduleChatShortcutLabel();
  const showGroups = !searched && !query.trim();

  const renderHighlighted = (text: string, selected: boolean) =>
    highlightSegments(text, query).map((segment, index) => {
      if (!segment.match) return <Fragment key={index}>{segment.text}</Fragment>;
      return (
        <span
          key={index}
          className={`rounded-[2px] py-px ${selected ? "bg-sol-cyan/[0.32] text-sol-base2" : "bg-sol-cyan/20 text-sol-base1"}`}
        >
          {segment.text}
        </span>
      );
    });

  // Open-tab rows get a close control; its click is stopped so it never
  // selects or opens the row. Query-state rows are never closable.
  const renderCloseButton = (entry: PaletteEntry, selected: boolean) => {
    if (!entry.closable || entry.kind !== "tab" || !onCloseFile) return null;
    const label = t("tab.close", { label: entry.label });
    return (
      <button
        type="button"
        onClick={(e) => { e.stopPropagation(); onCloseFile(entry.path); }}
        aria-label={label}
        title={label}
        className={`shrink-0 inline-flex items-center justify-center w-[18px] h-[18px] p-0 rounded-[3px] border-0 bg-transparent text-sm leading-none cursor-pointer text-sol-base01 hover:bg-sol-base01/20 hover:text-sol-base1 ${
          selected ? "opacity-100 text-sol-base0" : "opacity-55 group-hover:opacity-100"
        }`}
      >
        &times;
      </button>
    );
  };

  const renderGroupLabel = (group: PaletteGroup, first: boolean) => {
    if (group === "entry") return null;
    const label = group === "open-tabs"
      ? "Open tabs"
      : group === "recent"
        ? t("palette.recentlyOpened")
        : "Modules";
    return (
      <div
        className={`flex items-center gap-2 px-3.5 pb-1 text-[10px] uppercase tracking-[0.06em] text-sol-base01 select-none ${
          first ? "pt-1" : "mt-1 border-t border-sol-base01/20 pt-2"
        }`}
      >
        <span>{label}</span>
        {group === "open-tabs" && onCloseAll && (
          <button
            type="button"
            onClick={() => { onCloseAll(); onClose(); }}
            className="ml-auto text-[10px] normal-case tracking-normal text-sol-base01 hover:text-sol-base1 cursor-pointer"
            title="Close all open files"
          >
            Close all
          </button>
        )}
      </div>
    );
  };

  const renderRow = (entry: PaletteEntry, i: number) => {
    const selected = i === activeIndex;
    const slug = moduleSlugOf(entry);
    const rowClass = `relative flex items-center gap-[9px] h-[31px] px-3.5 text-[12.5px] leading-none cursor-pointer whitespace-nowrap group ${
      selected
        ? "bg-sol-base02 text-sol-base1 before:absolute before:left-0 before:top-[5px] before:bottom-[5px] before:w-[2px] before:rounded-r-[2px] before:bg-sol-cyan"
        : "text-sol-base0 hover:bg-sol-base02/60"
    }`;
    if (entry.kind === "entry") {
      const subtitle = t("palette.entrySubtitle");
      return (
        <div
          key="entry"
          data-testid="palette-entry-row"
          onClick={() => handleSelect(entry)}
          className={rowClass}
        >
          <svg className="shrink-0 w-3.5 h-3.5 text-sol-cyan opacity-85" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M3 11.5 12 4l9 7.5" />
            <path d="M5.5 10v9.5h13V10" />
            <path d="M10 19.5v-5h4v5" />
          </svg>
          <span className="shrink-0 max-w-[62%] truncate font-semibold text-sol-base1">
            {renderHighlighted(entry.label, selected)}
          </span>
          <span className={`flex-1 min-w-0 truncate text-[11.5px] ${selected ? "text-sol-base0" : "text-sol-base01"}`}>
            {renderHighlighted(query.trim() ? `gateway · ${subtitle}` : subtitle, selected)}
          </span>
          <span className="shrink-0 inline-flex items-center px-1.5 py-0.5 rounded border border-sol-cyan/35 bg-sol-cyan/10 text-sol-cyan text-[9.5px] tracking-[0.02em] whitespace-nowrap">
            {t("palette.pinned")}
          </span>
          <kbd className="shrink-0 inline-flex items-center justify-center min-w-[18px] h-[17px] px-1 border border-sol-base01/40 rounded-[3px] text-sol-base0 text-[10px] leading-none font-mono">
            {entryShortcutLabel()}
          </kbd>
        </div>
      );
    }
    if (slug) {
      return (
        <div
          key={`tab:${entry.kind === "tab" ? entry.path : entry.slug}`}
          data-module-slug={slug}
          onClick={() => handleSelect(entry)}
          className={rowClass}
        >
          <svg className="shrink-0 w-3.5 h-3.5 text-sol-cyan opacity-85" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
            <rect x="2.2" y="2.2" width="4.8" height="4.8" />
            <rect x="9" y="2.2" width="4.8" height="4.8" />
            <rect x="2.2" y="9" width="4.8" height="4.8" />
            <rect x="9" y="9" width="4.8" height="4.8" />
          </svg>
          <span className="shrink-0 max-w-[48%] truncate">
            {renderHighlighted(entry.label, selected)}
          </span>
          <span className={`flex-1 min-w-0 truncate text-[11.5px] ${selected ? "text-sol-base0" : "text-sol-base01"}`}>
            {renderHighlighted(entry.kind === "module" ? entry.slug : entry.moduleSlug ?? "", selected)}
          </span>
          <div className="inline-flex items-center gap-1 shrink-0">
            <button
              type="button"
              onClick={(e) => { e.stopPropagation(); handleOpenModuleFullView(entry, slug); }}
              onFocus={() => setSelectedIndex(i)}
              title={t("shell.openFullView", { label: entry.label })}
              className="shrink-0 cursor-pointer rounded-[3px] border border-sol-base01/30 bg-sol-base02/45 px-1.5 py-0.5 text-[10px] leading-[1.4] whitespace-nowrap text-sol-base0 hover:text-sol-base1 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue"
            >
              {t("module.fullViewButton")}
            </button>
            {onOpenModuleChat && (
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); handleOpenModuleChat(slug); }}
                onPointerEnter={() => onPrefetchModuleChat?.(slug)}
                onFocus={() => { setSelectedIndex(i); onPrefetchModuleChat?.(slug); }}
                disabled={openingModuleChat}
                title={t("module.managerButtonShortcut", { shortcut: chatShortcut })}
                aria-keyshortcuts="Meta+Enter Control+Enter"
                className="shrink-0 cursor-pointer rounded-[3px] border border-sol-blue/45 bg-sol-blue/15 px-1.5 py-0.5 text-[10px] leading-[1.4] whitespace-nowrap text-sol-blue hover:bg-sol-blue/25 disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue"
              >
                {t("module.managerButton")}
              </button>
            )}
          </div>
          {renderCloseButton(entry, selected)}
        </div>
      );
    }
    const ordinaryFile = entry.kind === "tab" && entry.label === entry.path;
    const parts = entry.kind === "tab"
      ? ordinaryFile ? splitFilePath(entry.path) : { name: entry.label, dir: "" }
      : { name: entry.label, dir: entry.slug };
    return (
      <div
        key={`tab:${entry.kind === "tab" ? entry.path : entry.slug}`}
        onClick={() => handleSelect(entry)}
        className={rowClass}
      >
        <svg className="shrink-0 w-3.5 h-3.5 text-sol-yellow opacity-90" viewBox="0 0 16 16" aria-hidden="true">
          <path d={FILE_ICON_PATH} fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
        <span className="shrink-0 max-w-[62%] truncate">
          {renderHighlighted(parts.name, selected)}
        </span>
        <span className={`flex-1 min-w-0 truncate text-[11.5px] ${selected ? "text-sol-base0" : "text-sol-base01"}`}>
          {renderHighlighted(parts.dir, selected)}
        </span>
        {renderCloseButton(entry, selected)}
      </div>
    );
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setSelectedIndex((activeIndex + 1) % (displayList.length || 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setSelectedIndex((activeIndex - 1 + (displayList.length || 1)) % (displayList.length || 1));
    } else if (e.key === "Enter") {
      // Cmd/Ctrl+Enter is the selected module row's Chat shortcut, handled on
      // the dialog so it works from any focus inside the dialog.
      if (e.metaKey || e.ctrlKey) return;
      e.preventDefault();
      if (displayList.length > 0) {
        handleSelect(displayList[activeIndex]);
      } else {
        doSearch(query);
      }
    }
  };

  const handleDialogKeyDown = (e: React.KeyboardEvent) => {
    if (e.key !== "Enter" || !(e.metaKey || e.ctrlKey) || e.altKey || e.shiftKey || e.repeat) return;
    // Resolve the row that owns the keyboard focus (a row's action button) so
    // the shortcut always targets the row the user is focused on; fall back to
    // the selected row when focus is in the search input or dialog chrome.
    const focusedSlug = (e.target as Element | null)?.closest?.("[data-module-slug]")?.getAttribute("data-module-slug") ?? null;
    const entry = displayList[activeIndex];
    const slug = focusedSlug || (entry ? moduleSlugOf(entry) : null);
    if (!slug || !onOpenModuleChat || openingModuleChat) return;
    e.preventDefault();
    handleOpenModuleChat(slug);
  };

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center px-4 pt-[12vh] sm:px-0 sm:pt-[15vh]" onClick={onClose}>
      <div
        className="w-full max-w-lg bg-sol-base03 border border-sol-base01/55 rounded shadow-float overflow-hidden"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={handleDialogKeyDown}
      >
        <div className="flex items-center gap-3 h-12 px-4 border-b border-sol-base01/30 bg-sol-base02/[0.42] sm:h-11 sm:px-3.5">
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => {
              searchAbortRef.current?.abort();
              setLoading(false);
              setQuery(e.target.value);
              setSelectedIndex(0);
              setSearched(false);
              setResults([]);
            }}
            onKeyDown={handleKeyDown}
            placeholder="Search tabs, modules, or files..."
            className="flex-1 min-w-0 bg-transparent text-[15px] text-sol-base1 outline-none placeholder:text-sol-base01 sm:text-[13px]"
          />
          {loading && <span className="text-sol-base01 text-xs shrink-0">...</span>}
          <span className="shrink-0 text-[11px] text-sol-base01 whitespace-nowrap select-none max-[560px]:hidden">
            {t("palette.recentlyOpenedHint")}
          </span>
        </div>
        {displayList.length > 0 && (
          <div className="max-h-[380px] overflow-y-auto py-[5px] [scrollbar-width:thin]">
            {displayList.map((entry, i) => {
              const showLabel = showGroups && (i === 0 || displayList[i - 1].group !== entry.group);
              return (
                <Fragment key={entry.kind === "entry" ? "entry" : entry.kind === "tab" ? `tab:${entry.path}` : `module:${entry.slug}`}>
                  {showLabel && renderGroupLabel(entry.group, i === 0)}
                  {renderRow(entry, i)}
                </Fragment>
              );
            })}
          </div>
        )}
        {searched && query && !loading && results.length === 0 && (
          <div className="px-3.5 py-3 text-xs text-sol-base01 italic">No files found</div>
        )}
        <div className="flex items-center gap-3.5 px-3.5 py-[7px] border-t border-sol-base01/25 text-[10.5px] text-sol-base01">
          <span className="inline-flex items-center gap-1">
            <span className="inline-flex items-center justify-center min-w-[17px] h-[17px] px-1 border border-sol-base01/40 rounded-[3px] text-sol-base0 text-[10px] leading-none">↑</span>
            <span className="inline-flex items-center justify-center min-w-[17px] h-[17px] px-1 border border-sol-base01/40 rounded-[3px] text-sol-base0 text-[10px] leading-none">↓</span>
            {t("palette.footerSelect")}
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="inline-flex items-center justify-center min-w-[17px] h-[17px] px-1 border border-sol-base01/40 rounded-[3px] text-sol-base0 text-[10px] leading-none">↵</span>
            {t("palette.footerOpen")}
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="inline-flex items-center justify-center min-w-[17px] h-[17px] px-1 border border-sol-base01/40 rounded-[3px] text-sol-base0 text-[10px] leading-none">esc</span>
            {t("palette.footerClose")}
          </span>
        </div>
      </div>
    </div>
  );
}
