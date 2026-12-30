import { Activity, useEffect, useState, useCallback, useMemo } from "react";
import { API } from "../api";
import { useI18n } from "../i18n";
import type { TraceChatsResponse, TraceNote } from "./TraceView";
import {
  LazyDiffViewer as DiffViewer,
  LazyTraceView as TraceView,
} from "./lazyHeavy";
import ArtifactMount from "../host/ArtifactMount";
import {
  artifactLabel as uiArtifactLabel,
  artifactSlugFromTab,
  readUiModuleLabelCache,
  resolveArtifactTabLabel,
  type MountableModule,
} from "../host/artifacts";
import TabRefreshButton from "./shell/TabRefreshButton";
import { tabRefreshVisible } from "./shell/tabRefreshState";
import { useTabRefreshChrome, useTabDirtySnapshot, type TabRefreshChrome } from "./shell/useTabRefreshChrome";
import { fileDetailContext, type FocusRequest, type OrdinaryFileTab, type TabHistoryMap } from "../utils/fileWorkspace";
import { closeTabShortcutLabel, isApplePlatform } from "../utils/platform";
import FileTabStrip, { FileBreadcrumb } from "./shell/FileTabStrip";
import MarkdownPreview from "./shell/MarkdownPreview";
import { SharedItemPane } from "./SharedItemTabs";
import { parseSharedItemTab, sharedItemLabel } from "../utils/sharedItemTabs";
import { diffTabPath, isDiffTab, type DiffWorkDirs } from "../utils/diffTab";
import { linkTabLabel, linkTabTitle, parseLinkTab, type LinkTabMeta, type LinkTabSibling } from "../utils/linkTab";
import { parseTodoTab, todoTabLabel, todoTabTitle } from "../utils/todoTab";
import { useOpenModuleManagerChat } from "../utils/moduleManager";


interface FileViewerProps {
  openFiles: string[];
  activeFile: string | null;
  onSelectFile: (path: string, line?: number) => void;
  onCloseFile: (path: string) => void;
  onReorderFiles: (files: string[]) => void;
  vmName?: string | null;
  workDir?: string;
  defaultWorkDir?: string;
  // Worktree recorded when each diff tab was opened (todo 4701); a tab keys
  // only its file path, so the worktree rides beside it and falls back to the
  // session's effective work dir.
  diffWorkDirs?: DiffWorkDirs;
  onOpenDiffList?: () => void;
  sharedItemTabs?: Record<string, { label: string; nonce: number }>;
  fileTabs?: Record<string, OrdinaryFileTab>;
  // Per-link record-tab metadata (title / url / ids), keyed `link:<id>`
  // (todo 4774).
  linkTabMeta?: Record<string, LinkTabMeta>;
  fileDirty?: Record<string, boolean>;
  fileFocus?: Record<string, FocusRequest>;
  // Per-tab manual refresh counters (todo 5158): Ctrl+R bumps the active tab's
  // counter and the detail context forwards it to the file/link module detail.
  detailRefreshNonces?: Record<string, number>;
  // Per-tab preview/edit toggle counters (todo 5219): the host shortcut bumps
  // the active ordinary file's counter and the detail context forwards it.
  detailPreviewToggleNonces?: Record<string, number>;
  uiArtifacts?: MountableModule[];
  uiArtifactsLoaded?: boolean;
  onUiArtifactRolledBack?: () => void;
  onSelectChat?: (chatId: string) => void;
  previewFile?: string | null;
  onPinFile?: (path: string) => void;
  // Per-tab back/forward navigation history (todo 3288). Shown only when the
  // active tab is an ordinary file tab.
  fileHistory?: TabHistoryMap;
  onFileBack?: () => void;
  onFileForward?: () => void;
  // Optional host-owned refresh/dirty chrome (todo 4816): App lifts one shared
  // instance so close/preview-replace can consult a tab's dirty registry.
  // Absent (public viewer) falls back to a viewer-local instance.
  tabRefreshChrome?: TabRefreshChrome;
  /** Mobile fullscreen hides the tab row while keeping breadcrumb/content. */
  hideTabStrip?: boolean;
  /** Whether the workspace surface is visible (files mode, no target gate).
   * Hidden tabs keep their state/DOM but pause effects (todo 5083). */
  visible?: boolean;
  // Public trace projection: render note tabs keyed by `share_id ?? note_id`, with content
  // fetched from the public `/api/trace/share/note` endpoint (same password gate as the
  // payload; legacy notes fall back to their note_share snapshot server-side).
  // Public mode only: the reserved `trace.md` tab renders <TraceView> in injected mode from `traceData`.
  // Authenticated `trace.md` is retired (todo 3179 H3); do not reintroduce it here.
  mode?: "public";
  noteMeta?: Record<string, { note_id?: string; content_key: string; front_matter?: Record<string, unknown> | null }>;
  traceData?: TraceChatsResponse | null;
  shareId?: string;
  sharePassword?: string;
  onOpenNote?: (note: TraceNote) => void;
}

// Reserved share-tab key for the trace.md special-view in the public FileViewer.
const PUBLIC_TRACE_TAB = "trace.md";

function getFileName(path: string): string {
  const slash = path.lastIndexOf("/");
  return slash >= 0 ? path.slice(slash + 1) : path;
}

interface PublicNoteCache {
  content?: string;
  loading: boolean;
  error?: string;
}

// Public note-tab viewer: tabs keyed by `share_id ?? note_id`, content from the
// no-JWT `/api/trace/share/note` endpoint (password-gated like the payload),
// rendered via MarkdownPreview. No edit/save/import, no binary/raw, no
// special-views, no /api/file/* fetches.
function PublicFileViewer({ openFiles, activeFile, onSelectFile, onCloseFile, onReorderFiles, noteMeta, traceData, shareId, sharePassword, onSelectChat, onOpenNote }: {
  openFiles: string[];
  activeFile: string | null;
  onSelectFile: (path: string) => void;
  onCloseFile: (path: string) => void;
  onReorderFiles: (files: string[]) => void;
  noteMeta: Record<string, { note_id?: string; content_key: string; front_matter?: Record<string, unknown> | null }>;
  traceData?: TraceChatsResponse | null;
  shareId?: string;
  sharePassword?: string;
  onSelectChat?: (chatId: string) => void;
  onOpenNote?: (note: TraceNote) => void;
}) {
  const { t } = useI18n();
  const [cache, setCache] = useState<Record<string, PublicNoteCache>>({});
  // Public tabs mount on first activation; afterwards they stay mounted inside
  // `<Activity>` hidden so state/DOM survive while effects pause (todo 5083).
  const [activatedTabs, setActivatedTabs] = useState<Set<string>>(
    () => new Set(activeFile ? [activeFile] : []),
  );
  useEffect(() => {
    if (!activeFile) return;
    setActivatedTabs((prev) => (prev.has(activeFile) ? prev : new Set(prev).add(activeFile)));
  }, [activeFile]);
  useEffect(() => {
    setActivatedTabs((prev) => {
      const next = new Set(Array.from(prev).filter((key) => openFiles.includes(key)));
      return next.size === prev.size ? prev : next;
    });
  }, [openFiles]);

  useEffect(() => {
    if (!activeFile || activeFile === PUBLIC_TRACE_TAB) return;
    // One fetch per tab: an error result must not re-trigger this effect (the
    // state update itself re-runs it), or a 403/404 loops forever.
    if (cache[activeFile]) return;
    setCache((prev) => ({ ...prev, [activeFile]: { loading: true } }));
    const params = new URLSearchParams({
      share_id: shareId ?? "",
      note_id: noteMeta[activeFile]?.note_id ?? activeFile,
    });
    if (sharePassword) params.set("password", sharePassword);
    fetch(`${API}/api/trace/share/note?${params.toString()}`)
      .then(async (res) => {
        if (!res.ok) throw new Error(res.status === 401 ? "This note is password-protected" : "Failed to load note");
        const data = await res.json();
        setCache((prev) => ({ ...prev, [activeFile]: { content: data.content ?? "", loading: false } }));
      })
      .catch((e) => setCache((prev) => ({ ...prev, [activeFile]: { loading: false, error: e.message } })));
  }, [activeFile, cache, noteMeta, shareId, sharePassword]);

  const labelFor = (shareId: string) => {
    if (shareId === PUBLIC_TRACE_TAB) return "chat";
    const ck = noteMeta[shareId]?.content_key || shareId;
    return ck.replace(/^.*\//, "").replace(/\.md$/, "");
  };

  if (openFiles.length === 0) {
    return <div className="h-full border-b border-sol-base02 bg-sol-base03" />;
  }

  const tabs = openFiles.map((shareId) => ({
    key: shareId,
    label: labelFor(shareId),
    title: noteMeta[shareId]?.content_key || shareId,
    closable: shareId !== PUBLIC_TRACE_TAB,
  }));

  return (
    <div className="flex flex-col h-full border-b border-sol-base02">
      <FileTabStrip
        tabs={tabs}
        activeKey={activeFile}
        onSelect={onSelectFile}
        onClose={onCloseFile}
        onReorder={onReorderFiles}
        breadcrumb={activeFile ? (
          <FileBreadcrumb path={noteMeta[activeFile]?.content_key || activeFile} />
        ) : undefined}
      />
      {/* Content - mount tabs on first activation, hide with Activity to pause effects */}
      <div className="flex-1 min-h-0 bg-sol-base03 relative">
        {openFiles.map((shareId) => {
          const isActive = shareId === activeFile;
          const isActivated = isActive || activatedTabs.has(shareId);
          const isTrace = shareId === PUBLIC_TRACE_TAB;
          const fileData = cache[shareId];
          return (
            <div key={shareId} className={`absolute inset-0 ${isTrace ? "overflow-hidden" : "overflow-auto"} ${isActive ? "" : "hidden"}`}>
              {isActivated ? (
                <Activity mode={isActive ? "visible" : "hidden"}>
                  {isTrace ? (
                    // trace.md special-view: same todo detail + waterfall + related links/notes
                    // as the authed app, rendered read-only from the injected payload.
                    <TraceView
                      isLoggedIn={false}
                      selectedTraceId={traceData?.todo?.todo_id || ""}
                      injectedData={traceData}
                      onSelectChat={onSelectChat}
                      onOpenNote={onOpenNote}
                    />
                  ) : !fileData || fileData.loading ? (
                    <p className="text-sol-base01 italic text-sm p-3">{t("list.loading")}</p>
                  ) : fileData.error ? (
                    <p className="text-sol-red text-sm p-3">{fileData.error}</p>
                  ) : fileData.content !== undefined ? (
                    <MarkdownPreview content={fileData.content} />
                  ) : null}
                </Activity>
              ) : null}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export default function FileViewer({ openFiles, activeFile, onSelectFile, onCloseFile, onReorderFiles, vmName, workDir, defaultWorkDir, diffWorkDirs, onOpenDiffList, sharedItemTabs = {}, fileTabs = {}, linkTabMeta = {}, fileDirty = {}, fileFocus = {}, detailRefreshNonces = {}, detailPreviewToggleNonces = {}, uiArtifacts = [], uiArtifactsLoaded = true, onUiArtifactRolledBack, onSelectChat, previewFile, onPinFile, fileHistory = {}, onFileBack, onFileForward, tabRefreshChrome: tabRefreshChromeProp, hideTabStrip = false, visible = true, mode, noteMeta, traceData, shareId, sharePassword, onOpenNote }: FileViewerProps) {
  const { t, language } = useI18n();
  const { opening: ensuringManager, open: openManagerChat, prefetch: prefetchManagerChat } = useOpenModuleManagerChat();
  // One refresh registry, remount nonce, and spin flag per open module tab
  // (todo 3674, contract v18; shared runner extracted for todo 3680). Keyed by
  // tab key, not slug: every open tab stays mounted while hidden, so a refresh
  // must reach exactly the active tab's subtree. App lifts this instance so
  // close/preview-replace can also read a tab's dirty state (todo 4816).
  const fallbackTabRefreshChrome = useTabRefreshChrome(openFiles);
  const tabRefreshChrome = tabRefreshChromeProp ?? fallbackTabRefreshChrome;
  // Tabs mount on first activation; afterwards they stay mounted inside
  // `<Activity>` hidden so state/DOM survive while effects pause (todo 5083).
  const [activatedTabs, setActivatedTabs] = useState<Set<string>>(
    () => new Set(visible && activeFile ? [activeFile] : []),
  );
  useEffect(() => {
    if (!activeFile || !visible) return;
    setActivatedTabs((prev) => (prev.has(activeFile) ? prev : new Set(prev).add(activeFile)));
  }, [activeFile, visible]);
  useEffect(() => {
    setActivatedTabs((prev) => {
      const next = new Set(Array.from(prev).filter((key) => openFiles.includes(key)));
      return next.size === prev.size ? prev : next;
    });
  }, [openFiles]);
  // Snapshot the active tab's draft readers before hiding it; Activity drops
  // hidden effect registrations but the draft state remains (todo 5083).
  useTabDirtySnapshot(tabRefreshChrome, activeFile, visible);
  const isDiff = isDiffTab(activeFile);
  const isUiArtifact = !!activeFile?.startsWith("ui:");
  const isSharedItem = !!(activeFile && parseSharedItemTab(activeFile));
  const activeLinkId = activeFile ? parseLinkTab(activeFile) : null;
  const isLinkTab = activeLinkId != null;
  const activeTodoId = activeFile ? parseTodoTab(activeFile) : null;
  const isTodoTab = activeTodoId != null;
  // C1: host FileViewer no longer fetches ordinary files; only special tabs remain.

  const hostRefreshable = !!activeFile && !isUiArtifact && !isSharedItem && !isLinkTab && !isTodoTab && !fileTabs[activeFile];
  const showRefresh = tabRefreshVisible(hostRefreshable, isUiArtifact || isTodoTab);
  const refreshing = !!activeFile && tabRefreshChrome.isRefreshing(activeFile);

  const onRefreshClick = useCallback(() => {
    if (!activeFile || tabRefreshChrome.isRefreshing(activeFile)) return;
    // Revalidate this tab's subscriptions and remount its content so plain
    // effect fetches, including diff tabs, also read fresh data.
    tabRefreshChrome.triggerScoped(activeFile);
  }, [activeFile, tabRefreshChrome]);

  // Per-tab detail contexts stay referentially stable across host re-renders
  // so hidden ArtifactMount tabs can skip rendering (todo 4981).
  const detailContexts = useMemo(() => {
    const contexts: Record<string, unknown> = {};
    for (const filePath of openFiles) {
      const ordinaryTab = fileTabs[filePath];
      const fileUiArtifactSlug = artifactSlugFromTab(filePath);
      const sharedItem = parseSharedItemTab(filePath);
      const linkId = parseLinkTab(filePath);
      const linkMeta = linkId ? linkTabMeta[filePath] : undefined;
      const todoId = parseTodoTab(filePath);
      const isActive = visible && filePath === activeFile;
      if (ordinaryTab) {
        const tabHistory = fileHistory[filePath];
        contexts[filePath] = fileDetailContext(
          ordinaryTab,
          isActive,
          fileFocus[ordinaryTab.id],
          { nonce: detailRefreshNonces[filePath] ?? 0 },
          { back: !!tabHistory && tabHistory.back.length > 0, forward: !!tabHistory && tabHistory.forward.length > 0 },
          { nonce: detailPreviewToggleNonces[filePath] ?? 0 },
        );
      } else if (!isDiffTab(filePath) && !sharedItem && !fileUiArtifactSlug && linkId) {
        contexts[filePath] = {
          active: isActive,
          linkId,
          activityId: linkMeta?.activityId ?? null,
          contentKey: linkMeta?.contentKey ?? null,
          title: linkMeta?.title ?? null,
          url: linkMeta?.url ?? null,
          refreshNonce: detailRefreshNonces[filePath] ?? 0,
        };
      } else if (!isDiffTab(filePath) && !sharedItem && !fileUiArtifactSlug && todoId) {
        contexts[filePath] = { todoId, active: isActive };
      } else if (fileUiArtifactSlug) {
        contexts[filePath] = {
          active: isActive,
          vmName: vmName ?? null,
          workDir: workDir ?? null,
          defaultWorkDir: defaultWorkDir ?? null,
        };
      }
    }
    return contexts;
  }, [openFiles, fileTabs, activeFile, visible, fileFocus, fileHistory, linkTabMeta, detailRefreshNonces, detailPreviewToggleNonces, vmName, workDir, defaultWorkDir]);

  if (mode === "public") {
    return (
      <PublicFileViewer
        openFiles={openFiles}
        activeFile={activeFile}
        onSelectFile={onSelectFile}
        onCloseFile={onCloseFile}
        onReorderFiles={onReorderFiles}
        noteMeta={noteMeta || {}}
        traceData={traceData}
        shareId={shareId}
        sharePassword={sharePassword}
        onSelectChat={onSelectChat}
        onOpenNote={onOpenNote}
      />
    );
  }

  if (openFiles.length === 0) {
    return <div className="h-full border-b border-sol-base02 bg-sol-base03" />;
  }

  const moduleLabelCache = readUiModuleLabelCache();
  const uiTabLabel = (filePath: string) =>
    resolveArtifactTabLabel(filePath, uiArtifacts ?? [], moduleLabelCache, language, t);
  const sharedTabLabel = (filePath: string) => {
    const parsed = parseSharedItemTab(filePath);
    if (!parsed) return null;
    return sharedItemTabs[filePath]?.label || sharedItemLabel("", parsed.kind);
  };
  const linkTabSiblings: LinkTabSibling[] = openFiles.flatMap((key) => {
    const id = parseLinkTab(key);
    return id ? [{ id, title: linkTabMeta[key]?.title ?? null }] : [];
  });
  const tabs = openFiles.map((filePath) => {
    const shared = sharedTabLabel(filePath);
    const linkId = parseLinkTab(filePath);
    const linkMeta = linkId ? linkTabMeta[filePath] : undefined;
    const todoId = parseTodoTab(filePath);
    return {
      key: filePath,
      label: shared ?? (fileTabs[filePath]
        ? getFileName(fileTabs[filePath].path)
        : filePath.startsWith("ui:")
        ? uiTabLabel(filePath)
        : isDiffTab(filePath)
        ? `${getFileName(diffTabPath(filePath))} (diff)`
        : linkId
        ? linkTabLabel(linkId, linkMeta?.title, linkTabSiblings)
        : todoId
        ? todoTabLabel(todoId)
        : getFileName(filePath)),
      title: shared ?? (filePath.startsWith("ui:")
        ? uiTabLabel(filePath)
        : linkId
        ? linkTabTitle(linkId, linkMeta?.title)
        : todoId
        ? todoTabTitle(todoId)
        : (fileTabs[filePath]?.path ?? filePath)),
      dirty: !!fileDirty[filePath],
      italic: filePath === previewFile,
    };
  });

  const activeOrdinaryTab = activeFile ? fileTabs[activeFile] : undefined;
  const activeTabHistory = activeFile ? fileHistory[activeFile] : undefined;
  const canFileBack = !!activeTabHistory && activeTabHistory.back.length > 0;
  const canFileForward = !!activeTabHistory && activeTabHistory.forward.length > 0;
  const tabHistoryNav = activeOrdinaryTab ? (
    <div className="flex items-center gap-0.5 pl-2 pr-1 shrink-0">
      <button
        type="button"
        onClick={onFileBack}
        disabled={!canFileBack}
        aria-label="Back"
        title={isApplePlatform() ? "Back (⌘[)" : "Back (Alt+←)"}
        className="text-sol-base01 hover:text-sol-base1 disabled:opacity-30 disabled:cursor-default disabled:hover:text-sol-base01 cursor-pointer p-0.5"
      >
        <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <polyline points="15 18 9 12 15 6" />
        </svg>
      </button>
      <button
        type="button"
        onClick={onFileForward}
        disabled={!canFileForward}
        aria-label="Forward"
        title={isApplePlatform() ? "Forward (⌘])" : "Forward (Alt+→)"}
        className="text-sol-base01 hover:text-sol-base1 disabled:opacity-30 disabled:cursor-default disabled:hover:text-sol-base01 cursor-pointer p-0.5"
      >
        <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <polyline points="9 18 15 12 9 6" />
        </svg>
      </button>
    </div>
  ) : undefined;

  const activeModuleSlug = activeFile ? artifactSlugFromTab(activeFile) : null;
  const activeModuleLabel = activeModuleSlug && activeFile ? uiTabLabel(activeFile) : "";
  const moduleManagerButton = activeModuleSlug ? (
    <button
      type="button"
      onClick={() => void openManagerChat(activeModuleSlug)}
      onPointerEnter={() => prefetchManagerChat(activeModuleSlug)}
      onFocus={() => prefetchManagerChat(activeModuleSlug)}
      disabled={ensuringManager}
      title={t("module.managerButton", { label: activeModuleLabel })}
      className="ml-2 shrink-0 cursor-pointer rounded px-1.5 py-0.5 text-[0.7rem] bg-sol-blue/20 text-sol-blue hover:bg-sol-blue/30 disabled:opacity-50"
    >
      {t("module.managerButton", { label: activeModuleLabel })}
    </button>
  ) : null;

  const breadcrumbPath = activeFile
    ? isUiArtifact
      ? uiTabLabel(activeFile)
      : isTodoTab && activeTodoId
      ? todoTabLabel(activeTodoId)
      : isDiff
      ? diffTabPath(activeFile)
      : activeFile
    : "";

  return (
    <div className="flex flex-col h-full border-b border-sol-base02">
      <FileTabStrip
        tabs={tabs}
        activeKey={activeFile}
        onSelect={onSelectFile}
        onClose={onCloseFile}
        onReorder={onReorderFiles}
        leading={tabHistoryNav}
        hideTabs={hideTabStrip}
        closeHint={closeTabShortcutLabel()}
        onDoubleClick={(filePath) => { if (filePath === previewFile && onPinFile) onPinFile(filePath); }}
        breadcrumb={activeFile && !fileTabs[activeFile] && !isSharedItem && !isLinkTab ? (
          <FileBreadcrumb
            path={breadcrumbPath}
            leading={isDiff ? <span className="text-sol-yellow font-semibold mr-1 shrink-0">DIFF</span> : undefined}
            trailing={
              <>
                {moduleManagerButton}
                {showRefresh && (
                  <TabRefreshButton
                    title={hostRefreshable ? t("tab.refreshFile") : t("tab.refresh")}
                    spinning={refreshing}
                    onClick={onRefreshClick}
                  />
                )}
                {!isUiArtifact && !isSharedItem && !isTodoTab && <button
                  onClick={() => navigator.clipboard.writeText(activeFile.replace(/^\.\//, ""))}
                  className="text-sol-base01 hover:text-sol-base1 cursor-pointer p-0.5 ml-1 shrink-0"
                  title={t("file.copyPath")}
                >
                  <svg className="w-3.5 h-3.5" viewBox="0 0 16 16" fill="currentColor">
                    <path d="M4 2a2 2 0 0 1 2-2h6a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V2zm2-1a1 1 0 0 0-1 1v8a1 1 0 0 0 1 1h6a1 1 0 0 0 1-1V2a1 1 0 0 0-1-1H6z" />
                    <path d="M2 4a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h6a1 1 0 0 0 1-1v-1h1v1a2 2 0 0 1-2 2H2a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h1v1H2z" />
                  </svg>
                </button>}
              </>
            }
          />
        ) : undefined}
      />
      {/* Content - render all open files, show/hide to preserve scroll */}
      <div className="flex-1 min-h-0 bg-sol-base03 relative">
        {openFiles.map((filePath) => {
          const ordinaryTab = fileTabs[filePath];
          const fileDiff = isDiffTab(filePath);
          const fileUiArtifactSlug = artifactSlugFromTab(filePath);
          const fileUiArtifact = fileUiArtifactSlug ? uiArtifacts.find((artifact) => artifact.slug === fileUiArtifactSlug) : undefined;
          const fileModule = ordinaryTab
            ? uiArtifacts.find((artifact) => artifact.slug === "file")
            : undefined;
          const fileName = diffTabPath(filePath);
          const sharedItem = parseSharedItemTab(filePath);
          const linkId = parseLinkTab(filePath);
          const linkMeta = linkId ? linkTabMeta[filePath] : undefined;
          const linkModule = linkId ? uiArtifacts.find((artifact) => artifact.slug === "link") : undefined;
          const todoId = parseTodoTab(filePath);
          const todoModule = todoId ? uiArtifacts.find((artifact) => artifact.slug === "todo") : undefined;
          const isActive = visible && filePath === activeFile;
          const isActivated = isActive || activatedTabs.has(filePath);
          return (
            <div
              key={filePath}
              className={`absolute inset-0 ${ordinaryTab || fileUiArtifactSlug || fileDiff || sharedItem || linkId || todoId ? "overflow-hidden" : "overflow-auto"} ${isActive ? "" : "hidden"}`}
            >
              {isActivated ? (
                <Activity mode={isActive ? "visible" : "hidden"}>
                  {ordinaryTab && fileModule ? (
                <div className="h-full overflow-hidden" data-ui-artifact-route="file" data-file-tab={ordinaryTab.id}>
                  <ArtifactMount
                    slug={fileModule.slug}
                    artifactId={fileModule.module_id}
                    version={fileModule.active_version}
                    label={uiArtifactLabel(fileModule)}
                    surface="detail"
                    detailContext={detailContexts[filePath]}
                    onRolledBack={onUiArtifactRolledBack}
                  />
                </div>
              ) : ordinaryTab ? (
                uiArtifactsLoaded ? (
                  <div className="flex h-full items-center justify-center p-4 text-sm text-sol-base01">
                    Files module is unavailable.
                  </div>
                ) : null
              ) : fileDiff ? (
                <DiffViewer key={tabRefreshChrome.nonceFor(filePath)} filePath={fileName} vmName={vmName} workDir={diffWorkDirs?.[filePath] ?? workDir} onOpenDiffList={onOpenDiffList} />
              ) : linkId ? (
                linkModule ? (
                  <div className="h-full overflow-hidden" data-ui-artifact-route="link" data-link-tab={linkId}>
                    <ArtifactMount
                      slug={linkModule.slug}
                      artifactId={linkModule.module_id}
                      version={linkModule.active_version}
                      label={uiArtifactLabel(linkModule)}
                      surface="detail"
                      detailContext={detailContexts[filePath]}
                      onRolledBack={onUiArtifactRolledBack}
                    />
                  </div>
                ) : uiArtifactsLoaded ? (
                  <div className="flex h-full items-center justify-center p-4 text-sm text-sol-base01">
                    Link module is unavailable.
                  </div>
                ) : null
              ) : todoId ? (
                todoModule ? (
                  <div className="h-full overflow-hidden" data-ui-artifact-route="todo" data-todo-tab={todoId}>
                    <ArtifactMount
                      slug={todoModule.slug}
                      artifactId={todoModule.module_id}
                      version={todoModule.active_version}
                      label={uiArtifactLabel(todoModule)}
                      surface="detail"
                      detailContext={detailContexts[filePath]}
                      onRolledBack={onUiArtifactRolledBack}
                      refreshRegistry={tabRefreshChrome.registryFor(filePath)}
                      refreshNonce={tabRefreshChrome.nonceFor(filePath)}
                    />
                  </div>
                ) : uiArtifactsLoaded ? (
                  <div className="flex h-full items-center justify-center p-4 text-sm text-sol-base01">
                    Todo module is unavailable.
                  </div>
                ) : null
              ) : fileUiArtifact ? (
                <div className="h-full overflow-auto" data-ui-artifact-route={fileUiArtifact.slug}>
                  <ArtifactMount
                    slug={fileUiArtifact.slug}
                    artifactId={fileUiArtifact.module_id}
                    version={fileUiArtifact.active_version}
                    label={uiArtifactLabel(fileUiArtifact)}
                    surface="detail"
                    detailContext={detailContexts[filePath]}
                    onRolledBack={onUiArtifactRolledBack}
                    refreshRegistry={tabRefreshChrome.registryFor(filePath)}
                    refreshNonce={tabRefreshChrome.nonceFor(filePath)}
                  />
                </div>
              ) : fileUiArtifactSlug ? (
                uiArtifactsLoaded ? (
                  <div className="flex h-full items-center justify-center p-4 text-sm text-sol-base01">
                    UI artifact &quot;{fileUiArtifactSlug}&quot; is unavailable.
                  </div>
                ) : null
              ) : sharedItem ? (
                <SharedItemPane
                  kind={sharedItem.kind}
                  shareId={sharedItem.shareId}
                  refId={sharedItem.refId}
                  title={sharedItemTabs[filePath]?.label || sharedItemLabel("", sharedItem.kind)}
                  nonce={sharedItemTabs[filePath]?.nonce ?? 0}
                />
              ) : (
                <p className="text-sol-base01 italic text-sm p-3">{t("file.unknownTab")}</p>
              )}
                </Activity>
              ) : null}
            </div>
          );
        })}
      </div>
    </div>
  );
}
