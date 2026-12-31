import { Fragment, useState, useEffect, useRef } from "react";
import { runHostCommand } from "../host/commands";
import { useI18n } from "../i18n";
import {
  buildPaletteEntries,
  highlightSegments,
  splitFilePath,
  type PaletteEntry,
  type PaletteGroup,
  type PaletteModule,
  type PaletteTabMeta,
} from "../utils/paletteEntries";
import {
  fetchReferenceTypes,
  fetchTagVocabulary,
  hostReferenceTypeLabel,
  matchReferenceTypes,
  matchTagVocabulary,
  parseReferenceQuery,
  referenceTypeLabel,
  searchReferenceObjects,
  type ReferenceObjectItem,
  type ReferenceTypeInfo,
  type TagVocabularyItem,
} from "../utils/referenceSearch";
import { entryShortcutLabel, moduleChatShortcutLabel } from "../utils/platform";
import { roleLabel } from "./badges";
import { artifactIcon } from "./panelCatalog";
import type { RecentOpenedEntry } from "../utils/fileWorkspace";

interface FileSearchDialogProps {
  open: boolean;
  onClose: () => void;
  onSelectFile: (path: string) => void;
  onSelectReference?: (entityType: string, item: { id: string; title?: string }) => void;
  onSelectTag?: (tag: string) => void;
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

type PaletteRow =
  | { key: string; kind: "palette"; entry: PaletteEntry }
  | { key: string; kind: "tag"; tag: string }
  | { key: string; kind: "tag-chat"; tag: string }
  | { key: string; kind: "type"; info: ReferenceTypeInfo }
  | { key: string; kind: "object"; entityType: string; item: ReferenceObjectItem }
  | { key: string; kind: "note"; contentKey: string };

const FILE_ICON_PATH = "M6 4.5 2.5 8 6 11.5M10 4.5 13.5 8 10 11.5M9 2.5l-2 11";
const REFERENCE_ICON_PATH = "M8 2.5a5.5 5.5 0 1 0 0 11 5.5 5.5 0 0 0 0-11ZM8 5v3l2 1.5";

export default function FileSearchDialog({
  open,
  onClose,
  onSelectFile,
  onSelectReference,
  onSelectTag,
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
  const labelOf = (info: ReferenceTypeInfo) => referenceTypeLabel(info, t, language);
  const [query, setQuery] = useState("");
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [types, setTypes] = useState<ReferenceTypeInfo[]>([]);
  const [tagVocabulary, setTagVocabulary] = useState<TagVocabularyItem[]>([]);
  const [selectedType, setSelectedType] = useState<ReferenceTypeInfo | null>(null);
  const [objectItems, setObjectItems] = useState<ReferenceObjectItem[]>([]);
  const [noteKeys, setNoteKeys] = useState<string[]>([]);
  const [objectLoading, setObjectLoading] = useState(false);
  const [objectError, setObjectError] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const objectAbortRef = useRef<AbortController | null>(null);

  // Focus input when opened and reset query-level state.
  useEffect(() => {
    if (open) {
      setQuery("");
      setSelectedIndex(0);
      setSelectedType(null);
      setObjectItems([]);
      setNoteKeys([]);
      setObjectError(false);
      let cancelled = false;
      fetchReferenceTypes()
        .then((list) => { if (!cancelled) setTypes(list); })
        .catch(() => { if (!cancelled) setTypes([]); });
      fetchTagVocabulary()
        .then((list) => { if (!cancelled) setTagVocabulary(list); })
        .catch(() => { if (!cancelled) setTagVocabulary([]); });
      setTimeout(() => inputRef.current?.focus(), 0);
      return () => { cancelled = true; };
    }
    objectAbortRef.current?.abort();
    objectAbortRef.current = null;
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

  const tagModulePresent = modules.some((module) => module.slug === "tag");
  const rawTagMatches = !selectedType && query.trim() && tagModulePresent
    ? matchTagVocabulary(tagVocabulary, query)
    : [];
  const parsed = parseReferenceQuery(query, types, labelOf);
  // A 6-character chat id shorthand must not hide matching tag/chat rows:
  // when the full input still matches tags, stay in the ordinary query layer.
  const keepTagRows = parsed?.shorthand === "chat" && rawTagMatches.length > 0;
  const effectiveParsed = keepTagRows ? null : parsed;
  const parsedType = effectiveParsed
    ? types.find((info) => info.entity_type === effectiveParsed.entityType) ?? null
    : null;
  const activeType = parsedType ?? selectedType;
  const objectQuery = effectiveParsed ? effectiveParsed.query : query.trim();
  const exactChatId = activeType?.entity_type === "chat" && effectiveParsed?.shorthand === "chat";

  // Debounced single-type object search; the note type reads the note inventory.
  useEffect(() => {
    if (!open || !activeType) {
      objectAbortRef.current?.abort();
      objectAbortRef.current = null;
      setObjectItems([]);
      setNoteKeys([]);
      setObjectLoading(false);
      setObjectError(false);
      return;
    }
    const ac = new AbortController();
    objectAbortRef.current?.abort();
    objectAbortRef.current = ac;
    setObjectItems([]);
    setNoteKeys([]);
    setObjectLoading(true);
    setObjectError(false);
    const timer = window.setTimeout(() => {
      searchReferenceObjects(activeType.entity_type, objectQuery, 20, { signal: ac.signal, vmName, exactId: exactChatId })
        .then((result) => {
          if (ac.signal.aborted) return;
          if (result.kind === "note") {
            setNoteKeys(result.contentKeys);
            setObjectItems([]);
          } else {
            setObjectItems(result.items);
            setNoteKeys([]);
          }
          setSelectedIndex(0);
        })
        .catch(() => {
          if (ac.signal.aborted) return;
          setObjectItems([]);
          setNoteKeys([]);
          setObjectError(true);
        })
        .finally(() => {
          if (!ac.signal.aborted) setObjectLoading(false);
        });
    }, 150);
    return () => {
      window.clearTimeout(timer);
      ac.abort();
    };
  }, [open, activeType, objectQuery, vmName, exactChatId]);

  const moduleSlugOf = (entry: PaletteEntry): string | null => {
    if (entry.kind === "module") return entry.slug;
    return entry.kind === "tab" ? entry.moduleSlug ?? null : null;
  };

  const moduleIconOf = (slug: string, fallback: string | null = null) => {
    const icon = modules.find((module) => module.slug === slug)?.icon ?? fallback;
    return artifactIcon(icon, 14);
  };
  const tagModuleIcon = moduleIconOf("tag", "tag");
  const chatModuleIcon = moduleIconOf("chat", "message");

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

  const handleSelectRow = (row: PaletteRow) => {
    if (row.kind === "palette") {
      handleSelect(row.entry);
      return;
    }
    if (row.kind === "type") {
      setSelectedType(row.info);
      setQuery("");
      setSelectedIndex(0);
      setObjectItems([]);
      setNoteKeys([]);
      inputRef.current?.focus();
      return;
    }
    if (row.kind === "tag") {
      onSelectTag?.(row.tag);
      onClose();
      return;
    }
    if (row.kind === "tag-chat") {
      handleOpenModuleChat(row.tag);
      return;
    }
    if (row.kind === "note") {
      const base = workDir ? workDir.replace(/\/+$/, "") : "";
      onSelectFile(base ? `${base}/${row.contentKey}` : row.contentKey);
      onClose();
      return;
    }
    onSelectReference?.(row.entityType, { id: row.item.id, title: row.item.title });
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

  const handleOpenModuleTag = (slug: string) => {
    onSelectTag?.(slug);
    onClose();
  };

  const handleOpenModuleChat = (slug: string) => {
    onOpenModuleChat?.(slug);
    onClose();
  };

  const handleBackToTypes = () => {
    if (!activeType) return;
    setSelectedType(null);
    setQuery(labelOf(activeType));
    setSelectedIndex(0);
    inputRef.current?.focus();
  };

  const pinnedEntry = entryChatId && onSelectEntry
    ? { label: roleLabel("entry", language), keywords: ["主入口", "入口", "entry", "gateway"] }
    : null;
  const localEntries = activeType
    ? (query.trim() ? buildPaletteEntries(openFiles, modules, query, tabMeta, recentOpened, pinnedEntry) : [])
    : buildPaletteEntries(openFiles, modules, query, tabMeta, recentOpened, pinnedEntry);
  const typeMatches = !activeType && query.trim()
    ? matchReferenceTypes(types, query, labelOf)
    : [];
  const tagMatches = !activeType ? rawTagMatches : [];
  const localRows: PaletteRow[] = localEntries.map((entry) => ({
    key: `palette:${entry.kind}:${entry.kind === "tab" ? entry.path : entry.kind === "module" ? entry.slug : "entry"}`,
    kind: "palette",
    entry,
  }));
  const tagRows = tagMatches.flatMap((item): PaletteRow[] => [
    { key: `tag:${item.tag}`, kind: "tag", tag: item.tag },
    { key: `tag-chat:${item.tag}`, kind: "tag-chat", tag: item.tag },
  ]);
  const typeRows = typeMatches.map((info): PaletteRow => ({
    key: `type:${info.entity_type}`,
    kind: "type",
    info,
  }));
  const objectRows = activeType?.entity_type === "note"
    ? noteKeys.map((contentKey): PaletteRow => ({
        key: `note:${contentKey}`,
        kind: "note",
        contentKey,
      }))
    : objectItems.map((item): PaletteRow => ({
        key: `object:${activeType?.entity_type ?? ""}:${item.id}`,
        kind: "object",
        entityType: activeType?.entity_type ?? "",
        item,
      }));
  const isPinnedRow = (row: PaletteRow) =>
    row.kind === "palette" && row.entry.kind === "entry";
  const isModuleRow = (row: PaletteRow) =>
    row.kind === "palette" && row.entry.kind !== "entry" && moduleSlugOf(row.entry) !== null;
  // With a query, module/tag/chat/type rows come before the file list
  // (files, recent entries and open tabs), preserving relative order in each group.
  const displayList: PaletteRow[] = query.trim()
    ? [
        ...localRows.filter(isPinnedRow),
        ...localRows.filter(isModuleRow),
        ...tagRows,
        ...typeRows,
        ...localRows.filter((row) => !isPinnedRow(row) && !isModuleRow(row)),
        ...objectRows,
      ]
    : [...localRows, ...tagRows, ...typeRows, ...objectRows];
  const activeIndex = Math.min(selectedIndex, Math.max(0, displayList.length - 1));
  const chatShortcut = moduleChatShortcutLabel();
  const showGroups = !activeType && !query.trim();
  const showEmptyState = !objectLoading && displayList.length === 0
    && (Boolean(activeType) || Boolean(query.trim()));

  const renderHighlightedWith = (text: string, selected: boolean, needle: string) =>
    highlightSegments(text, needle).map((segment, index) => {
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

  const renderHighlighted = (text: string, selected: boolean) =>
    renderHighlightedWith(text, selected, query);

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
          <span className={`shrink-0 inline-flex items-center justify-center ${selected ? "text-sol-base1" : "text-sol-base01"}`}>
            {moduleIconOf(slug)}
          </span>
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
              title={t("module.moduleButtonShortcut")}
              aria-keyshortcuts="Enter"
              className="shrink-0 cursor-pointer rounded-[3px] border border-sol-base01/30 bg-sol-base02/45 px-1.5 py-0.5 text-[10px] leading-[1.4] whitespace-nowrap text-sol-base0 hover:text-sol-base1 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue"
            >
              {t("module.moduleButton")}
            </button>
            {onSelectTag && (
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); handleOpenModuleTag(slug); }}
                onFocus={() => setSelectedIndex(i)}
                title={t("module.tagButtonShortcut")}
                aria-keyshortcuts="Shift+Enter"
                className="shrink-0 cursor-pointer rounded-[3px] border border-sol-base01/30 bg-sol-base02/45 px-1.5 py-0.5 text-[10px] leading-[1.4] whitespace-nowrap text-sol-base0 hover:text-sol-base1 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue"
              >
                {t("module.tagButton")}
              </button>
            )}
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

  const renderReferenceRow = (row: PaletteRow, i: number) => {
    if (row.kind === "palette") return renderRow(row.entry, i);
    const selected = i === activeIndex;
    const rowClass = `relative flex items-center gap-[9px] h-[31px] px-3.5 text-[12.5px] leading-none cursor-pointer whitespace-nowrap group ${
      selected
        ? "bg-sol-base02 text-sol-base1 before:absolute before:left-0 before:top-[5px] before:bottom-[5px] before:w-[2px] before:rounded-r-[2px] before:bg-sol-cyan"
        : "text-sol-base0 hover:bg-sol-base02/60"
    }`;
    if (row.kind === "tag" || row.kind === "tag-chat") {
      const isChat = row.kind === "tag-chat";
      return (
        <div
          key={row.key}
          onClick={() => handleSelectRow(row)}
          onPointerEnter={isChat ? () => onPrefetchModuleChat?.(row.tag) : undefined}
          className={rowClass}
        >
          <span className={`shrink-0 inline-flex items-center justify-center ${selected ? "text-sol-base1" : "text-sol-base01"}`}>
            {isChat ? chatModuleIcon : tagModuleIcon}
          </span>
          <span className="flex-1 min-w-0 truncate font-semibold">
            {renderHighlighted(row.tag, selected)}
          </span>
          <span className="shrink-0 text-[10.5px] text-sol-base01 font-mono">
            {isChat ? "chat" : "tag"}
          </span>
        </div>
      );
    }
    if (row.kind === "type") {
      const label = labelOf(row.info);
      const fallbackDesc = row.info.source === "module"
        ? t("reference.type.moduleDesc", {}, "")
        : "";
      const desc = t(`reference.type.${row.info.entity_type}.desc`, {}, fallbackDesc);
      return (
        <div key={row.key} onClick={() => handleSelectRow(row)} className={rowClass}>
          <svg className="shrink-0 w-3.5 h-3.5 text-sol-blue opacity-85" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.3" aria-hidden="true">
            <path d={REFERENCE_ICON_PATH} strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span className="shrink-0 max-w-[45%] truncate font-semibold">
            {renderHighlighted(label, selected)}
          </span>
          <span className={`flex-1 min-w-0 truncate text-[11.5px] ${selected ? "text-sol-base0" : "text-sol-base01"}`}>
            {desc}
          </span>
        </div>
      );
    }
    if (row.kind === "note") {
      const label = row.contentKey.replace(/\.md$/i, "");
      return (
        <div key={row.key} onClick={() => handleSelectRow(row)} className={rowClass}>
          <svg className="shrink-0 w-3.5 h-3.5 text-sol-yellow opacity-90" viewBox="0 0 16 16" aria-hidden="true">
            <path d={FILE_ICON_PATH} fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span className="flex-1 min-w-0 truncate">
            {renderHighlightedWith(label, selected, objectQuery)}
          </span>
        </div>
      );
    }
    const rowInfo = types.find((info) => info.entity_type === row.entityType) ?? null;
    const typeLabel = rowInfo
      ? labelOf(rowInfo)
      : hostReferenceTypeLabel(row.entityType, t);
    return (
      <div key={row.key} onClick={() => handleSelectRow(row)} className={rowClass}>
        <span className="shrink-0 inline-flex items-center px-1.5 py-0.5 rounded border border-sol-blue/35 bg-sol-blue/10 text-sol-blue text-[9.5px] tracking-[0.02em] whitespace-nowrap">
          {typeLabel}
        </span>
        <span className="flex-1 min-w-0 truncate">
          {renderHighlightedWith(row.item.title, selected, objectQuery)}
        </span>
        <span className={`shrink-0 max-w-[38%] truncate text-[11.5px] font-mono ${selected ? "text-sol-base0" : "text-sol-base01"}`}>
          {renderHighlightedWith(row.item.id, selected, objectQuery)}
        </span>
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
      // Modified Enter shortcuts (Shift+Enter for tag, Cmd/Ctrl+Enter for chat)
      // are handled on the dialog so they work from any focus inside it.
      if (e.metaKey || e.ctrlKey || e.shiftKey) return;
      e.preventDefault();
      if (displayList.length > 0) {
        handleSelectRow(displayList[activeIndex]);
      }
    }
  };

  const handleDialogKeyDown = (e: React.KeyboardEvent) => {
    if (e.key !== "Enter" || e.altKey || e.repeat) return;
    const isChatShortcut = (e.metaKey || e.ctrlKey) && !e.shiftKey;
    const isTagShortcut = e.shiftKey && !e.metaKey && !e.ctrlKey;
    if (!isChatShortcut && !isTagShortcut) return;
    // Resolve the row that owns the keyboard focus (a row's action button) so
    // the shortcut always targets the row the user is focused on; fall back to
    // the selected row when focus is in the search input or dialog chrome.
    const focusedSlug = (e.target as Element | null)?.closest?.("[data-module-slug]")?.getAttribute("data-module-slug") ?? null;
    const row = displayList[activeIndex];
    const entry = row?.kind === "palette" ? row.entry : null;
    const slug = focusedSlug || (entry ? moduleSlugOf(entry) : null);
    if (!slug) return;
    if (isChatShortcut) {
      if (!onOpenModuleChat || openingModuleChat) return;
      e.preventDefault();
      handleOpenModuleChat(slug);
      return;
    }
    if (!onSelectTag) return;
    e.preventDefault();
    handleOpenModuleTag(slug);
  };

  if (!open) return null;

  const activeTypeLabel = activeType ? labelOf(activeType) : "";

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
              const next = e.target.value;
              setQuery(next);
              setSelectedIndex(0);
              if (selectedType && parseReferenceQuery(next, types, labelOf)) setSelectedType(null);
            }}
            onKeyDown={handleKeyDown}
            placeholder="Search tabs, modules, or files..."
            className="flex-1 min-w-0 bg-transparent text-[15px] text-sol-base1 outline-none placeholder:text-sol-base01 sm:text-[13px]"
          />
          {objectLoading && <span className="text-sol-base01 text-xs shrink-0">...</span>}
          <span className="shrink-0 text-[11px] text-sol-base01 whitespace-nowrap select-none max-[560px]:hidden">
            {t("palette.recentlyOpenedHint")}
          </span>
        </div>
        {activeType && (
          <div className="flex items-center gap-2 px-3.5 py-1.5 border-b border-sol-base01/25 text-[11px] text-sol-base01">
            <button
              type="button"
              onClick={handleBackToTypes}
              title={t("palette.backToTypes")}
              className="shrink-0 cursor-pointer rounded-[3px] border border-sol-base01/35 bg-sol-base02/45 px-1.5 py-0.5 text-[10px] leading-[1.4] text-sol-base0 hover:text-sol-base1 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue"
            >
              {t("palette.backToTypes")}
            </button>
            <span className="truncate text-sol-base0">{activeTypeLabel}</span>
          </div>
        )}
        {displayList.length > 0 && (
          <div className="max-h-[380px] overflow-y-auto py-[5px] [scrollbar-width:thin]">
            {displayList.map((row, i) => {
              const showLabel = showGroups && row.kind === "palette"
                && (i === 0 || displayList[i - 1].kind !== "palette" || (displayList[i - 1] as Extract<PaletteRow, { kind: "palette" }>).entry.group !== row.entry.group);
              return (
                <Fragment key={row.key}>
                  {showLabel && row.kind === "palette" && renderGroupLabel(row.entry.group, i === 0)}
                  {renderReferenceRow(row, i)}
                </Fragment>
              );
            })}
          </div>
        )}
        {showEmptyState && (
          <div className="px-3.5 py-3 text-xs text-sol-base01 italic">
            {objectError ? t("palette.searchFailed") : t("palette.noResults")}
          </div>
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
