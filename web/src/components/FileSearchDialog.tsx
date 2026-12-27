import { Fragment, useState, useEffect, useRef, useCallback } from "react";
import { API, authFetch } from "../api";
import { runHostCommand } from "../host/commands";
import { useI18n } from "../i18n";
import { buildPaletteEntries, type PaletteEntry, type PaletteModule, type PaletteTabMeta } from "../utils/paletteEntries";
import { moduleChatShortcutLabel } from "../utils/platform";

interface FileSearchDialogProps {
  open: boolean;
  onClose: () => void;
  onSelectFile: (path: string) => void;
  vmName?: string | null;
  workDir?: string;
  openFiles?: string[];
  modules?: PaletteModule[];
  tabMeta?: Record<string, PaletteTabMeta>;
  onOpenModuleChat?: (slug: string) => void;
  onPrefetchModuleChat?: (slug: string) => void;
  openingModuleChat?: boolean;
  onCloseAll?: () => void;
  onCloseFile?: (path: string) => void;
}

export default function FileSearchDialog({ open, onClose, onSelectFile, vmName, workDir, openFiles = [], modules = [], tabMeta = {}, onOpenModuleChat, onPrefetchModuleChat, openingModuleChat = false, onCloseAll, onCloseFile }: FileSearchDialogProps) {
  const { t } = useI18n();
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
    if (entry.kind === "module") {
      runHostCommand("module.openView", { slug: entry.slug });
    } else {
      onSelectFile(entry.path);
    }
    onClose();
  };

  const handleOpenModuleFullView = (entry: PaletteEntry, slug: string) => {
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

  const displayList: PaletteEntry[] = searched
    ? results.map((path) => ({ kind: "tab", path, label: path }))
    : buildPaletteEntries(openFiles, modules, query, tabMeta);
  const activeIndex = Math.min(selectedIndex, Math.max(0, displayList.length - 1));
  const chatShortcut = moduleChatShortcutLabel();

  // Open-tab rows (not search results or unopened modules) get a dim close
  // control. Its click is stopped so it never selects or opens the row.
  const renderCloseButton = (entry: PaletteEntry) => {
    if (searched || entry.kind !== "tab" || !onCloseFile) return null;
    const label = t("tab.close", { label: entry.label });
    return (
      <button
        type="button"
        onClick={(e) => { e.stopPropagation(); onCloseFile(entry.path); }}
        aria-label={label}
        title={label}
        className="-ml-1.5 flex shrink-0 items-center justify-center px-1.5 py-0.5 text-sm text-sol-base01 hover:text-sol-base1 leading-none cursor-pointer"
      >
        &times;
      </button>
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
    if (e.key === "Escape") {
      onClose();
      return;
    }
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
    <div className="fixed inset-0 z-50 flex items-start justify-center pt-[15vh]" onClick={onClose}>
      <div
        className="w-full max-w-lg bg-sol-base03 border border-sol-base01 rounded shadow-float overflow-hidden"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={handleDialogKeyDown}
      >
        <div className="flex items-center px-3 py-2 border-b border-sol-base02">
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
            className="flex-1 bg-transparent text-sm text-sol-base1 outline-none placeholder:text-sol-base01"
          />
          {loading && <span className="text-sol-base01 text-xs ml-2">...</span>}
          <button
            onClick={() => doSearch(query)}
            className="text-sol-base01 hover:text-sol-base1 cursor-pointer ml-2 shrink-0"
            title="Search"
          >
            <svg className="w-4 h-4" viewBox="0 0 16 16" fill="currentColor">
              <path d="M11.742 10.344a6.5 6.5 0 1 0-1.397 1.398h-.001l3.85 3.85a1 1 0 0 0 1.415-1.414l-3.85-3.85zm-5.242.156a5 5 0 1 1 0-10 5 5 0 0 1 0 10z" />
            </svg>
          </button>
        </div>
        {displayList.length > 0 && (
          <div className="max-h-64 overflow-y-auto py-1">
            {displayList.map((entry, i) => (
              <Fragment key={entry.kind === "tab" ? `tab:${entry.path}` : `module:${entry.slug}`}>
                {!searched && (i === 0 || displayList[i - 1].kind !== entry.kind) && (
                  <div className="flex items-center justify-between px-3 py-1">
                    <span className="text-xs text-sol-base01">{entry.kind === "tab" ? "Open tabs" : "Modules"}</span>
                    {entry.kind === "tab" && onCloseAll && (
                      <button
                        onClick={() => { onCloseAll(); onClose(); }}
                        className="text-xs text-sol-base01 hover:text-sol-base1 cursor-pointer"
                        title="Close all open files"
                      >
                        Close all
                      </button>
                    )}
                  </div>
                )}
                {moduleSlugOf(entry) ? (
                  <div
                    data-module-slug={moduleSlugOf(entry)}
                    onClick={() => handleSelect(entry)}
                    className={`px-3 py-1 text-xs cursor-pointer flex items-center gap-2 ${
                      i === activeIndex ? "bg-sol-base02 text-sol-base1" : "text-sol-base0 hover:bg-sol-base02"
                    }`}
                  >
                    {renderCloseButton(entry)}
                    <span className="flex-1 min-w-0 truncate">{entry.label}</span>
                    <div className="flex items-center gap-1 shrink-0">
                      <button
                        type="button"
                        onClick={(e) => { e.stopPropagation(); handleOpenModuleFullView(entry, moduleSlugOf(entry)!); }}
                        onFocus={() => setSelectedIndex(i)}
                        title={t("shell.openFullView", { label: entry.label })}
                        className="shrink-0 cursor-pointer rounded px-1.5 py-0.5 text-xs bg-sol-base02/50 text-sol-base1 hover:bg-sol-base01/20 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue"
                      >
                        {t("module.fullViewButton")}
                      </button>
                      {onOpenModuleChat && (
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); handleOpenModuleChat(moduleSlugOf(entry)!); }}
                          onPointerEnter={() => onPrefetchModuleChat?.(moduleSlugOf(entry)!)}
                          onFocus={() => { setSelectedIndex(i); onPrefetchModuleChat?.(moduleSlugOf(entry)!); }}
                          disabled={openingModuleChat}
                          title={t("module.managerButtonShortcut", { shortcut: chatShortcut })}
                          aria-keyshortcuts="Meta+Enter Control+Enter"
                          className="shrink-0 cursor-pointer rounded px-1.5 py-0.5 text-xs bg-sol-blue/20 text-sol-blue hover:bg-sol-blue/30 disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue"
                        >
                          {t("module.managerButton")}
                        </button>
                      )}
                    </div>
                  </div>
                ) : (
                  <div
                    onClick={() => handleSelect(entry)}
                    className={`px-3 py-1 text-xs cursor-pointer flex items-center gap-2 ${
                      i === activeIndex ? "bg-sol-base02 text-sol-base1" : "text-sol-base0 hover:bg-sol-base02"
                    }`}
                  >
                    {renderCloseButton(entry)}
                    <span className="flex-1 min-w-0 truncate">{entry.label}</span>
                  </div>
                )}
              </Fragment>
            ))}
          </div>
        )}
        {searched && query && !loading && results.length === 0 && (
          <div className="px-3 py-3 text-xs text-sol-base01 italic">No files found</div>
        )}
      </div>
    </div>
  );
}
