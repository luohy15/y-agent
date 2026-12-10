import { useEffect, useState, useCallback } from "react";
import { API } from "../api";
import { useI18n } from "../i18n";
import type { TraceChatsResponse, TraceNote } from "./TraceView";
import type { ArtifactMode, ArtifactType } from "./ArtifactView";
import {
  LazyArtifactView as ArtifactView,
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
import { useTabRefreshChrome } from "./shell/useTabRefreshChrome";
import { fileDetailContext, type FocusRequest, type OrdinaryFileTab, type TabHistoryMap } from "../utils/fileWorkspace";
import { closeTabShortcutLabel, isApplePlatform } from "../utils/platform";
import FileTabStrip, { FileBreadcrumb } from "./shell/FileTabStrip";
import MarkdownPreview from "./shell/MarkdownPreview";
import { SharedItemPane } from "./SharedItemTabs";
import { parseSharedItemTab, sharedItemLabel } from "../utils/sharedItemTabs";
import { diffTabPath, isDiffTab, type DiffWorkDirs } from "../utils/diffTab";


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
  artifactTabs?: Record<string, { type: ArtifactType; spec: string }>;
  sharedItemTabs?: Record<string, { label: string; nonce: number }>;
  fileTabs?: Record<string, OrdinaryFileTab>;
  fileDirty?: Record<string, boolean>;
  fileFocus?: Record<string, FocusRequest>;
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

function inlineArtifactLabel(path: string, artifactTabs?: Record<string, { type: ArtifactType; spec: string }>): string {
  return artifactTabs?.[path]?.type ?? "artifact";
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
      {/* Content - render all open tabs, show/hide to preserve scroll */}
      <div className="flex-1 min-h-0 bg-sol-base03 relative">
        {openFiles.map((shareId) => {
          const isActive = shareId === activeFile;
          if (shareId === PUBLIC_TRACE_TAB) {
            // trace.md special-view: same todo detail + waterfall + related links/notes
            // as the authed app, rendered read-only from the injected payload.
            return (
              <div key={shareId} className={`absolute inset-0 overflow-hidden ${isActive ? "" : "hidden"}`}>
                <TraceView
                  isLoggedIn={false}
                  selectedTraceId={traceData?.todo?.todo_id || ""}
                  injectedData={traceData}
                  onSelectChat={onSelectChat}
                  onOpenNote={onOpenNote}
                />
              </div>
            );
          }
          const fileData = cache[shareId];
          return (
            <div key={shareId} className={`absolute inset-0 overflow-auto ${isActive ? "" : "hidden"}`}>
              {!fileData || fileData.loading ? (
                <p className="text-sol-base01 italic text-sm p-3">{t("list.loading")}</p>
              ) : fileData.error ? (
                <p className="text-sol-red text-sm p-3">{fileData.error}</p>
              ) : fileData.content !== undefined ? (
                <MarkdownPreview content={fileData.content} />
              ) : null}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export default function FileViewer({ openFiles, activeFile, onSelectFile, onCloseFile, onReorderFiles, vmName, workDir, defaultWorkDir, diffWorkDirs, onOpenDiffList, artifactTabs, sharedItemTabs = {}, fileTabs = {}, fileDirty = {}, fileFocus = {}, uiArtifacts = [], uiArtifactsLoaded = true, onUiArtifactRolledBack, onSelectChat, previewFile, onPinFile, fileHistory = {}, onFileBack, onFileForward, mode, noteMeta, traceData, shareId, sharePassword, onOpenNote }: FileViewerProps) {
  const { t, language } = useI18n();
  const [mdPreview, setMdPreview] = useState<Record<string, boolean>>({});
  // One refresh registry, remount nonce, and spin flag per open module tab
  // (todo 3674, contract v18; shared runner extracted for todo 3680). Keyed by
  // tab key, not slug: every open tab stays mounted while hidden, so a refresh
  // must reach exactly the active tab's subtree.
  const tabRefreshChrome = useTabRefreshChrome(openFiles);
  const isDiff = isDiffTab(activeFile);
  const isArtifact = !!activeFile?.startsWith("artifact:");
  const isUiArtifact = !!activeFile?.startsWith("ui:");
  const isSharedItem = !!(activeFile && parseSharedItemTab(activeFile));
  // C1: host FileViewer no longer fetches ordinary files; only special tabs remain.

  const hostRefreshable = !!activeFile && !isArtifact && !isUiArtifact && !isSharedItem && !fileTabs[activeFile];
  const showRefresh = tabRefreshVisible(hostRefreshable, isUiArtifact);
  const refreshing = !!activeFile && tabRefreshChrome.isRefreshing(activeFile);

  const onRefreshClick = useCallback(() => {
    if (!activeFile || tabRefreshChrome.isRefreshing(activeFile)) return;
    // Revalidate this tab's subscriptions and remount its content so plain
    // effect fetches, including diff tabs, also read fresh data.
    tabRefreshChrome.triggerScoped(activeFile);
  }, [activeFile, tabRefreshChrome]);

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
  const tabs = openFiles.map((filePath) => {
    const shared = sharedTabLabel(filePath);
    return {
      key: filePath,
      label: shared ?? (fileTabs[filePath]
        ? getFileName(fileTabs[filePath].path)
        : filePath.startsWith("artifact:")
        ? inlineArtifactLabel(filePath, artifactTabs)
        : filePath.startsWith("ui:")
        ? uiTabLabel(filePath)
        : isDiffTab(filePath)
        ? `${getFileName(diffTabPath(filePath))} (diff)`
        : getFileName(filePath)),
      title: shared ?? (filePath.startsWith("ui:") ? uiTabLabel(filePath) : (fileTabs[filePath]?.path ?? filePath)),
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

  const breadcrumbPath = activeFile
    ? isArtifact
      ? inlineArtifactLabel(activeFile, artifactTabs)
      : isUiArtifact
      ? uiTabLabel(activeFile)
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
        closeHint={closeTabShortcutLabel()}
        onDoubleClick={(filePath) => { if (filePath === previewFile && onPinFile) onPinFile(filePath); }}
        breadcrumb={activeFile && !fileTabs[activeFile] && !isSharedItem ? (
          <FileBreadcrumb
            path={breadcrumbPath}
            leading={isDiff ? <span className="text-sol-yellow font-semibold mr-1 shrink-0">DIFF</span> : undefined}
            trailing={
              <>
                {showRefresh && (
                  <TabRefreshButton
                    title={hostRefreshable ? t("tab.refreshFile") : t("tab.refresh")}
                    spinning={refreshing}
                    onClick={onRefreshClick}
                  />
                )}
                {!isArtifact && !isUiArtifact && !isSharedItem && <button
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
          const fileArtifact = filePath.startsWith("artifact:");
          const fileUiArtifactSlug = artifactSlugFromTab(filePath);
          const fileUiArtifact = fileUiArtifactSlug ? uiArtifacts.find((artifact) => artifact.slug === fileUiArtifactSlug) : undefined;
          const fileModule = ordinaryTab
            ? uiArtifacts.find((artifact) => artifact.slug === "file")
            : undefined;
          const fileName = diffTabPath(filePath);
          const sharedItem = parseSharedItemTab(filePath);
          const isActive = filePath === activeFile;
          return (
            <div
              key={filePath}
              className={`absolute inset-0 ${ordinaryTab || fileArtifact || fileUiArtifactSlug || fileDiff || sharedItem ? "overflow-hidden" : "overflow-auto"} ${isActive ? "" : "hidden"}`}
            >
              {ordinaryTab && fileModule ? (
                <div className="h-full overflow-hidden" data-ui-artifact-route="file" data-file-tab={ordinaryTab.id}>
                  <ArtifactMount
                    slug={fileModule.slug}
                    artifactId={fileModule.module_id}
                    version={fileModule.active_version}
                    label={uiArtifactLabel(fileModule)}
                    surface="detail"
                    detailContext={fileDetailContext(ordinaryTab, isActive, fileFocus[ordinaryTab.id])}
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
              ) : fileUiArtifact ? (
                <div className="h-full overflow-auto" data-ui-artifact-route={fileUiArtifact.slug}>
                  <ArtifactMount
                    slug={fileUiArtifact.slug}
                    artifactId={fileUiArtifact.module_id}
                    version={fileUiArtifact.active_version}
                    label={uiArtifactLabel(fileUiArtifact)}
                    surface="detail"
                    detailContext={{ active: isActive, vmName: vmName ?? null, workDir: workDir ?? null, defaultWorkDir: defaultWorkDir ?? null }}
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
              ) : fileArtifact && artifactTabs?.[filePath] ? (
                <ArtifactView
                  type={artifactTabs[filePath].type}
                  spec={artifactTabs[filePath].spec}
                  mode={(mdPreview[filePath] !== false ? "preview" : "raw") as ArtifactMode}
                  onModeChange={(mode) => setMdPreview((prev) => ({ ...prev, [filePath]: mode === "preview" }))}
                  variant="tab"
                />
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
            </div>
          );
        })}
      </div>
    </div>
  );
}
