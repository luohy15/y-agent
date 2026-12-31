import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { flushSync } from "react-dom";
import { useParams } from "react-router";
import useSWR, { useSWRConfig } from "swr";
import { useAuth } from "./hooks/useAuth";
import { useUserPreference } from "./hooks/useUserPreference";
import { API, jsonFetcher } from "./api";
import ChatFallbackView from "./components/ChatFallbackView";
import GoogleSignInButton from "./components/GoogleSignInButton";
import FileViewer from "./components/FileViewer";
import ActivityBar, { BUILT_IN_PANEL_ITEMS, migrateActivityPanelKey, type SidebarPanel } from "./components/ActivityBar";
import RightActivityBar from "./components/RightActivityBar";
import { buildChatPanelItem, buildFilePanelItem, buildLinkPanelItem, buildNotePanelItem, panelItemLabel, resolveRightPanel, restoreRightPanel, type PanelItem } from "./components/panelCatalog";
import DesktopHeaderBar from "./components/shell/DesktopHeaderBar";
import CentreModeTabs from "./components/shell/CentreModeTabs";
import { useTabRefreshChrome, useTabDirtySnapshot } from "./components/shell/useTabRefreshChrome";
import { tabRefreshVisible } from "./components/shell/tabRefreshState";
import { LazyActivity } from "./components/shell/LazyActivity";
import SidebarModuleHeader from "./components/SidebarModuleHeader";
import CommandPalette, { CommandAction } from "./components/CommandPalette";
import TerminalView from "./components/TerminalView";
import { openCalendarFocusDate } from "./utils/calendarNavigate";
import { handleEntityOpen, openEntity } from "./utils/entityNavigate";
import { defaultLinkListIntent, handleLinkOpen, handleLinkOpenList, linkListIntentFrom, type LinkListIntent, type LinkTabTarget } from "./utils/linkNavigate";
import { cancelOpenTodo, navigateTag, type TagResultItem } from "./utils/tagNavigate";
import { useOpenModuleManagerChat } from "./utils/moduleManager";
import {
  capLinkTabMeta,
  linkTabKey,
  linkTabLabel,
  linkTabMetaFromPayload,
  linkTabMetaFromTarget,
  parseLinkTab,
  readStoredLinkTabMeta,
  serializeLinkTabMeta,
  writeStoredLinkTabMeta,
  type LinkTabMeta,
} from "./utils/linkTab";
import { parseTodoTab, todoTabLabel } from "./utils/todoTab";
import type { PaletteTabMeta } from "./utils/paletteEntries";
import { runModuleOpenRecord, type ModuleCatalogRow } from "./utils/moduleOpenRecord";
import {
  applyTodoDeepLink,
  applyTodoHeaderChip,
  registerTodoDetailEntryPoints,
} from "./utils/todoDetailEntryPoints";
import {
  chatClearReasonFromPayload,
  chatIdFromPayload,
  EMPTY_CHAT_NAV,
  openChat,
  setChatTraceFilter,
  traceIdFromPayload,
  usePublishSelectedChatIntent,
  type ChatNavState,
  type ChatTarget,
} from "./utils/chatHost";
import {
  chatHistoryAvailability,
  EMPTY_CHAT_HISTORY,
  recordChatStep,
  replaceChatEntry,
  stepChatHistory,
  type ChatHistory,
} from "./utils/chatNavHistory";
import {
  fileOpenPayload,
  fileRevealPayload,
  fileSearchPayload,
  isHostWorkspaceTab,
  isOrdinaryFilePath,
  publishFileRefresh,
  publishFileReveal,
  usePublishFileContext,
} from "./utils/fileHost";
import {
  adaptRightRevealPath,
  buildAssetsListUrl,
  isPathUnderRoot,
  buildTodoWorktreesUrl,
  pickActiveWorktree,
  pickTodoAssetsDir,
  resolveTodoRightRoots,
} from "./utils/todoRightContext";
import { isSharedItemTabKey, parseOpenSharedItem, parseSharedItemTab } from "./utils/sharedItemTabs";
import {
  diffTabKey,
  isDiffTab,
  readDiffWorkDirs,
  writeDiffWorkDirs,
  type DiffWorkDirs,
} from "./utils/diffTab";
import {
  closeWorkspaceTabKey,
  dropTabHistory,
  fileDirtyPayload,
  fileRemapPayload,
  fileRemovePayload,
  FILE_AGGREGATE_TAB,
  fileWorkspaceActive,
  makeFileTab,
  openOrdinaryWorkspaceTabWithHistory,
  persistHostWorkspace,
  readHostWorkspaceOwner,
  readStoredDescriptors,
  readStoredRecentOpened,
  recentOpenedFromPayload,
  reconcileFileWorkspace,
  recordRecentOpened,
  remapRecentFiles,
  remapTabHistory,
  removeRecentFiles,
  serializeFileWorkspace,
  remapOrdinaryTabs,
  removeOrdinaryTabs,
  restoreHostWorkspace,
  stepTabHistory,
  tabHasUnsavedChanges,
  writeHostWorkspaceOwner,
  writeStoredRecentOpened,
  type FocusRequest,
  type OrdinaryFileTab,
  type RecentOpenedEntry,
  type TabHistoryMap,
} from "./utils/fileWorkspace";
import { fileTabWorkDir } from "./utils/localFileLinks";
import {
  DEFAULT_VIEW_SELECTION,
  parseViewSelection,
  readLegacyViewSelection,
  readViewSelectionCache,
  removeLegacyViewSelectionKeys,
  sameViewSelection,
  VIEW_SELECTION_KEY,
  writeLegacyViewSelection,
  writeViewSelectionCache,
  type ViewSelectionValue,
} from "./utils/viewSelection";
import { clearUserViewCaches } from "./utils/userViewCache";
import { closeTabShortcutLabel, isApplePlatform } from "./utils/platform";
import { isHtmlPreviewFindShortcut, openActiveHtmlPreviewFind } from "./utils/htmlPreviewFindTargets";
import { isFilePreviewToggleShortcut, isFilePreviewToggleablePath, setPreviewShortcutState } from "./utils/previewShortcutPolicy";
import FileSearchDialog from "./components/FileSearchDialog";
import { publishNoteIntent, todoIdFromPayload, usePublishNoteIntent } from "./utils/noteHost";
import GitPanel from "./components/GitPanel";
import ErrorBoundary from "./components/ErrorBoundary";
import { useI18n } from "./i18n";
import ArtifactMount from "./host/ArtifactMount";
import { EntryChatIdContext } from "./host/entryChat";
import { loadArtifact } from "./host/loader";
import { installHostRegistry } from "./host/registry";
import {
  artifactSlugFromPanel,
  artifactSlugFromTab,
  artifactTabKey,
  isDetailOnlyArtifact,
  isPersistableTab,
  moduleLabel as resolveModuleLabel,
  modulesFromPayload,
  mountableUiArtifacts,
  rememberUiModuleLabels,
  resolveShellSlot,
  shellClaimant,
  type Module,
} from "./host/artifacts";
import { migrateFoodTabs } from "./host/moduleSlugMigration";
import { registerHostCommand, runHostCommand } from "./host/commands";
import { getArtifactIntent, registerArtifactDetailOpener, setArtifactIntent } from "./host/intents";
import { ReaderLayoutProvider } from "./host/readerLayout";
import { publishActivityBarVisibility, registerActivityBarVisibilityCommands } from "./host/activityBarVisibilityBridge";
import { useActivityBarVisibility } from "./hooks/useActivityBarVisibility";
import { deriveHiddenSlugs } from "./utils/activityBarVisibility";
import { applyHostWorkspaceOpen, applyModuleOpenView, mergeModuleOpenViewIntent, resolveModuleOpenView } from "./utils/moduleOpenView";
import { CONTENT_DRAWER_BODY_CLASS, LeftContentDrawer, mobileContentSurface, RightContentDrawer, useContentDrawerLifecycle, useViewportWidth } from "./components/shell/mobileDrawers";
import RefreshRegionSelection from "./components/shell/RefreshRegionSelection";
import { initialRefreshRegionState, isRefreshFocusNavigationKey, isRefreshRegion, reduceRefreshRegion, type RefreshRegion, type RefreshRegionEvent } from "./utils/refreshRegionTracker";
import { desktopRightBlocked, reconcileMobileSurfaces, rightPanelSurfaces, surfaceActionForHostNavigation, type MobileSurfaceAction, type MobileSurfaces } from "./components/shell/mobileSurface";
import { startPanelResize } from "./components/shell/panelResize";

if (!globalThis.__Y_HOST__) {
  installHostRegistry();
}

function catalogFromModules(modules: readonly Module[]): ModuleCatalogRow[] {
  return modules.map((module) => {
    const types = module.active_version?.tag_carriers;
    const sha = module.active_version?.ui_sha256;
    const surfaces = module.active_version?.ui_surfaces ?? "";
    return {
      slug: module.slug,
      enabled: module.enabled === true,
      hasDetail: typeof sha === "string" && sha.length > 0 && surfaces.split(",").includes("detail"),
      carriers: Array.isArray(types) ? types.filter((type): type is string => typeof type === "string") : [],
    };
  });
}

function refreshRegionFromTarget(target: EventTarget | null): RefreshRegion | null {
  if (!(target instanceof Element)) return null;
  const region = target.closest<HTMLElement>("[data-refresh-region]")?.dataset.refreshRegion;
  return isRefreshRegion(region) ? region : null;
}

// Sidebar selection outline (todo 5158) marks a sidebar only when its blank or
// non-interactive area is pressed/focused. Clicking an item that opens a todo,
// chat, note, or other record, or any control, is navigation, not selection.
const REFRESH_SELECTION_INTERACTIVE_SELECTOR = [
  "button",
  "a",
  "input",
  "select",
  "textarea",
  "summary",
  "label",
  "[role='button']",
  "[role='link']",
  "[role='tab']",
  "[role='menuitem']",
  "[role='option']",
  "[contenteditable='true']",
  "[data-record-row]",
].join(", ");

function refreshSelectionFromTarget(target: EventTarget | null, region: RefreshRegion | null): RefreshRegion | null {
  if (region !== "left-sidebar" && region !== "right-sidebar") return null;
  if (!(target instanceof Element)) return null;
  if (target.closest("[data-refresh-selection-exclude]")) return null;
  if (target.closest(REFRESH_SELECTION_INTERACTIVE_SELECTOR)) return null;
  return region;
}

interface RefreshRegionAvailability {
  mobile: boolean;
  sidebarOpen: boolean;
  desktopSidebarOpen: boolean;
  chatListOpen: boolean;
  rightPanelCollapsed: boolean;
  chatHide: boolean;
  chatNavGateActive: boolean;
  workspaceActive: boolean;
}

function refreshRegionAvailable(region: RefreshRegion, state: RefreshRegionAvailability): boolean {
  switch (region) {
    case "left-sidebar":
      return state.mobile ? state.sidebarOpen : state.desktopSidebarOpen;
    case "right-sidebar":
      return state.mobile ? state.chatListOpen : !state.rightPanelCollapsed;
    case "chat":
      return !state.chatHide && !state.chatNavGateActive;
    case "center-tab":
      return state.workspaceActive;
  }
}

interface VmConfigItem {
  name: string;
  vm_name: string;
  work_dir: string;
  platform?: string | null;
  // Retired legacy display label (todo 4836); no publishing effect.
  namespace?: string | null;
  enabled?: boolean;
  is_default?: boolean;
  // Non-default vm_config rows are chat-only in v1; file/git/terminal stay on
  // the default node and must not offer them as targets.
  chat_only?: boolean;
}

// Tabs for panels that migrated to a dynamic-load UI artifact and no longer
// exist as a host file path. A browser holding one of these in its restored
// tab state would otherwise fetch a nonexistent file.
// `trace.md` is the authenticated host special retired by todo 3179 H3
// (selection now lives in the Todo module detail). Public `/t/:shareId`
// keeps its own permanent tab and is not in this set.
const RETIRED_TABS = new Set(["bot.md", "calendar.md", "todo.md", "trace.md", "email.md", "entity.md", "dev.md", "english.md", "link.md", "links.md"]);

// Right categories: Chat, Notes, Links, Files, and host-owned Diff.
// Links is its own category (todo 4153), not folded into Notes.
type RightPanel = "diff" | `artifact:${string}`;

const EMPTY_OPEN_FILES: string[] = [];
const EMPTY_FILE_TABS: Record<string, OrdinaryFileTab> = {};

const RIGHT_DIFF_ITEM: PanelItem<"diff"> = { key: "diff", label: "Diff", icon: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="18" cy="18" r="3" /><circle cx="6" cy="6" r="3" /><path d="M13 6h3a2 2 0 0 1 2 2v7" /><line x1="6" y1="9" x2="6" y2="21" /></svg> };

function chatNavTargetLabel(target: ChatTarget): string {
  return target.kind === "todo" ? `#${target.id}` : `chat ${target.id.slice(0, 8)}`;
}

// Mobile layout is always fullscreen while signed in (todo 5074): drawers stop
// above the bottom bar so the bar stays visible and interactive while a drawer
// is open. The offset matches the bar height: 1px top border + pt-1.5 + h-9
// button + bottom safe-area padding.
const MOBILE_FULLSCREEN_BAR_OFFSET = "calc(1px + 2.625rem + max(0.375rem, env(safe-area-inset-bottom)))";
// Quiet bottom bar controls per the y-design design language: base03 surface, base02
// hairline border, base01 icon color; every button shares this dim look with
// no active or highlighted state.
const MOBILE_FULLSCREEN_BUTTON_CLASS = "w-9 h-9 rounded border flex items-center justify-center cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-sol-blue focus-visible:outline-offset-2 transition-colors";
const MOBILE_FULLSCREEN_BUTTON_IDLE_CLASS = "text-sol-base01 border-sol-base02 bg-sol-base03 hover:text-sol-base0 hover:bg-sol-base02";

export default function App() {
  const { traceId: urlTraceId } = useParams<{ traceId?: string }>();
  const auth = useAuth();
  const { t, language } = useI18n();
  // The module's own `label_zhs` under zhs, then the host `module.<slug>`
  // dictionary, then the published English label (contract v36, todo 4653), so
  // module chrome speaks the account's language without the module shipping its
  // own catalog.
  const moduleLabel = useCallback(
    (artifact: { slug: string; active_version?: { label?: string | null; label_zhs?: string | null } | null }) =>
      resolveModuleLabel(artifact.slug, artifact.active_version, language, t),
    [t, language],
  );
  // Todo 4468: the persisted host selection. A signed-in account paints only
  // its own cache; a cold device waits for the preference GET.
  const initialWorkspaceOwner = useMemo(() => readHostWorkspaceOwner(localStorage), []);
  const initialViewSelectionCacheHit = useMemo(
    () => auth.isLoggedIn && readViewSelectionCache(auth.email) != null,
    [],
  );
  const initialViewSelection = useMemo<ViewSelectionValue>(() => {
    if (auth.isLoggedIn) {
      return readViewSelectionCache(auth.email) ?? DEFAULT_VIEW_SELECTION;
    }
    // A signed-out page carrying another account's tag (a session that ended
    // without logout) must not paint its legacy selection.
    if (initialWorkspaceOwner != null) return DEFAULT_VIEW_SELECTION;
    return readLegacyViewSelection()?.value ?? DEFAULT_VIEW_SELECTION;
  }, []);
  // The browser-local workspace cache is trusted only for its owning account:
  // a signed-in page needs a matching tag, a signed-out page needs no tag at
  // all (an unattributed-but-tagged cache came from another session).
  const initialWorkspaceOwnerMatches = useMemo(
    () => (auth.isLoggedIn ? initialWorkspaceOwner === auth.email : initialWorkspaceOwner == null),
    [],
  );
  // Todo 4468: local-intent markers for the persisted host selection. A user
  // action (deep link, file open, centre switch, chat select, New) must win over
  // a late preference GET even when it leaves the rendered state unchanged, so
  // entry points mark the intent explicitly instead of relying on a state diff.
  const viewSelectionTouchedRef = useRef(false);
  const viewSelectionCentreTouchedRef = useRef(false);
  /** Set by the in-place sign-out reset; suppresses one legacy-cache write. */
  const viewSelectionSignedOutResetRef = useRef(false);
  // Cold-device cache miss: hold the centre behind a neutral placeholder until
  // the preference GET settles, so the persisted centre never flashes. A deep
  // link or another local action reveals the centre immediately.
  const [viewSelectionReady, setViewSelectionReady] = useState(
    () => !auth.isLoggedIn || initialViewSelectionCacheHit,
  );
  const markViewSelectionLocal = useCallback((scope: "centre" | "selection") => {
    if (scope === "selection") viewSelectionTouchedRef.current = true;
    else viewSelectionCentreTouchedRef.current = true;
    setViewSelectionReady(true);
  }, []);
  const fileWorkspacePref = useUserPreference<unknown>("fileWorkspace", { enabled: auth.isLoggedIn });
  const viewSelectionPref = useUserPreference<ViewSelectionValue>(VIEW_SELECTION_KEY, { enabled: auth.isLoggedIn });
  const { mutate: globalMutate } = useSWRConfig();
  // One /api/module/list subscription feeds both the full module catalog
  // (Modules panel + visibility authorization) and the enabled rail catalog.
  const {
    data: moduleListResponse,
    isLoading: uiArtifactsLoading,
    mutate: mutateUiArtifacts,
  } = useSWR<unknown>(
    auth.isLoggedIn ? `${API}/api/module/list` : null,
    jsonFetcher,
  );
  // Entry chat id for the entry-only bubble layout (todo 5208). Shares the
  // ChatList SWR key, so the sidebar pin and the chat surface agree.
  const { data: entryChatData } = useSWR<{ chat_id: string }>(
    auth.isLoggedIn ? `${API}/api/chat/entry` : null,
    jsonFetcher,
  );
  const entryChatId = entryChatData?.chat_id ?? null;
  const entryChatIdRef = useRef<string | null>(null);
  entryChatIdRef.current = entryChatId;
  const handleUiArtifactRolledBack = useCallback(() => {
    void mutateUiArtifacts();
  }, [mutateUiArtifacts]);
  const allModules = useMemo(() => modulesFromPayload(moduleListResponse), [moduleListResponse]);
  const uiArtifacts = useMemo(() => allModules.filter((artifact) => artifact.enabled), [allModules]);
  const mountedUiArtifacts = useMemo(() => mountableUiArtifacts(uiArtifacts), [uiArtifacts]);
  // Persist slug → label only after a real enabled list. Logged-out and
  // in-flight loads leave the previous cache alone (no extra fetch).
  useEffect(() => {
    if (!Array.isArray(moduleListResponse)) return;
    rememberUiModuleLabels(uiArtifacts);
  }, [moduleListResponse, uiArtifacts]);
  const paletteModules = useMemo(
    () => allModules.map((module) => ({
      slug: module.slug,
      label: moduleLabel(module),
      icon: module.active_version?.icon ?? null,
    })),
    [allModules, moduleLabel],
  );
  const activityBarPins = useActivityBarVisibility(auth.isLoggedIn ? auth.email : null);
  const authorizedModuleSlugs = useMemo(
    () => new Set(allModules.map((artifact) => artifact.slug)),
    [allModules],
  );
  const activityBarVisibility = useMemo(
    () => ({ ...activityBarPins, hiddenSlugs: deriveHiddenSlugs(authorizedModuleSlugs, activityBarPins.pinnedSlugs) }),
    [activityBarPins, authorizedModuleSlugs],
  );
  const activityBarVisibilityRef = useRef(activityBarVisibility);
  activityBarVisibilityRef.current = activityBarVisibility;
  const moduleCatalogRef = useRef<{ loaded: boolean; modules: Module[] }>({ loaded: false, modules: [] });
  moduleCatalogRef.current = {
    loaded: Array.isArray(moduleListResponse),
    modules: allModules,
  };
  const uiArtifactBySlug = useMemo(
    () => new Map(mountedUiArtifacts.map((artifact) => [artifact.slug, artifact])),
    [mountedUiArtifacts],
  );
  const rightPanelItems = useMemo<PanelItem<RightPanel>[]>(
    () => [
      ...buildChatPanelItem(uiArtifacts),
      ...buildNotePanelItem(uiArtifacts),
      ...buildLinkPanelItem(uiArtifacts),
      ...buildFilePanelItem(uiArtifacts),
      RIGHT_DIFF_ITEM,
    ].map((item) => ({
      ...item,
      label: item.key === "diff" ? t("shell.diff") : panelItemLabel(item, language, t),
    })),
    [uiArtifacts, language, t],
  );
  // D1a (plan-3042-chatview.md V1): the lowest-slug enabled module claiming
  // the `shell` surface. Mounted once below, keyed only on its version_id, so
  // rollback/republish is the only thing that ever remounts it.
  const shellArtifact = useMemo(() => shellClaimant(mountedUiArtifacts), [mountedUiArtifacts]);
  // Shell-slot precedence: wait on a cold module list, then mount the module
  // claimant, else the degraded host fallback. Logged-out never waits.
  const shellSlot = resolveShellSlot({
    isLoggedIn: auth.isLoggedIn,
    uiArtifactsLoading,
    hasShellClaimant: !!shellArtifact,
  });
  const { opening: openingModuleManager, open: openModuleManagerChatRaw, prefetch: prefetchModuleManagerChat } = useOpenModuleManagerChat();
  const [sidebarOpen, setSidebarOpen] = useState(false); // mobile overlay
  const [activityBarOpen, setActivityBarOpen] = useState(false); // mobile activity bar drawer
  const [desktopSidebarOpen, setDesktopSidebarOpen] = useState(() => localStorage.getItem("desktopSidebarOpen") !== "false");
  const { data: vmListData } = useSWR<VmConfigItem[]>(
    auth.isLoggedIn ? `${API}/api/vm-config/list` : null,
    jsonFetcher,
  );
  const vmList = useMemo(() => (Array.isArray(vmListData) ? vmListData : []), [vmListData]);
  const [sidebarWidth, setSidebarWidth] = useState(() => {
    const saved = localStorage.getItem("sidebarWidth");
    return saved ? parseInt(saved, 10) : 280;
  });
  const resizingRef = useRef(false);
  // Todo 3084 H1: restore host workspace (ordinary file tabs + specials).
  const initialWorkspace = useMemo(() => {
    if (!initialWorkspaceOwnerMatches) {
      return { openTabs: [], active: null, preview: null, files: {} };
    }
    let hostOpenTabs: string[] = [];
    try {
      hostOpenTabs = (JSON.parse(localStorage.getItem("openFiles") || "[]") as string[])
        .filter((p) => isPersistableTab(p) || p.startsWith("["))
        .filter((p) => !RETIRED_TABS.has(p));
    } catch { hostOpenTabs = []; }
    const hostActive = localStorage.getItem("activeFile");
    const hostPreview = localStorage.getItem("previewFile");
    const hostFiles = readStoredDescriptors(localStorage);
    return restoreHostWorkspace(
      hostOpenTabs,
      hostActive,
      hostPreview,
      hostFiles,
      (path) => isHostWorkspaceTab(path) && !RETIRED_TABS.has(path),
      isPersistableTab,
    );
  }, []);
  const initialRecentOpened = useMemo(
    () => (initialWorkspaceOwnerMatches ? readStoredRecentOpened(localStorage) : []),
    [],
  );
  const [openFiles, setOpenFiles] = useState<string[]>(() => initialWorkspace.openTabs);
  const [recentOpened, setRecentOpened] = useState<RecentOpenedEntry[]>(() => initialRecentOpened);
  const [activeFile, setActiveFile] = useState<string | null>(() => initialWorkspace.active);
  const [previewFile, setPreviewFile] = useState<string | null>(() => initialWorkspace.preview);
  const [fileTabs, setFileTabs] = useState<Record<string, OrdinaryFileTab>>(() => initialWorkspace.files);
  // One per-tab refresh/dirty registry owner for the centre workspace (todo 3674,
  // lifted here by todo 4816 so close/preview-replace can consult a module tab's
  // `useTabDirty` state before discarding it). FileViewer renders from this
  // instance; the public viewer keeps its own fallback.
  const fileTabRefreshChrome = useTabRefreshChrome(openFiles);
  const fileTabRegistryFor = fileTabRefreshChrome.registryFor;
  // Per-link record-tab metadata (todo 4774): tab label (title), URL for the
  // ctrl+P index, and the ids the Link module detail mounts with.
  const [linkTabMeta, setLinkTabMeta] = useState<Record<string, LinkTabMeta>>(() =>
    initialWorkspaceOwnerMatches ? readStoredLinkTabMeta(localStorage) : {},
  );
  // Tab entries contributed to the ctrl+P index: the link title as the label,
  // the URL and link id as searchable keywords (todo 4774).
  const paletteTabMeta = useMemo<Record<string, PaletteTabMeta>>(() => {
    const siblings = openFiles.flatMap((key) => {
      const id = parseLinkTab(key);
      return id ? [{ id, title: linkTabMeta[key]?.title ?? null }] : [];
    });
    const out: Record<string, PaletteTabMeta> = {};
    for (const key of openFiles) {
      const id = parseLinkTab(key);
      if (id) {
        const meta = linkTabMeta[key];
        out[key] = {
          label: linkTabLabel(id, meta?.title, siblings),
          keywords: [id, meta?.url ?? ""].filter(Boolean),
        };
        continue;
      }
      const todoId = parseTodoTab(key);
      if (todoId) out[key] = { label: todoTabLabel(todoId), keywords: [todoId] };
    }
    return out;
  }, [openFiles, linkTabMeta]);
  // Also catches tabs restored by the later server preference reconciliation.
  useEffect(() => {
    const snapshot = { openTabs: openFiles, active: activeFile, preview: previewFile };
    const migrated = migrateFoodTabs(snapshot, uiArtifacts);
    if (migrated === snapshot) return;
    setOpenFiles(migrated.openTabs);
    setActiveFile(migrated.active);
    setPreviewFile(migrated.preview);
  }, [uiArtifacts, openFiles, activeFile, previewFile]);
  // Session-scoped per-tab back/forward stacks (todo 3288); not persisted with
  // the fileWorkspace preference, dies with the tab and the page reload.
  const [fileHistory, setFileHistory] = useState<TabHistoryMap>({});
  const fileHistoryRef = useRef(fileHistory);
  fileHistoryRef.current = fileHistory;
  const [fileDirty, setFileDirty] = useState<Record<string, boolean>>({});
  const fileDirtyRef = useRef(fileDirty);
  fileDirtyRef.current = fileDirty;
  // Unsaved edits can live in the host `file.dirty` map (ordinary editors) or
  // in the tab's own `TabRefreshRegistry` (module details via `useTabDirty`).
  // Both close and preview replacement confirm before discarding them.
  const confirmDiscardTab = useCallback((path: string | null | undefined): boolean => {
    if (!tabHasUnsavedChanges(path, fileDirtyRef.current, (key) => fileTabRegistryFor(key).isDirty())) {
      return true;
    }
    return window.confirm("Discard unsaved changes?");
  }, [fileTabRegistryFor]);
  const [fileFocus, setFileFocus] = useState<Record<string, FocusRequest>>({});
  // Per-tab manual refresh counters for ordinary file and link detail tabs
  // (todo 5158): Ctrl+R bumps the active tab's counter; FileViewer forwards it
  // through detailContext so the module calls its own refresh() (keeps edits).
  const [detailRefreshNonces, setDetailRefreshNonces] = useState<Record<string, number>>({});
  // Per-tab preview/edit toggle counters (todo 5219): Cmd/Ctrl+Shift+V bumps the
  // active ordinary file tab's counter; FileViewer forwards it through
  // detailContext so the File module flips its preview state (keeps edits).
  const [detailPreviewToggleNonces, setDetailPreviewToggleNonces] = useState<Record<string, number>>({});
  const [fileSearchOpen, setFileSearchOpen] = useState(false);
  const [fileSearchContext, setFileSearchContext] = useState<{ vmName: string | null; workDir: string | null }>({
    vmName: null,
    workDir: null,
  });
  const [sharedItemTabs, setSharedItemTabs] = useState<Record<string, { label: string; nonce: number }>>({});
  // Which mounted artifacts actually define a detail surface. Only known once
  // the module has loaded, so the "open full view" affordance appears with the
  // panel rather than being promised up front for a panel-only artifact.
  const [uiArtifactHasDetail, setUiArtifactHasDetail] = useState<Record<string, boolean>>({});
  const [chatHide, setChatHide] = useState(() => initialViewSelection.centreMode === "files");
  const [commandPaletteOpen, setCommandPaletteOpen] = useState(false);
  const [selectedChatId, setSelectedChatId] = useState<string | null>(() => initialViewSelection.chatId);
  // Selected-chat target gate (todo 4996): pending while a todo/chat target is
  // resolving, error with the target and reason when it fails. Published on the
  // selected-chat intent so the chat shell masks the old session and input.
  const [chatNav, setChatNavState] = useState<ChatNavState>(EMPTY_CHAT_NAV);
  const chatNavRef = useRef(chatNav);
  chatNavRef.current = chatNav;
  const updateChatNav = useCallback((next: ChatNavState) => {
    chatNavRef.current = next;
    setChatNavState(next);
  }, []);
  const chatNavGateActive = Boolean(chatNav.pending || chatNav.error);
  const workspaceActive = fileWorkspaceActive(chatHide, chatNavGateActive);
  // Freeze the outgoing active tab's draft readers before it hides (todo 5083):
  // React `<Activity>` unmounts hidden effects, including `useTabDirty`.
  useTabDirtySnapshot(fileTabRefreshChrome, activeFile, workspaceActive);
  const [chatListOpen, setChatListOpen] = useState(() => { const v = localStorage.getItem("chatListOpen"); return v === null ? false : v !== "false"; });
  const surfacesRef = useRef<MobileSurfaces>({ activity: false, left: false, right: false });
  surfacesRef.current = { activity: activityBarOpen, left: sidebarOpen, right: chatListOpen };
  const applySurface = useCallback((action: MobileSurfaceAction) => {
    const next = reconcileMobileSurfaces(surfacesRef.current, action);
    surfacesRef.current = next;
    setActivityBarOpen(next.activity);
    setSidebarOpen(next.left);
    setChatListOpen(next.right);
  }, []);
  const closeMobileContent = useCallback(() => {
    applySurface({ type: "close-content" });
  }, [applySurface]);
  const [sidebarPanel, setSidebarPanel] = useState<SidebarPanel>(() => {
    const raw = localStorage.getItem("sidebarPanel");
    // Same one-shot map as the activity-bar order (APP_TO_PANEL), including
    // retired built-ins such as reminder / routine (todo 3708).
    const saved = (raw ? migrateActivityPanelKey(raw) : raw) as SidebarPanel;
    return BUILT_IN_PANEL_ITEMS.some((panel) => panel.key === saved) || saved?.startsWith("artifact:") ? saved : "artifact:todo";
  });
  // Mobile menu toggles the left drawer: when the launcher's drawer is already
  // open it closes, otherwise it opens the remembered module panel directly
  // (todo 5077). A remembered panel that cannot mount falls back to the module
  // list, while a still-loading catalog opens the left drawer and reuses the
  // existing invalid-panel fallback once the catalog settles.
  const toggleMobileSidebar = useCallback(() => {
    const surfaces = surfacesRef.current;
    if (surfaces.activity || surfaces.left) {
      applySurface({ type: "close", surface: surfaces.activity ? "activity" : "left" });
      return;
    }
    if (uiArtifactsLoading) {
      applySurface({ type: "open", surface: "left" });
      return;
    }
    const slug = artifactSlugFromPanel(sidebarPanel);
    const artifact = slug ? uiArtifactBySlug.get(slug) : undefined;
    applySurface({ type: "open", surface: artifact && !isDetailOnlyArtifact(artifact) ? "left" : "activity" });
  }, [applySurface, sidebarPanel, uiArtifactBySlug, uiArtifactsLoading]);
  // Left-sidebar panel refresh (todo 3680, scope A: selected panel, not the
  // rail). Keyed by panel identity plus account so switching panels or
  // signing in as someone else starts a clean registry/nonce, never a click.
  const sidebarRefreshKey = `${sidebarPanel}::${auth.email ?? ""}`;
  const sidebarRefreshChrome = useTabRefreshChrome([sidebarRefreshKey]);
  // Worktree captured at diff-open time, keyed by diff tab key (todo 4701).
  // Browser-local state beside the workspace caches: a reload re-renders every
  // open diff tab on the tree it was opened from, and the URL carries none.
  const [diffWorkDirs, setDiffWorkDirs] = useState<DiffWorkDirs>(() =>
    initialWorkspaceOwnerMatches ? readDiffWorkDirs(localStorage) : {},
  );
  const [chatWorkDir, setChatWorkDir] = useState<string | null>(null);
  const [chatRefreshKey, setChatRefreshKey] = useState(0);
  // Todo row-body re-open of the selected chat (todo 3715); read at lookup
  // resolution time, so the ref tracks the latest selection.
  const [todoOpenRefreshKey, setTodoOpenRefreshKey] = useState(0);
  const selectedChatIdRef = useRef(selectedChatId);
  selectedChatIdRef.current = selectedChatId;
  // Any real selection change resolves/cancels a pending target and clears any
  // error so a stale target gate never lingers over the newly selected chat.
  // The independent targetTodoId context is preserved: openTodo/chat.open set
  // it together with the selection they resolve.
  const prevSelectedChatIdRef = useRef(selectedChatId);
  useEffect(() => {
    if (prevSelectedChatIdRef.current === selectedChatId) return;
    prevSelectedChatIdRef.current = selectedChatId;
    cancelOpenTodo();
    if (chatNavRef.current.pending || chatNavRef.current.error) {
      updateChatNav({
        pending: null,
        error: null,
        targetTodoId: chatNavRef.current.targetTodoId,
      });
    }
  }, [selectedChatId, updateChatNav]);
  // Session-scoped chat back/forward stacks (todo 4736), the chat-surface twin
  // of `fileHistory`: one entry per conversation the centre chat surface showed,
  // `null` standing for the empty new-chat composer. Not persisted, so a reload
  // starts with both arrows disabled.
  const [chatHistory, setChatHistory] = useState<ChatHistory>(EMPTY_CHAT_HISTORY);
  const chatHistoryRef = useRef(chatHistory);
  chatHistoryRef.current = chatHistory;
  const chatNavAvailability = useMemo(() => chatHistoryAvailability(chatHistory), [chatHistory]);
  // Record one chat-selection change as a stack step; a reselect is not a step
  // (R4). Every entry point calls this explicitly instead of an effect watching
  // `selectedChatId`, so adopting the persisted viewSelection is never mistaken
  // for a navigation.
  const recordChatSelection = useCallback((next: string | null) => {
    // Capture `current` here, never inside the updater: the ref is reassigned
    // during render, and an updater that runs at render time (no eager state
    // because an earlier setState in the same batch made the fiber dirty) would
    // then read `next` as the current chat and drop the step.
    const current = selectedChatIdRef.current;
    setChatHistory((prev) => recordChatStep(prev, current, next));
  }, []);
  const handleViewerSelectChat = useCallback((id: string) => {
    cancelOpenTodo();
    updateChatNav(EMPTY_CHAT_NAV);
    markViewSelectionLocal("selection");
    recordChatSelection(id);
    setSelectedChatId(id);
    applySurface(surfaceActionForHostNavigation("chat-select"));
    setChatHide(false);
  }, [markViewSelectionLocal, recordChatSelection, applySurface, updateChatNav]);
  // R6: a chat created from the empty composer replaces that entry in place, so
  // back skips the empty composer and returns to the chat the user came from.
  const replaceChatSelection = useCallback(() => {
    setChatHistory((prev) => replaceChatEntry(prev));
  }, []);
  /** Step the chat stacks by one entry; false when that direction is empty. */
  const stepSelectedChatHistory = useCallback((direction: "back" | "forward"): boolean => {
    const step = stepChatHistory(chatHistoryRef.current, selectedChatIdRef.current, direction);
    if (!step) return false;
    cancelOpenTodo();
    updateChatNav(EMPTY_CHAT_NAV);
    markViewSelectionLocal("selection");
    setChatHistory(step.history);
    setSelectedChatId(step.chatId);
    return true;
  }, [markViewSelectionLocal, updateChatNav]);
  const [rightPanelRefreshKey, setRightPanelRefreshKey] = useState(0);
  // Generic refresh for the right module mount (todo 4153). Git keeps
  // rightPanelRefreshKey; Files still publishes its own intent refresh.
  const rightPanelRefreshChrome = useTabRefreshChrome(["right-panel"]);
  const [rightPanelSpinning, setRightPanelSpinning] = useState(false);
  const refreshRightPanel = useCallback(() => {
    setRightPanelRefreshKey((k) => k + 1);
    // Module Files and Notes panels read top-level intent.nonce; Git uses refreshKey.
    // The right mount's SWR list is revalidated, then remounted, by the generic chrome.
    publishFileRefresh();
    rightPanelRefreshChrome.triggerScoped("right-panel");
    setRightPanelSpinning(true);
    setTimeout(() => setRightPanelSpinning(false), 600);
  }, [rightPanelRefreshChrome]);
  const defaultWorkDir = vmList.find(v => v.name === "default")?.work_dir;
  const effectiveWorkDir = (selectedChatId && chatWorkDir) ? chatWorkDir : defaultWorkDir;
  const [chatListTraceId, setChatListTraceId] = useState<string | null>(() => initialViewSelection.traceId);
  // Host entry points keep the chat trace-filter side effect when they open a
  // todo record tab (todo 4816), and mark it as a local view intent.
  const applyChatTraceFilter = useCallback((id: string | null) => {
    markViewSelectionLocal("selection");
    setChatListTraceId(id);
  }, [markViewSelectionLocal]);
  const [chatListRoutineName, setChatListRoutineName] = useState<string | null>(localStorage.getItem("chatListRoutineName") || null);
  const [chatListRoutineOnly, setChatListRoutineOnly] = useState<boolean>(() => localStorage.getItem("chatListRoutineOnly") === "true");
  // A routine-filter intent replaces the chat artifact intent wholesale, so the
  // host re-publishes the selected intent once the left Chat panel has consumed
  // the filter (todo 5247 repair). The right Chat/Link panels keep the todo
  // trace lock throughout.
  const chatPanelMountedRef = useRef(false);
  const chatRoutineRestorePendingRef = useRef(false);
  const [chatIntentRestoreTick, setChatIntentRestoreTick] = useState(0);
  useEffect(() => {
    if (artifactSlugFromPanel(sidebarPanel) !== "chat") chatPanelMountedRef.current = false;
  }, [sidebarPanel]);
  const [bottomPanelCollapsed, setBottomPanelCollapsed] = useState(() => localStorage.getItem("bottomPanelCollapsed") === "true");
  const [bottomPanelHeight, setBottomPanelHeight] = useState(() => {
    const saved = localStorage.getItem("bottomPanelHeight");
    return saved ? parseInt(saved, 10) : 200;
  });
  const bottomPanelResizingRef = useRef(false);
  const [rightPanelWidth, setRightPanelWidth] = useState(() => {
    const saved = localStorage.getItem("chatListWidth");
    return saved ? parseInt(saved, 10) : 220;
  });
  const [rightPanelCollapsed, setRightPanelCollapsed] = useState(() => localStorage.getItem("chatListCollapsed") === "true");
  const [rightPanel, setRightPanel] = useState<RightPanel>(() => restoreRightPanel(localStorage.getItem("rightPanel")) as RightPanel);
  const rightPanelResizingRef = useRef(false);
  // Right-panel todo scope (todo 5247): every right panel follows the host's
  // selected todo (`chatListTraceId`). File/Diff roots resolve from the todo's
  // active worktree (latest updated when several), else File falls back to its
  // workspace `assets/<todo-id>-*` directory; Diff shows no-worktree notice.
  const rightTodoId = chatListTraceId;
  const { data: rightWorktreeRows, isLoading: rightWorktreeLoading } = useSWR<unknown>(
    auth.isLoggedIn ? buildTodoWorktreesUrl(rightTodoId) : null,
    jsonFetcher,
    { revalidateOnFocus: false },
  );
  const rightWorktree = useMemo(() => pickActiveWorktree(rightWorktreeRows), [rightWorktreeRows]);
  const needsTodoAssets = !!rightTodoId && !rightWorktreeLoading && !rightWorktree && uiArtifactBySlug.has("file");
  const { data: rightAssetsListing } = useSWR<unknown>(
    auth.isLoggedIn && needsTodoAssets ? buildAssetsListUrl(defaultWorkDir ?? null) : null,
    jsonFetcher,
    { revalidateOnFocus: false },
  );
  const rightAssetsDir = useMemo(
    () => pickTodoAssetsDir(
      rightAssetsListing && typeof rightAssetsListing === "object"
        ? (rightAssetsListing as { entries?: unknown }).entries
        : null,
      rightTodoId,
    ),
    [rightAssetsListing, rightTodoId],
  );
  const rightRoots = useMemo(
    () => resolveTodoRightRoots({
      todoId: rightTodoId,
      worktree: rightWorktree,
      assetsDir: rightAssetsDir,
      workspaceDir: defaultWorkDir ?? null,
    }),
    [rightTodoId, rightWorktree, rightAssetsDir, defaultWorkDir],
  );
  // Switching the centre between files and chat closes the mobile drawers so
  // the switched centre opens unobstructed (todo 5090), but leaves the desktop
  // panes alone: collapsing both of them is the explicit full-view state, so a
  // desktop mode switch must never enter fullscreen by itself (todo 5074).
  // On mobile, clicking the already-active mode still closes the open
  // drawers, which cover the centre (todo 5171). On desktop it keeps the
  // current layout.
  const switchCentreMode = useCallback((hideChat: boolean) => {
    markViewSelectionLocal("centre");
    if (chatHide === hideChat) {
      if (window.innerWidth < 768) applySurface({ type: "close-all" });
      return;
    }
    setChatHide(hideChat);
    applySurface({ type: "close-all" });
  }, [chatHide, markViewSelectionLocal, applySurface]);
  const toggleCentreMode = useCallback(() => switchCentreMode(!chatHide), [switchCentreMode, chatHide]);
  // Jump to the main entry chat (todo 5211): closes mobile drawers, switches to
  // chat mode and selects the entry chat; falls back to plain chat mode while
  // the entry id is still loading.
  const openEntryChat = useCallback(() => {
    applySurface({ type: "close-all" });
    const id = entryChatIdRef.current;
    if (id) handleViewerSelectChat(id);
    else switchCentreMode(false);
  }, [applySurface, handleViewerSelectChat, switchCentreMode]);

  useEffect(() => {
    const persistable = openFiles.filter((key) => isPersistableTab(key) || !!fileTabs[key]);
    localStorage.setItem("openFiles", JSON.stringify(persistable));
  }, [openFiles, fileTabs]);
  useEffect(() => {
    if (activeFile && (isPersistableTab(activeFile) || fileTabs[activeFile])) {
      localStorage.setItem("activeFile", activeFile);
    } else {
      localStorage.removeItem("activeFile");
    }
  }, [activeFile, fileTabs]);
  useEffect(() => {
    if (previewFile && (isPersistableTab(previewFile) || fileTabs[previewFile])) {
      localStorage.setItem("previewFile", previewFile);
    } else {
      localStorage.removeItem("previewFile");
    }
  }, [previewFile, fileTabs]);
  // Keep each open diff tab's worktree beside the persisted workspace (todo
  // 4701). Entries leave with their tab, and the whole key leaves with none.
  useEffect(() => {
    writeDiffWorkDirs(localStorage, diffWorkDirs, openFiles);
  }, [diffWorkDirs, openFiles]);
  useEffect(() => {
    try {
      localStorage.setItem("host.fileDescriptors.v1", JSON.stringify(Object.values(fileTabs)));
    } catch { /* quota — leave prior descriptors */ }
  }, [fileTabs]);
  useEffect(() => {
    writeStoredRecentOpened(localStorage, recentOpened);
  }, [recentOpened]);
  // Mirror the link-tab metadata beside the workspace cache so a reload paints
  // titles before the server workspace GET; only open tabs are written.
  useEffect(() => {
    writeStoredLinkTabMeta(localStorage, linkTabMeta, openFiles);
  }, [linkTabMeta, openFiles]);
  // Attribute the browser-local workspace to its account (todo 4468), so the
  // restore path above only paints a cache written by this same user. A
  // signed-out page that still carries another account's tag (a session that
  // ended without logout) drops that cache instead of inheriting it.
  useEffect(() => {
    if (auth.isLoggedIn) {
      writeHostWorkspaceOwner(localStorage, auth.email);
      return;
    }
    if (readHostWorkspaceOwner(localStorage) !== null) clearUserViewCaches();
  }, [auth.isLoggedIn, auth.email]);

  const openFilesRef = useRef(openFiles);
  openFilesRef.current = openFiles;
  const previewFileRef = useRef(previewFile);
  previewFileRef.current = previewFile;
  const activeFileRef = useRef(activeFile);
  activeFileRef.current = activeFile;
  const fileTabsRef = useRef(fileTabs);
  fileTabsRef.current = fileTabs;
  const recentOpenedRef = useRef(recentOpened);
  recentOpenedRef.current = recentOpened;
  const recordRecentOpenedEntry = useCallback((entry: RecentOpenedEntry) => {
    const next = recordRecentOpened(recentOpenedRef.current, entry);
    recentOpenedRef.current = next;
    setRecentOpened(next);
  }, []);
  const recordModuleRecent = useCallback((slug: string) => {
    const trimmed = slug.trim();
    if (!trimmed) return;
    recordRecentOpenedEntry({ kind: "module", slug: trimmed });
  }, [recordRecentOpenedEntry]);
  const recordPanelModule = useCallback((panel: string) => {
    const slug = artifactSlugFromPanel(panel);
    if (!slug || slug === "chat" || slug === "module") return;
    recordModuleRecent(slug);
  }, [recordModuleRecent]);
  const openModuleManagerChat = useCallback(async (slug: string) => {
    const opened = await openModuleManagerChatRaw(slug);
    if (opened) recordModuleRecent(slug);
  }, [openModuleManagerChatRaw, recordModuleRecent]);
  const workspaceTouchedRef = useRef(false);
  const workspaceReconciledRef = useRef(false);
  // A same-account workspace cache is real content: paint it immediately rather
  // than holding the pane behind the preference GET (todo 4468).
  const [workspaceVisible, setWorkspaceVisible] = useState(
    () => !auth.isLoggedIn || initialWorkspaceOwnerMatches,
  );
  const workspaceActiveRef = useRef(workspaceActive);
  workspaceActiveRef.current = workspaceActive;
  const workspaceVisibleRef = useRef(workspaceVisible);
  workspaceVisibleRef.current = workspaceVisible;
  const lastWorkspacePayloadRef = useRef<string | null>(null);
  const touchWorkspace = useCallback(() => {
    workspaceTouchedRef.current = true;
    setWorkspaceVisible(true);
  }, []);

  // React to real auth transitions only: on mount the same-account cache hit
  // must survive so instant paint is not blanked by a redundant reset. An
  // in-place logout / revoked access drops the session's state so a later
  // sign-in as another account cannot inherit it (todo 4468 review).
  const wasLoggedInRef = useRef(auth.isLoggedIn);
  useEffect(() => {
    const wasLoggedIn = wasLoggedInRef.current;
    wasLoggedInRef.current = auth.isLoggedIn;
    if (!auth.isLoggedIn) {
      workspaceTouchedRef.current = false;
      workspaceReconciledRef.current = false;
      setWorkspaceVisible(true);
      lastWorkspacePayloadRef.current = null;
      if (wasLoggedIn) {
        setSelectedChatId(null);
        // Chat stacks are session-scoped and must not carry another account's
        // chats into the next sign-in (todo 4736).
        setChatHistory(EMPTY_CHAT_HISTORY);
        setChatHide(false);
        setChatListTraceId(null);
        setOpenFiles([]);
        setActiveFile(null);
        setPreviewFile(null);
        setFileTabs({});
        setRecentOpened([]);
        setLinkTabMeta({});
        setDiffWorkDirs({});
        setViewSelectionReady(true);
        // The reset returns the rendered selection to defaults; align the
        // local-intent baseline so the reset itself is never mistaken for a
        // user action once a new account signs in (todo 4468 review).
        viewSelectionMountRef.current = { ...DEFAULT_VIEW_SELECTION };
        viewSelectionTouchedRef.current = false;
        viewSelectionCentreTouchedRef.current = false;
        viewSelectionSignedOutResetRef.current = true;
      }
      return;
    }
    if (!wasLoggedIn) {
      // Fresh sign-in: wait for that account's preference GET and workspace.
      workspaceTouchedRef.current = false;
      workspaceReconciledRef.current = false;
      lastWorkspacePayloadRef.current = null;
      setWorkspaceVisible(false);
    }
  }, [auth.isLoggedIn]);

  // Do not leave the cached fallback hidden indefinitely if module discovery stalls.
  useEffect(() => {
    if (!auth.isLoggedIn || workspaceVisible || !fileWorkspacePref.loaded) return;
    const timer = window.setTimeout(() => setWorkspaceVisible(true), 1500);
    return () => window.clearTimeout(timer);
  }, [auth.isLoggedIn, fileWorkspacePref.loaded, workspaceVisible]);

  // Reconcile only after the authenticated preference GET and file-module mode
  // are known. A local action during the GET wins over its stale response.
  useEffect(() => {
    if (!auth.isLoggedIn || uiArtifactsLoading || !fileWorkspacePref.loaded || workspaceReconciledRef.current) return;
    const result = reconcileFileWorkspace(
      {
        openTabs: openFilesRef.current,
        active: activeFileRef.current,
        preview: previewFileRef.current,
        files: fileTabsRef.current,
      },
      fileWorkspacePref.serverValue,
      workspaceTouchedRef.current,
      (path) => isHostWorkspaceTab(path) && !RETIRED_TABS.has(path),
      isPersistableTab,
    );
    workspaceReconciledRef.current = true;
    // A restored aggregate `ui:link` tab is the link list (todo 4774 D2); the
    // per-record form is a `link:<id>` tab, so nothing is migrated here.
    const snapshot = result.snapshot;
    const meta = capLinkTabMeta({ ...(result.source === "server"
      ? linkTabMetaFromPayload(fileWorkspacePref.serverValue)
      : linkTabMeta) });
    const recent = result.source === "server"
      ? recentOpenedFromPayload(fileWorkspacePref.serverValue)
      : recentOpenedRef.current;
    const payload = serializeFileWorkspace(
      snapshot,
      (path) => isHostWorkspaceTab(path) && !RETIRED_TABS.has(path),
      isPersistableTab,
      serializeLinkTabMeta(meta, snapshot.openTabs),
      recent,
    );
    lastWorkspacePayloadRef.current = JSON.stringify(payload);
    if (result.source === "server") {
      persistHostWorkspace(localStorage, snapshot, auth.email);
      setOpenFiles(snapshot.openTabs);
      setActiveFile(snapshot.active);
      setPreviewFile(snapshot.preview);
      setFileTabs(snapshot.files);
      setRecentOpened(recent);
      setLinkTabMeta(meta);
    } else if (result.shouldPersist) {
      fileWorkspacePref.setValue(payload);
    }
    setWorkspaceVisible(true);
  }, [auth.isLoggedIn, auth.email, fileWorkspacePref.loaded, fileWorkspacePref.serverValue, fileWorkspacePref.setValue, uiArtifactsLoading]);

  // Persist complete normalized snapshots after bootstrap. This deliberately has
  // last-successful-write-wins behavior, matching activity-bar preferences.
  useEffect(() => {
    if (!auth.isLoggedIn || !workspaceReconciledRef.current) return;
    const snapshot = {
      openTabs: openFiles,
      active: activeFile,
      preview: previewFile,
      files: fileTabs,
    };
    const payload = serializeFileWorkspace(
      snapshot,
      (path) => isHostWorkspaceTab(path) && !RETIRED_TABS.has(path),
      isPersistableTab,
      serializeLinkTabMeta(linkTabMeta, openFiles),
      recentOpened,
    );
    const serialized = JSON.stringify(payload);
    if (serialized === lastWorkspacePayloadRef.current) return;
    lastWorkspacePayloadRef.current = serialized;
    fileWorkspacePref.setValue(payload);
  }, [auth.isLoggedIn, openFiles, activeFile, previewFile, fileTabs, linkTabMeta, recentOpened, fileWorkspacePref.setValue]);

  // A restored `ui:<slug>` tab whose module is disabled or no longer listed is
  // dropped instead of rendering "unavailable": fall back to the next valid
  // tab, or an empty workspace when none remains (todo 4468).
  useEffect(() => {
    if (!auth.isLoggedIn || uiArtifactsLoading || !Array.isArray(moduleListResponse)) return;
    const available = new Set(mountedUiArtifacts.map((artifact) => artifact.slug));
    const drop = openFiles.filter((key) => {
      // A record tab needs its module too (todo 4774 / 4816); drop it with the
      // same fallback instead of leaving a dead tab.
      if (parseLinkTab(key)) return !available.has("link");
      if (parseTodoTab(key)) return !available.has("todo");
      const slug = artifactSlugFromTab(key);
      return slug != null && !available.has(slug);
    });
    if (drop.length === 0) return;
    let snapshot = { openTabs: openFiles, active: activeFile, preview: previewFile, files: fileTabs };
    for (const key of drop) snapshot = closeWorkspaceTabKey(snapshot, key);
    setOpenFiles(snapshot.openTabs);
    setActiveFile(snapshot.active);
    setPreviewFile(snapshot.preview);
    setFileTabs(snapshot.files);
  }, [auth.isLoggedIn, uiArtifactsLoading, moduleListResponse, mountedUiArtifacts, openFiles, activeFile, previewFile, fileTabs]);

  const openHostWorkspaceTab = useCallback((path: string) => {
    touchWorkspace();
    // Opening a file (including a `/trace/:id` or `?entity_id=` deep link, which
    // routes through here) is a local centre intent: mark it explicitly so a
    // not-yet-settled preference GET cannot switch back to the chat centre,
    // even when the cached centre was already "files" (todo 4468 review).
    markViewSelectionLocal("centre");
    const p = path.replace(/^\.\//, "");
    // Ordinary files are host tabs; the aggregate ui:file tab is never opened.
    if (p === FILE_AGGREGATE_TAB) return;
    const moduleSlug = artifactSlugFromTab(p);
    if (moduleSlug && moduleSlug !== "module" && moduleSlug !== "file") {
      recordModuleRecent(moduleSlug);
    }
    // Todo 4774 D3 / todo 4797: `ui:link` is the unified link browser list.
    // Every generic entry point (sidebar icon, Modules row, "open full view",
    // mobile bar) reaches it here. An existing `link-list` intent keeps its
    // source / author filter; a record intent or no intent
    // latches the default all-links list instead. Record opens latch their
    // detail intent after opening the tab (see `openLink`).
    if (p === artifactTabKey("link")) {
      if (!linkListIntentFrom(getArtifactIntent("link"))) {
        setArtifactIntent("link", defaultLinkListIntent());
      }
    }
    setOpenFiles((files) => applyHostWorkspaceOpen(files, p) ?? files);
    setActiveFile(p);
    // Pin preview if this file is the current preview (opened via non-preview action)
    setPreviewFile((current) => current === p ? null : current);
    setChatHide(true);
    if (window.innerWidth < 768) applySurface(surfaceActionForHostNavigation("file-preview"));
  }, [touchWorkspace, markViewSelectionLocal, applySurface, recordModuleRecent]);

  const applyOrdinaryOpen = useCallback((
    path: string,
    vmName: string | null,
    workDir: string | null,
    preview: boolean,
    line?: number,
  ) => {
    touchWorkspace();
    markViewSelectionLocal("centre");
    // Single tab entry point for every ordinary open (chat bubble, trace note
    // list, Files panel). The caller's work dir can be the chat's project root
    // while the file lives in the workspace, and `file.open` from the trace note
    // list passes null; derive the most specific known root instead of trusting
    // it, so the viewer resolves `pages/*.md` against the root that contains it
    // (todo 4719).
    const tab = makeFileTab(
      path,
      vmName,
      fileTabWorkDir(path, workDir, effectiveWorkDir ?? null, defaultWorkDir ?? null),
    );
    // Replacing the italic preview slot discards the tab it evicts; confirm
    // first when that tab carries unsaved edits (todo 4816 review).
    const currentPreview = previewFileRef.current;
    const replacingPreview = preview
      && !openFilesRef.current.includes(tab.id)
      && !!currentPreview
      && openFilesRef.current.includes(currentPreview);
    if (replacingPreview && !confirmDiscardTab(currentPreview)) return;
    recordRecentOpenedEntry({ kind: "file", path: tab.path });
    const { snapshot: next, history: nextHistory } = openOrdinaryWorkspaceTabWithHistory(
      {
        openTabs: openFilesRef.current,
        active: activeFileRef.current,
        preview: previewFileRef.current,
        files: fileTabsRef.current,
      },
      fileHistoryRef.current,
      tab,
      preview,
    );
    setFileTabs(next.files);
    setOpenFiles(next.openTabs);
    setActiveFile(next.active);
    setPreviewFile(next.preview);
    setFileHistory(nextHistory);
    if (typeof line === "number" && Number.isFinite(line)) {
      setFileFocus((prev) => ({ ...prev, [tab.id]: { line, nonce: Date.now() } }));
    }
    setChatHide(true);
    if (window.innerWidth < 768) applySurface(surfaceActionForHostNavigation("ordinary-file"));
  }, [touchWorkspace, markViewSelectionLocal, applySurface, effectiveWorkDir, defaultWorkDir, confirmDiscardTab, recordRecentOpenedEntry]);

  const openOrdinaryFile = useCallback((
    path: string,
    line?: number,
    preview = false,
    vmName: string | null = null,
    workDir: string | null = effectiveWorkDir ?? null,
  ) => {
    const p = path.replace(/^\.\//, "");
    applyOrdinaryOpen(p, vmName, workDir, preview, line);
  }, [applyOrdinaryOpen, effectiveWorkDir]);

  const handleOpenFile = useCallback((path: string, line?: number) => {
    const p = path.replace(/^\.\//, "");
    if (isOrdinaryFilePath(p)) {
      // Explicit non-preview open pins the tab.
      openOrdinaryFile(p, line, false);
      return;
    }
    openHostWorkspaceTab(p);
  }, [openHostWorkspaceTab, openOrdinaryFile]);
  // Contract v3 (plan sub-task S0, pages/plan-2979-calendar-dynamic-ui.md
  // Part D): give any artifact's `openArtifactDetail(slug)` call the same
  // tab-open path the "Open <label> full view" button already uses.
  useEffect(() => registerArtifactDetailOpener((slug) => handleOpenFile(artifactTabKey(slug))), [handleOpenFile]);

  useEffect(() => {
    // Plan P2 (pages/plan-3042-control-plane.md): chat control-plane host
    // commands for the code/y-module/chat UI.
    const unregisterChatOpen = registerHostCommand("chat.open", (payload) => {
      const chatId = chatIdFromPayload(payload);
      if (chatId === undefined) return;
      // A todo-context chat entry (TraceView/TraceTodoDetail) carries its todo
      // id as traceId: it becomes the independent targetTodoId navigation
      // context (also mirrored to the chat-list trace filter as before).
      const todoId = traceIdFromPayload(payload);
      const targetTodoId = typeof todoId === "string" && todoId ? todoId : null;
      // Todo 4996 r3 (review repair): a direct chat selection needs no
      // blocking host gate. `flushSync` updates the selection and selected-chat
      // intent in one commit; the mounted shell derives the new target during
      // render and keeps per-chat drafts/state instead of being unmounted.
      flushSync(() => {
        cancelOpenTodo();
        markViewSelectionLocal("selection");
        if (targetTodoId) applyChatTraceFilter(targetTodoId);
        recordChatSelection(chatId);
        openChat(chatId, {
          selectedChatId,
          setSelectedChatId,
          setChatHide,
          setChatListOpen: (open) => applySurface(open ? { type: "open", surface: "right" } : surfaceActionForHostNavigation("chat-select")),
          bumpChatRefresh: () => setChatRefreshKey((k) => k + 1),
        });
        updateChatNav({ pending: null, error: null, targetTodoId });
      });
      // Opening a chat from the mobile left sidebar (chat row or module Manager
      // button) is navigation into the center column, so the left drawer folds
      // away instead of covering the opened conversation.
      if (window.innerWidth < 768) applySurface({ type: "close", surface: "left" });
    });
    const unregisterChatHistoryStep = registerHostCommand("chat.historyStep", (payload) => {
      if (!payload || typeof payload !== "object") return;
      const { direction } = payload as { direction?: unknown };
      if (direction !== "back" && direction !== "forward") return;
      stepSelectedChatHistory(direction);
    });
    const unregisterChatSetTraceFilter = registerHostCommand("chat.setTraceFilter", (payload) => {
      const traceId = traceIdFromPayload(payload);
      if (traceId === undefined) return;
      markViewSelectionLocal("selection");
      setChatTraceFilter(traceId, setChatListTraceId);
    });
    const unregisterChatSetRoutineFilter = registerHostCommand("chat.setRoutineFilter", (payload) => {
      if (!payload || typeof payload !== "object") return;
      const { routineName, routineOnly } = payload as { routineName?: unknown; routineOnly?: unknown };
      if ((routineName !== null && typeof routineName !== "string") || typeof routineOnly !== "boolean") return;
      setChatListRoutineName(routineName);
      setChatListRoutineOnly(routineOnly);
      setArtifactIntent("chat", { kind: "routine-filter", routineName, routineOnly, nonce: Date.now() });
      chatRoutineRestorePendingRef.current = true;
      if (chatPanelMountedRef.current) {
        // Already mounted: the Chat panel consumes the routine filter in its
        // layout effect on this commit; restore the selected intent afterwards.
        window.setTimeout(() => {
          if (!chatRoutineRestorePendingRef.current) return;
          chatRoutineRestorePendingRef.current = false;
          setChatIntentRestoreTick((n) => n + 1);
        }, 0);
      }
      setSidebarPanel("artifact:chat");
      if (window.innerWidth < 768) {
        applySurface({ type: "open", surface: "left" });
      } else {
        setDesktopSidebarOpen(true);
      }
    });
    // Todo 3179 H1: narrow adapters for the exported TraceView module leaf.
    // chat.open / file.open already cover chat + note/file callbacks; these three
    // fill the remaining calendar / deep-link-back gaps without aliases.
    // `link.open` lives beside the preview opener below (todo 4774).
    const unregisterCalendarFocus = registerHostCommand("calendar.focusDate", (payload) => {
      if (!payload || typeof payload !== "object") return;
      const { date } = payload as { date?: unknown };
      if (typeof date !== "string") return;
      openCalendarFocusDate(date, handleOpenFile);
    });
    const unregisterTraceClearRoute = registerHostCommand("trace.clearRoute", () => {
      if (!window.location.pathname.startsWith("/trace/")) return;
      window.history.replaceState(null, "", "/");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    // Entity selections share the module's persisted, latched intent.
    const unregisterEntityOpen = registerHostCommand("entity.open", (payload) => {
      handleEntityOpen(payload, handleOpenFile);
    });
    return () => {
      unregisterChatOpen();
      unregisterChatHistoryStep();
      unregisterChatSetTraceFilter();
      unregisterChatSetRoutineFilter();
      unregisterCalendarFocus();
      unregisterTraceClearRoute();
      unregisterEntityOpen();
    };
  }, [handleOpenFile, selectedChatId, markViewSelectionLocal, recordChatSelection, stepSelectedChatHistory, applyChatTraceFilter, updateChatNav, applySurface]);

  // Todo 3816: Modules-row activation. `openArtifactDetail` stays a direct
  // slug opener; this command classifies the catalog row first.
  useEffect(() => {
    return registerHostCommand("module.openView", (payload) => {
      const catalog = moduleCatalogRef.current;
      const decision = resolveModuleOpenView({
        payload,
        modules: catalog.modules,
        listLoaded: catalog.loaded,
        hiddenSlugs: activityBarVisibilityRef.current.hiddenSlugs,
      });
      if (decision.kind === "view") recordModuleRecent(decision.slug);
      applyModuleOpenView(decision, window.innerWidth < 768 ? "mobile" : "desktop", {
        openTab: handleOpenFile,
        setSidebarPanel,
        setMobileSidebarOpen: (open) => {
          applySurface(open ? { type: "open", surface: "left" } : { type: "close", surface: "left" });
        },
        setDesktopSidebarOpen,
        setCentreFiles: (visible) => {
          if (visible) setChatHide(true);
        },
        latchManagement: (view) => {
          setArtifactIntent("module", mergeModuleOpenViewIntent(getArtifactIntent("module"), view));
        },
      });
    });
  }, [handleOpenFile, recordModuleRecent]);

  useEffect(() => {
    return registerHostCommand("module.openRecord", (payload) => {
      runModuleOpenRecord(payload, catalogFromModules(moduleCatalogRef.current.modules), handleOpenFile);
    });
  }, [handleOpenFile]);

  useEffect(() => {
    return registerHostCommand("module.openManagerChat", (payload) => {
      if (!payload || typeof payload !== "object") return;
      const { tag, slug } = payload as { tag?: unknown; slug?: unknown };
      const identity = typeof tag === "string" ? tag : slug;
      if (typeof identity !== "string" || !identity.trim()) return;
      void openModuleManagerChat(identity);
    });
  }, [openModuleManagerChat]);

  useEffect(() => {
    if (uiArtifactsLoading) return;
    const slug = artifactSlugFromPanel(sidebarPanel);
    const artifact = slug ? uiArtifactBySlug.get(slug) : undefined;
    if (slug && (!artifact || isDetailOnlyArtifact(artifact))) setSidebarPanel("artifact:todo");
  }, [sidebarPanel, uiArtifactBySlug, uiArtifactsLoading]);

  const handlePreviewFile = useCallback((
    path: string,
    line?: number,
    vmName: string | null = null,
    workDir: string | null = effectiveWorkDir ?? null,
  ) => {
    touchWorkspace();
    const p = path.replace(/^\.\//, "");
    if (isOrdinaryFilePath(p)) {
      // Panel/link opens retain preview semantics (plan decision 5).
      openOrdinaryFile(p, line, true, vmName, workDir);
      return;
    }
    const files = openFilesRef.current;
    const currentPreview = previewFileRef.current;
    const isAlreadyOpen = files.includes(p);

    if (isAlreadyOpen && currentPreview !== p) {
      // Already open as pinned — just activate
      setActiveFile(p);
      setChatHide(true);
      if (window.innerWidth < 768) applySurface(surfaceActionForHostNavigation("file-preview"));
      return;
    }

    if (currentPreview === p) {
      // Already the preview — just activate
      setActiveFile(p);
      setChatHide(true);
      if (window.innerWidth < 768) applySurface(surfaceActionForHostNavigation("file-preview"));
      return;
    }

    if (currentPreview && files.includes(currentPreview)) {
      // Replacing the preview tab evicts it; confirm when it has unsaved edits.
      if (!confirmDiscardTab(currentPreview)) return;
      // Replace existing preview tab in-place (may drop an ordinary descriptor).
      const idx = files.indexOf(currentPreview);
      const newFiles = [...files];
      newFiles[idx] = p;
      setOpenFiles(newFiles);
      if (parseLinkTab(currentPreview)) {
        setLinkTabMeta((prev) => {
          if (!(currentPreview in prev)) return prev;
          const next = { ...prev };
          delete next[currentPreview];
          return next;
        });
      }
      if (fileTabsRef.current[currentPreview]) {
        setFileTabs((prev) => {
          if (!prev[currentPreview]) return prev;
          const next = { ...prev };
          delete next[currentPreview];
          return next;
        });
        setFileDirty((prev) => {
          if (!(currentPreview in prev)) return prev;
          const next = { ...prev };
          delete next[currentPreview];
          return next;
        });
      }
    } else if (!isAlreadyOpen) {
      // No preview exists — add new tab
      setOpenFiles((f) => f.includes(p) ? f : [...f, p]);
    }

    setPreviewFile(p);
    setActiveFile(p);
    setChatHide(true);
    if (window.innerWidth < 768) applySurface(surfaceActionForHostNavigation("file-preview"));
  }, [openOrdinaryFile, effectiveWorkDir, touchWorkspace, applySurface, confirmDiscardTab]);

  useEffect(() => {
    // Todo 4816: todo.open / todo.openTrace / chat.openTrace share one
    // registration seam; every open routes to a `todo:<id>` record tab through
    // the preview opener, preserving the trace-filter side effect.
    return registerTodoDetailEntryPoints({
      handlePreviewFile,
      setChatListTraceId: applyChatTraceFilter,
      setSelectedChatId: (id) => { markViewSelectionLocal("selection"); recordChatSelection(id); setSelectedChatId(id); },
      setChatHide: (hide) => { markViewSelectionLocal("centre"); setChatHide(hide); },
      getSelectedChatId: () => selectedChatIdRef.current,
      requestChatRefresh: () => setTodoOpenRefreshKey((k) => k + 1),
      onAfterTodoOpen: () => applySurface(surfaceActionForHostNavigation("todo-open")),
      setChatNav: updateChatNav,
      clearChatNav: () => updateChatNav(EMPTY_CHAT_NAV),
      requestFailedLabel: t("chat.shell.requestFailed"),
    });
  }, [handlePreviewFile, applyChatTraceFilter, markViewSelectionLocal, recordChatSelection, applySurface, updateChatNav, t]);

  // Todo 4774: a `link.open` payload with a link id opens a record tab keyed
  // `link:<id>` through the file preview opener (single click takes over the
  // preview slot, double click pins, preview state persists). Its metadata is
  // what labels the tab and feeds the ctrl+P index.
  const openLinkRecordTab = useCallback((target: LinkTabTarget) => {
    const key = linkTabKey(target.linkId);
    setLinkTabMeta((prev) => {
      // Re-insert so the cap drops the oldest entry, and refresh the title /
      // url from the latest payload. A payload that carries no title or url
      // (in-page link resolve reopens the same id) keeps what the tab had.
      const prior = prev[key];
      const incoming = linkTabMetaFromTarget(target);
      const next: Record<string, LinkTabMeta> = { ...prev };
      delete next[key];
      next[key] = {
        ...incoming,
        title: incoming.title ?? prior?.title ?? null,
        url: incoming.url ?? prior?.url ?? null,
        activityId: incoming.activityId ?? prior?.activityId ?? null,
        contentKey: incoming.contentKey ?? prior?.contentKey ?? null,
      };
      return capLinkTabMeta(next);
    });
    handlePreviewFile(key);
  }, [handlePreviewFile]);

  useEffect(() => {
    return registerHostCommand("link.open", (payload) => {
      handleLinkOpen(payload, handleOpenFile, openLinkRecordTab);
    });
  }, [handleOpenFile, openLinkRecordTab]);

  // Todo 4797 (browser contract v45): `link.openList` opens or activates the
  // unified `ui:link` list with source / author filters.
  useEffect(() => {
    return registerHostCommand("link.openList", (payload) => {
      handleLinkOpenList(payload, handleOpenFile);
    });
  }, [handleOpenFile]);

  const handlePinFile = useCallback((path: string) => {
    touchWorkspace();
    setPreviewFile((current) => current === path ? null : current);
  }, [touchWorkspace]);

  const handleOpenDiffFile = useCallback((path: string, workDir?: string | null) => {
    const diffPath = diffTabKey(path);
    if (workDir) {
      setDiffWorkDirs((prev) => (prev[diffPath] === workDir ? prev : { ...prev, [diffPath]: workDir }));
    }
    handlePreviewFile(diffPath);
  }, [handlePreviewFile]);

  // "Back to changes" from an unavailable diff (todo 4701): reveal the right
  // Diff panel instead of leaving the reader on a dead tab.
  const handleOpenDiffList = useCallback(() => {
    setRightPanel("diff");
    setRightPanelCollapsed(false);
    if (window.innerWidth < 768) applySurface({ type: "open", surface: "right" });
  }, [applySurface]);

  const handleCloseFile = useCallback((path: string) => {
    if (!confirmDiscardTab(path)) return;
    touchWorkspace();
    if (fileTabsRef.current[path]) {
      const next = closeWorkspaceTabKey(
        {
          openTabs: openFilesRef.current,
          active: activeFileRef.current,
          preview: previewFileRef.current,
          files: fileTabsRef.current,
        },
        path,
      );
      setOpenFiles(next.openTabs);
      setActiveFile(next.active);
      setPreviewFile(next.preview);
      setFileTabs(next.files);
      setFileHistory((prev) => dropTabHistory(prev, [path]));
      setFileDirty((prev) => {
        if (!(path in prev)) return prev;
        const dirty = { ...prev };
        delete dirty[path];
        return dirty;
      });
      setFileFocus((prev) => {
        if (!(path in prev)) return prev;
        const focus = { ...prev };
        delete focus[path];
        return focus;
      });
      return;
    }
    setOpenFiles((files) => {
      const idx = files.indexOf(path);
      const next = files.filter((f) => f !== path);
      setActiveFile((cur) => {
        if (cur !== path) return cur;
        if (next.length === 0) return null;
        return next[Math.min(idx, next.length - 1)];
      });
      return next;
    });
    setPreviewFile((current) => current === path ? null : current);
    if (isDiffTab(path)) {
      setDiffWorkDirs((prev) => {
        if (!(path in prev)) return prev;
        const next = { ...prev };
        delete next[path];
        return next;
      });
    }
    if (isSharedItemTabKey(path)) {
      setSharedItemTabs((prev) => {
        if (!(path in prev)) return prev;
        const next = { ...prev };
        delete next[path];
        return next;
      });
    }
    if (parseLinkTab(path)) {
      setLinkTabMeta((prev) => {
        if (!(path in prev)) return prev;
        const next = { ...prev };
        delete next[path];
        return next;
      });
    }
  }, [touchWorkspace, confirmDiscardTab]);

  // The search dialog lists open tabs by display path; resolve that path back
  // to its open tab key so closing reuses handleCloseFile's tab-bar behavior.
  const handleCloseFileByPath = useCallback((path: string) => {
    const key = openFilesRef.current.find(
      (tabKey) => (fileTabsRef.current[tabKey]?.path ?? tabKey) === path,
    ) ?? path;
    handleCloseFile(key);
  }, [handleCloseFile]);

  const handleCloseAllFiles = useCallback(() => {
    const anyDirty = Object.values(fileDirtyRef.current).some(Boolean)
      || openFilesRef.current.some((key) => fileTabRegistryFor(key).isDirty());
    if (anyDirty) {
      if (!window.confirm("Discard unsaved changes in open editors?")) return;
    }
    touchWorkspace();
    setOpenFiles([]);
    setActiveFile(null);
    setPreviewFile(null);
    setFileTabs({});
    setFileHistory({});
    setFileDirty({});
    setFileFocus({});
    setSharedItemTabs({});
    setLinkTabMeta({});
    setDiffWorkDirs({});
  }, [touchWorkspace, fileTabRegistryFor]);

  const handleSelectFile = useCallback((path: string) => {
    touchWorkspace();
    setActiveFile(path);
  }, [touchWorkspace]);

  const handleReorderFiles = useCallback((openTabs: string[]) => {
    touchWorkspace();
    const next = restoreHostWorkspace(
      openTabs,
      activeFileRef.current,
      previewFileRef.current,
      fileTabsRef.current,
      (path) => isHostWorkspaceTab(path) && !RETIRED_TABS.has(path),
      (path) => isPersistableTab(path) || isSharedItemTabKey(path),
    );
    setOpenFiles(next.openTabs);
    setActiveFile(next.active);
    setPreviewFile(next.preview);
    setFileTabs(next.files);
  }, [touchWorkspace]);

  const handleRemapOrdinaryFiles = useCallback((
    oldPath: string,
    newPath: string,
    vmName?: string | null,
    workDir?: string | null,
  ) => {
    touchWorkspace();
    const next = remapOrdinaryTabs(
      {
        openTabs: openFilesRef.current,
        active: activeFileRef.current,
        preview: previewFileRef.current,
        files: fileTabsRef.current,
      },
      oldPath,
      newPath,
      vmName,
      workDir,
    );
    setOpenFiles(next.openTabs);
    setActiveFile(next.active);
    setPreviewFile(next.preview);
    setFileTabs(next.files);
    const nextRecent = remapRecentFiles(recentOpenedRef.current, oldPath, newPath);
    recentOpenedRef.current = nextRecent;
    setRecentOpened(nextRecent);
    if (next.idMap.size > 0) {
      setFileHistory((prev) => remapTabHistory(prev, next.idMap));
      setFileDirty((prev) => {
        let changed = false;
        const dirty = { ...prev };
        for (const [from, to] of next.idMap) {
          if (from === to || !(from in dirty)) continue;
          dirty[to] = dirty[from];
          delete dirty[from];
          changed = true;
        }
        return changed ? dirty : prev;
      });
    }
  }, [touchWorkspace]);

  const handleRemoveOrdinaryFiles = useCallback((
    path: string,
    vmName?: string | null,
    workDir?: string | null,
  ) => {
    touchWorkspace();
    const prevFiles = fileTabsRef.current;
    const next = removeOrdinaryTabs(
      {
        openTabs: openFilesRef.current,
        active: activeFileRef.current,
        preview: previewFileRef.current,
        files: prevFiles,
      },
      path,
      vmName,
      workDir,
    );
    setOpenFiles(next.openTabs);
    setActiveFile(next.active);
    setPreviewFile(next.preview);
    setFileTabs(next.files);
    const nextRecent = removeRecentFiles(recentOpenedRef.current, path);
    recentOpenedRef.current = nextRecent;
    setRecentOpened(nextRecent);
    const removedIds = Object.keys(prevFiles).filter((id) => !(id in next.files));
    setFileHistory((prev) => dropTabHistory(prev, removedIds));
    setFileDirty((prev) => {
      let changed = false;
      const dirty = { ...prev };
      for (const id of Object.keys(prevFiles)) {
        if (id in next.files || !(id in dirty)) continue;
        delete dirty[id];
        changed = true;
      }
      return changed ? dirty : prev;
    });
  }, [touchWorkspace]);

  const stepFileTabHistory = useCallback((direction: "back" | "forward") => {
    const result = stepTabHistory(
      {
        openTabs: openFilesRef.current,
        active: activeFileRef.current,
        preview: previewFileRef.current,
        files: fileTabsRef.current,
      },
      fileHistoryRef.current,
      direction,
    );
    if (!result) return;
    touchWorkspace();
    setOpenFiles(result.snapshot.openTabs);
    setActiveFile(result.snapshot.active);
    setPreviewFile(result.snapshot.preview);
    setFileTabs(result.snapshot.files);
    setFileHistory(result.history);
  }, [touchWorkspace]);
  const handleFileBack = useCallback(() => stepFileTabHistory("back"), [stepFileTabHistory]);
  const handleFileForward = useCallback(() => stepFileTabHistory("forward"), [stepFileTabHistory]);
  // Chat-surface twin of the pair above (todo 4736): the same chord and mouse
  // buttons, routed by the visible centre surface.
  const handleChatBack = useCallback(() => stepSelectedChatHistory("back"), [stepSelectedChatHistory]);
  const handleChatForward = useCallback(() => stepSelectedChatHistory("forward"), [stepSelectedChatHistory]);

  // C1: publish retained per-location VM/work-directory context for the
  // Files module panel — no node picker in the host header (todo 4656), so
  // both locations use the default node; left follows the default work dir,
  // right the selected todo root (todo 5247; null without a selected todo so
  // the panel shows its selection prompt instead of a global root).
  usePublishFileContext(null, defaultWorkDir ?? null, null, rightRoots.fileRoot);

  // Plan 3084 H3/H4: ordinary file.open opens a host tab; search opens the host
  // dialog with the caller's VM/work-dir context; remap/remove/dirty are
  // context-scoped host commands.
  useEffect(() => {
    const unregisterFileOpen = registerHostCommand("file.open", (payload) => {
      const parsed = fileOpenPayload(payload);
      if (!parsed) return;
      applyOrdinaryOpen(parsed.path, parsed.vmName, parsed.workDir, true, parsed.line);
    });
    const unregisterSharedItem = registerHostCommand("todo.openSharedItem", (payload) => {
      const parsed = parseOpenSharedItem(payload);
      if (!parsed) return;
      setSharedItemTabs((prev) => ({
        ...prev,
        [parsed.key]: { label: parsed.label, nonce: (prev[parsed.key]?.nonce ?? 0) + 1 },
      }));
      openHostWorkspaceTab(parsed.key);
    });
    // Plan 3906 H1: reveal a directory in the left Files tree; todo 4787 adds
    // the right Files panel (with its own workDir root) for todo artifacts.
    // Todo 5247 keeps the right root todo-scoped and adapts the reveal path to
    // it instead of retargeting the root to the note workspace.
    // Pins stay untouched. No Files artifact means the command is a no-op.
    const unregisterFileReveal = registerHostCommand("file.reveal", (payload) => {
      const parsed = fileRevealPayload(payload);
      if (!parsed) return;
      if (!uiArtifactBySlug.has("file")) return;
      const revealInLeftFiles = (path: string) => {
        publishFileReveal(path, "left");
        setSidebarPanel("artifact:file");
        if (window.innerWidth < 768) {
          applySurface({ type: "open", surface: "left" });
        } else {
          setDesktopSidebarOpen(true);
        }
      };
      if (parsed.location === "right") {
        const adapted = adaptRightRevealPath({
          path: parsed.path,
          root: rightRoots.fileRoot,
          projectPath: rightRoots.projectPath,
          workspaceDir: parsed.workDir ?? defaultWorkDir ?? null,
        });
        // The right Files root stays fixed to the todo's active worktree (or
        // assets dir). A workspace path outside that root (for example
        // `assets/...` or `journals/...` in a note DIR) cannot be revealed in
        // the right tree, so route it to the workspace-rooted left Files panel
        // instead: files open as a middle file tab there, directories expand.
        if (rightRoots.fileRoot && !isPathUnderRoot(adapted, rightRoots.fileRoot)) {
          revealInLeftFiles(adapted);
          return;
        }
        publishFileReveal(adapted, "right");
        setRightPanel("artifact:file");
        setRightPanelCollapsed(false);
        if (window.innerWidth < 768) {
          applySurface({ type: "open", surface: "right" });
        }
        return;
      }
      revealInLeftFiles(parsed.path);
    });
    const unregisterFileClose = registerHostCommand("file.close", (payload) => {
      if (payload && typeof payload === "object" && typeof (payload as { tabId?: unknown }).tabId === "string") {
        handleCloseFile((payload as { tabId: string }).tabId);
        return;
      }
    });
    const unregisterFileHistoryStep = registerHostCommand("file.historyStep", (payload) => {
      if (!payload || typeof payload !== "object") return;
      const { direction } = payload as { direction?: unknown };
      if (direction !== "back" && direction !== "forward") return;
      if (direction === "back") handleFileBack(); else handleFileForward();
    });
    const unregisterFileSearch = registerHostCommand("file.search", (payload) => {
      const { vmName, workDir } = fileSearchPayload(payload);
      setFileSearchContext({ vmName, workDir });
      setFileSearchOpen(true);
    });
    const unregisterFileDirty = registerHostCommand("file.dirty", (payload) => {
      const parsed = fileDirtyPayload(payload);
      if (!parsed) return;
      setFileDirty((prev) => {
        if (!parsed.dirty) {
          if (!(parsed.tabId in prev)) return prev;
          const next = { ...prev };
          delete next[parsed.tabId];
          return next;
        }
        if (prev[parsed.tabId]) return prev;
        return { ...prev, [parsed.tabId]: true };
      });
    });
    const unregisterFileRemap = registerHostCommand("file.remap", (payload) => {
      const parsed = fileRemapPayload(payload);
      if (!parsed) return;
      handleRemapOrdinaryFiles(parsed.oldPath, parsed.newPath, parsed.vmName, parsed.workDir);
    });
    const unregisterFileRemove = registerHostCommand("file.remove", (payload) => {
      const parsed = fileRemovePayload(payload);
      if (!parsed) return;
      handleRemoveOrdinaryFiles(parsed.path, parsed.vmName, parsed.workDir);
    });
    return () => {
      unregisterFileOpen();
      unregisterSharedItem();
      unregisterFileClose();
      unregisterFileHistoryStep();
      unregisterFileSearch();
      unregisterFileDirty();
      unregisterFileRemap();
      unregisterFileRemove();
      unregisterFileReveal();
    };
  }, [applyOrdinaryOpen, defaultWorkDir, handleCloseFile, handleFileBack, handleFileForward, handleRemapOrdinaryFiles, handleRemoveOrdinaryFiles, openHostWorkspaceTab, rightRoots, uiArtifactBySlug]);

  // ---- Persisted host view selection (todo 4468) ----
  // Centre mode, selected chat and trace filter persist as one additive
  // `viewSelection:host` preference row. A local action (including a deep link)
  // before the initial GET settles wins over its stale value; a signed-out
  // session keeps the legacy per-key localStorage behaviour through the cache
  // adapter, never through direct writes here.
  const viewSelectionMountRef = useRef(initialViewSelection);
  const viewSelectionReconciledRef = useRef(false);
  const lastViewSelectionPayloadRef = useRef<string | null>(null);
  /** Adopted document whose state update has not rendered yet. */
  const viewSelectionTargetRef = useRef<string | null>(null);
  const viewSelectionFromState = useCallback(
    (): ViewSelectionValue => ({
      version: 1,
      chatId: selectedChatId,
      centreMode: chatHide ? "files" : "chat",
      traceId: chatListTraceId,
    }),
    [selectedChatId, chatHide, chatListTraceId],
  );
  useEffect(() => {
    if (viewSelectionReconciledRef.current) return;
    const mounted = viewSelectionMountRef.current;
    if (selectedChatId !== mounted.chatId || chatListTraceId !== mounted.traceId) {
      viewSelectionTouchedRef.current = true;
    }
    if (chatHide !== (mounted.centreMode === "files")) {
      viewSelectionCentreTouchedRef.current = true;
    }
  }, [selectedChatId, chatHide, chatListTraceId]);
  useEffect(() => {
    if (!auth.isLoggedIn) {
      viewSelectionTouchedRef.current = false;
      viewSelectionCentreTouchedRef.current = false;
      viewSelectionReconciledRef.current = false;
      lastViewSelectionPayloadRef.current = null;
      viewSelectionTargetRef.current = null;
      setViewSelectionReady(true);
      return;
    }
    if (!viewSelectionPref.loaded || viewSelectionReconciledRef.current) return;
    viewSelectionReconciledRef.current = true;
    setViewSelectionReady(true);
    const readSucceeded = viewSelectionPref.status === "idle";
    const stored = readSucceeded ? parseViewSelection(viewSelectionPref.serverValue) : null;
    const local = viewSelectionFromState();
    const adopt = (next: ViewSelectionValue, cache = true) => {
      setSelectedChatId(next.chatId);
      setChatHide(next.centreMode === "files");
      setChatListTraceId(next.traceId);
      if (cache) writeViewSelectionCache(auth.email, next);
      lastViewSelectionPayloadRef.current = JSON.stringify(next);
      // No pending state catch-up when the adopted document already matches
      // what is rendered; otherwise remember it until the state renders.
      viewSelectionTargetRef.current =
        JSON.stringify(next) === JSON.stringify(local) ? null : JSON.stringify(next);
    };
    // A deep link into the files/todo centre changes only the centre mode; keep
    // the stored chat/trace selection and write the merged document so a late
    // GET can never pull the user back to the chat centre.
    const mergeLocalCentre = (next: ViewSelectionValue): ViewSelectionValue =>
      viewSelectionCentreTouchedRef.current
        ? { ...next, centreMode: local.centreMode }
        : next;
    if (viewSelectionTouchedRef.current) {
      lastViewSelectionPayloadRef.current = JSON.stringify(local);
      writeViewSelectionCache(auth.email, local);
      viewSelectionPref.setValue(local);
      return;
    }
    if (stored) {
      const merged = mergeLocalCentre(stored);
      adopt(merged);
      if (viewSelectionCentreTouchedRef.current) viewSelectionPref.setValue(merged);
      return;
    }
    if (!readSucceeded) {
      // Unknown server value: keep the painted cache/default and never write a
      // failed read back as if it were the stored selection.
      lastViewSelectionPayloadRef.current = JSON.stringify(local);
      writeViewSelectionCache(auth.email, local);
      return;
    }
    // Confirmed empty server row: seed from this account's cache, else from the
    // legacy per-key entries of the pre-4468 build. The legacy seed is only
    // safe while the browser was attributed to this same account at mount (or
    // carried no tag at all); a tag from another account means a direct sign-in
    // in a browser that held that account's keys. Legacy keys and the cache are
    // written/removed only after the seeding PUT succeeds so a failure retries
    // on the next mount instead of stranding the legacy entries.
    const cache = readViewSelectionCache(auth.email);
    const sameAccountAtMount =
      initialWorkspaceOwner === auth.email || initialWorkspaceOwner === null;
    const legacy = !cache && sameAccountAtMount ? readLegacyViewSelection() : null;
    const seed = cache ?? legacy?.value ?? null;
    if (!seed) {
      lastViewSelectionPayloadRef.current = JSON.stringify(local);
      writeViewSelectionCache(auth.email, local);
      if (viewSelectionCentreTouchedRef.current) viewSelectionPref.setValue(local);
      return;
    }
    const merged = mergeLocalCentre(seed);
    adopt(merged, !legacy);
    viewSelectionPref.setValue(merged);
    if (legacy) {
      const legacyKeys = legacy.keys;
      void viewSelectionPref.flush().then((ok) => {
        if (!ok) return;
        writeViewSelectionCache(auth.email, merged);
        removeLegacyViewSelectionKeys(legacyKeys);
      });
    }
  }, [auth.isLoggedIn, auth.email, viewSelectionPref.loaded, viewSelectionPref.status, viewSelectionPref.serverValue, viewSelectionPref.setValue, viewSelectionPref.flush, viewSelectionFromState]);
  useEffect(() => {
    if (!auth.isLoggedIn || !viewSelectionReconciledRef.current) return;
    const doc = viewSelectionFromState();
    writeViewSelectionCache(auth.email, doc);
    const serialized = JSON.stringify(doc);
    const target = viewSelectionTargetRef.current;
    if (target !== null) {
      // The adoption just ran; wait for its state to render before judging the
      // document against the last persisted payload (no redundant PUT).
      if (serialized !== target) return;
      viewSelectionTargetRef.current = null;
    }
    if (serialized === lastViewSelectionPayloadRef.current) return;
    lastViewSelectionPayloadRef.current = serialized;
    viewSelectionPref.setValue(doc);
  }, [auth.isLoggedIn, auth.email, viewSelectionFromState, viewSelectionPref.setValue]);
  useEffect(() => {
    if (auth.isLoggedIn) {
      viewSelectionSignedOutResetRef.current = false;
      return;
    }
    // The sign-out transition itself resets the selection; never write that
    // revoked/previous account's in-memory values back into localStorage.
    if (viewSelectionSignedOutResetRef.current) {
      viewSelectionSignedOutResetRef.current = false;
      return;
    }
    const doc = viewSelectionFromState();
    // Never mint default legacy keys while signed out: they would trigger a
    // spurious migration PUT on the next clean login (M6).
    if (sameViewSelection(doc, DEFAULT_VIEW_SELECTION)) return;
    writeLegacyViewSelection(doc);
  }, [auth.isLoggedIn, viewSelectionFromState]);
  // Do not leave the centre hidden indefinitely if the preference GET stalls.
  useEffect(() => {
    if (!auth.isLoggedIn || viewSelectionReady) return;
    const timer = window.setTimeout(() => setViewSelectionReady(true), 1500);
    return () => window.clearTimeout(timer);
  }, [auth.isLoggedIn, viewSelectionReady]);
  // Plan P2: publish selected-chat intent for code/y-module/chat (no visible change).
  // The host header has no bot pick (todo 4656), so no botName is published;
  // a send is "no explicit pick" and the backend default bot applies.
  // R7 (plan-3046-right-sidebar.md): also carries the host trace filter, so
  // the right chat panel can consume it once it opts in via usePanelLocation.
  usePublishSelectedChatIntent(
    selectedChatId,
    null,
    chatListTraceId,
    chatRefreshKey,
    todoOpenRefreshKey,
    chatNavAvailability,
    chatNav.pending,
    chatNav.error,
    chatNav.targetTodoId,
    chatIntentRestoreTick,
  );
  // Plan H2 (pages/plan-3071-note-module.md decision 7): publish the note
  // trace-scope intent and per-location VM/work-directory context. Both
  // locations use the default node (todo 4656 removed the node picker).
  usePublishNoteIntent(chatListTraceId, null, defaultWorkDir ?? null, null, defaultWorkDir ?? null);
  // Todo 5002: the host routes the todo detail's "link existing note" action to
  // the right Notes panel with a one-shot picker request, and revalidates the
  // trace detail and note-scoped todo detail after the Note module changes a
  // relation. Both keys are plain SWR cache keys shared with those surfaces.
  useEffect(() => {
    const unregisterOpenAssociate = registerHostCommand("note.openAssociate", (payload) => {
      const todoId = todoIdFromPayload(payload);
      if (!todoId || !uiArtifactBySlug.has("note")) return;
      publishNoteIntent(todoId, null, defaultWorkDir ?? null, null, defaultWorkDir ?? null, {
        todoId,
        nonce: Date.now(),
      });
      setRightPanel("artifact:note");
      setRightPanelCollapsed(false);
      if (window.innerWidth < 768) applySurface({ type: "open", surface: "right" });
    });
    const unregisterRelationsChanged = registerHostCommand("note.relationsChanged", (payload) => {
      const todoId = todoIdFromPayload(payload);
      if (!todoId) return;
      void globalMutate(`${API}/api/trace/chats?trace_id=${encodeURIComponent(todoId)}`);
      void globalMutate(`${API}/api/todo/detail?todo_id=${encodeURIComponent(todoId)}`);
    });
    return () => {
      unregisterOpenAssociate();
      unregisterRelationsChanged();
    };
  }, [applySurface, defaultWorkDir, globalMutate, uiArtifactBySlug]);
  // Drop the pre-H3 selectedTraceId key; selection authority is the Todo module.
  // Also drop the removed node-picker key (todo 4656): the live chat module
  // still falls back to the stored node pick for `vm_name`, and a stale
  // non-default node would make creates/sends fail against the default-only
  // API with no UI left to reset it.
  useEffect(() => {
    localStorage.removeItem("selectedTraceId");
    localStorage.removeItem("selectedVM");
  }, []);
  useEffect(() => { if (chatListRoutineName) localStorage.setItem("chatListRoutineName", chatListRoutineName); else localStorage.removeItem("chatListRoutineName"); }, [chatListRoutineName]);
  useEffect(() => { localStorage.setItem("chatListRoutineOnly", String(chatListRoutineOnly)); }, [chatListRoutineOnly]);
  useEffect(() => { localStorage.setItem("chatListOpen", String(chatListOpen)); }, [chatListOpen]);
  useEffect(() => { localStorage.setItem("chatListWidth", String(rightPanelWidth)); }, [rightPanelWidth]);
  useEffect(() => { localStorage.setItem("chatListCollapsed", String(rightPanelCollapsed)); }, [rightPanelCollapsed]);
  useEffect(() => { localStorage.setItem("bottomPanelCollapsed", String(bottomPanelCollapsed)); }, [bottomPanelCollapsed]);
  useEffect(() => { localStorage.setItem("bottomPanelHeight", String(bottomPanelHeight)); }, [bottomPanelHeight]);
  useEffect(() => { localStorage.setItem("desktopSidebarOpen", String(desktopSidebarOpen)); }, [desktopSidebarOpen]);
  useEffect(() => { localStorage.setItem("sidebarPanel", sidebarPanel); }, [sidebarPanel]);
  useEffect(() => { localStorage.setItem("rightPanel", rightPanel); }, [rightPanel]);
  useEffect(() => {
    setRightPanel((current) => resolveRightPanel(current, rightPanelItems, !uiArtifactsLoading) as RightPanel);
  }, [uiArtifactsLoading, rightPanelItems]);
  // Prewarm the SWR-cached shell claimant (chat) and active left-rail module
  // bundles immediately so their fetches overlap with startup API revalidation.
  useEffect(() => {
    if (!auth.isLoggedIn) return;
    if (shellArtifact) {
      void loadArtifact(shellArtifact.active_version).catch(() => {});
    }
    const leftSlug = artifactSlugFromPanel(sidebarPanel);
    const leftArtifact = leftSlug ? uiArtifactBySlug.get(leftSlug) : undefined;
    if (leftArtifact && leftArtifact.active_version.version_id !== shellArtifact?.active_version.version_id) {
      void loadArtifact(leftArtifact.active_version).catch(() => {});
    }
  }, [auth.isLoggedIn, shellArtifact, sidebarPanel, uiArtifactBySlug]);

  // URL /trace/:traceId → open the todo record tab (`todo:<id>`, todo 4816). The
  // URL target wins over a stored preference: mark the centre intent before the
  // preference GET settles, and reveal the centre immediately on a cold device.
  useEffect(() => {
    if (!urlTraceId) return;
    markViewSelectionLocal("centre");
    applyTodoDeepLink(urlTraceId, {
      handlePreviewFile,
      setChatListTraceId: applyChatTraceFilter,
      setSidebarPanel: (panel) => setSidebarPanel(panel),
      clearChatNav: () => { cancelOpenTodo(); updateChatNav(EMPTY_CHAT_NAV); },
    });
  }, [urlTraceId, handlePreviewFile, applyChatTraceFilter, markViewSelectionLocal, updateChatNav]);

  // URL ?entity_id=... → open the Entity module detail.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const eid = params.get("entity_id");
    if (!eid) return;
    markViewSelectionLocal("centre");
    openEntity(eid, handleOpenFile);
  }, [handleOpenFile, markViewSelectionLocal]);

  const chatHideRef = useRef(chatHide);
  chatHideRef.current = chatHide;
  // Deterministic refresh region state for Ctrl+R (todo 5158): pointer presses
  // and keyboard-driven focus changes update it; asynchronous focus (for
  // example a centre composer autofocus after a sidebar click) never does.
  const refreshRegionStateRef = useRef(initialRefreshRegionState());
  const keyboardFocusWindowTimerRef = useRef<number | null>(null);
  // Rendered selection outline for the left/right sidebar content area. It
  // follows blank-area presses/focuses only; interactive item clicks keep the
  // Ctrl+R target above but do not draw the outline (todo 5158 feedback).
  const [selectedRefreshRegion, setSelectedRefreshRegion] = useState<RefreshRegion | null>(null);
  // Full view hides both side panels. The header's maximize button, the Ctrl+F
  // shortcut and the persisted layout share this one toggle; the keydown
  // handler below outlives renders, so it reads the current layout from a ref.
  const centerMaximizedRef = useRef(false);
  centerMaximizedRef.current = !desktopSidebarOpen && rightPanelCollapsed;
  const toggleCenterMaximized = useCallback(() => {
    const restorePanels = centerMaximizedRef.current;
    setDesktopSidebarOpen(restorePanels);
    setRightPanelCollapsed(!restorePanels);
  }, []);

  // Mac Ctrl+R refreshes the focused region (todo 5158): ordinary file and
  // link tabs bump their per-tab counter so the detail module calls its own
  // refresh() (keeps edits); module and host special tabs use the generic
  // two-stage tab refresh with its draft guard.
  const refreshCenterTab = useCallback(() => {
    const tabKey = activeFileRef.current;
    if (!tabKey) return;
    if (fileTabs[tabKey] || parseLinkTab(tabKey)) {
      setDetailRefreshNonces((prev) => ({ ...prev, [tabKey]: (prev[tabKey] ?? 0) + 1 }));
      return;
    }
    const isUiArtifact = tabKey.startsWith("ui:");
    const isSharedItem = !!parseSharedItemTab(tabKey);
    const isTodoTab = parseTodoTab(tabKey) != null;
    const hostRefreshable = !isUiArtifact && !isSharedItem && !isTodoTab && !fileTabs[tabKey];
    if (!tabRefreshVisible(hostRefreshable, isUiArtifact || isTodoTab)) return;
    fileTabRefreshChrome.triggerScoped(tabKey);
  }, [fileTabs, fileTabRefreshChrome]);

  const runRefreshRegion = useCallback((region: RefreshRegion) => {
    switch (region) {
      case "left-sidebar":
        sidebarRefreshChrome.triggerScoped(sidebarRefreshKey);
        break;
      case "right-sidebar":
        refreshRightPanel();
        break;
      case "chat":
        setChatRefreshKey((k) => k + 1);
        break;
      case "center-tab":
        refreshCenterTab();
        break;
    }
  }, [sidebarRefreshChrome, sidebarRefreshKey, refreshRightPanel, refreshCenterTab]);

  const refreshFocusedRegion = useCallback(() => {
    const candidate = refreshRegionStateRef.current.region;
    const availability: RefreshRegionAvailability = {
      mobile: window.innerWidth < 768,
      sidebarOpen,
      desktopSidebarOpen,
      chatListOpen,
      rightPanelCollapsed,
      chatHide,
      chatNavGateActive,
      workspaceActive,
    };
    if (candidate && refreshRegionAvailable(candidate, availability)) {
      runRefreshRegion(candidate);
      return;
    }
    // A hidden or unavailable region falls back to the visible centre surface.
    if (refreshRegionAvailable("chat", availability)) runRefreshRegion("chat");
    else if (refreshRegionAvailable("center-tab", availability)) runRefreshRegion("center-tab");
  }, [runRefreshRegion, sidebarOpen, desktopSidebarOpen, chatListOpen, rightPanelCollapsed, chatHide, chatNavGateActive, workspaceActive]);

  const openFileSearch = useCallback(() => {
    setFileSearchContext({ vmName: null, workDir: effectiveWorkDir ?? null });
    setFileSearchOpen(true);
  }, [effectiveWorkDir]);

  // Keep the preview keyboard bridge's dynamic shortcut state in sync with the
  // workspace (todo 5187): Ctrl+1-9 switches tabs only in file mode with more
  // than one open tab, mirroring the handler below.
  useEffect(() => {
    setPreviewShortcutState({ numberTabs: chatHide && openFiles.length > 1 });
  }, [chatHide, openFiles.length]);

  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      // Mac Ctrl+R refreshes the focused region (todo 5158) and never reloads
      // the page; Cmd+R remains the browser reload.
      if (
        isApplePlatform()
        && e.ctrlKey
        && !e.metaKey
        && !e.altKey
        && !e.shiftKey
        && e.key.toLowerCase() === "r"
        && !e.repeat
        && !e.defaultPrevented
      ) {
        e.preventDefault();
        refreshFocusedRegion();
        return;
      }
      if (e.ctrlKey && e.key === "`") {
        e.preventDefault();
        toggleCentreMode();
      }
      // In-page find for a visible HTML preview (todo 4832): Cmd+F on macOS,
      // Ctrl+F on other platforms. On macOS Ctrl+F falls through to the
      // full-view toggle below; other platforms keep that fallback only when
      // no preview is visible.
      if (isHtmlPreviewFindShortcut(e) && !e.defaultPrevented) {
        if (openActiveHtmlPreviewFind()) {
          e.preventDefault();
          return;
        }
      }
      // Ctrl+F toggles full view (the header's maximize button) and suppresses
      // the browser's find dialog. Text inputs get no exception: this is a
      // view-level shortcut, so it stays consistent wherever focus sits. The
      // code editor keeps its own in-file search because CodeMirror handles
      // Ctrl+F first and marks the event defaultPrevented before it bubbles
      // here.
      if (e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey && e.key === "f" && !e.defaultPrevented) {
        e.preventDefault();
        toggleCenterMaximized();
        return;
      }
      // Preview/edit toggle for ordinary Markdown, CSV and HTML file tabs
      // (todo 5219): Cmd+Shift+V on Apple, Ctrl+Shift+V elsewhere. Applies
      // regardless of input/editor focus; other contexts keep the browser
      // default. Only visible file workspace ordinary previewable tabs match.
      if (
        isFilePreviewToggleShortcut(e, isApplePlatform())
        && workspaceActiveRef.current
        && workspaceVisibleRef.current
      ) {
        const tabKey = activeFileRef.current;
        const tab = tabKey ? fileTabsRef.current[tabKey] : undefined;
        if (tabKey && tab && isFilePreviewToggleablePath(tab.path)) {
          e.preventDefault();
          setDetailPreviewToggleNonces((prev) => ({ ...prev, [tabKey]: (prev[tabKey] ?? 0) + 1 }));
          return;
        }
      }
      // Ctrl+<number> switches FileViewer tabs (1-8 by position, 9 = last tab,
      // browser convention). Only when the FileViewer panel is active (chat hidden)
      // and more than one tab is open. Ctrl-only to avoid clashing with the Mac
      // Cmd+number browser tab shortcut.
      if (e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey && e.key >= "1" && e.key <= "9") {
        const files = openFilesRef.current;
        if (chatHideRef.current && files.length > 1) {
          e.preventDefault();
          const n = Number(e.key);
          const idx = n === 9 ? files.length - 1 : n - 1;
          if (idx < files.length) handleSelectFile(files[idx]);
          return;
        }
      }
      if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key === "p") {
        e.preventDefault();
        setCommandPaletteOpen(true);
        return;
      }
      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && e.key === "p") {
        e.preventDefault();
        openFileSearch();
      }
      // Entry shortcut (todo 5211): Command+E on Apple, Alt+E elsewhere. Uses
      // e.code so non-QWERTY layouts still match; ignores IME composition and
      // key repeat, and takes over the browser's "use selection for find".
      const entryShortcut = isApplePlatform()
        ? e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey
        : e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey;
      if (entryShortcut && e.code === "KeyE" && !e.isComposing && !e.repeat && !e.defaultPrevented) {
        e.preventDefault();
        openEntryChat();
        return;
      }
      // Close active in-app file tab (todo 3237).
      // Apple: preserve the pre-change branch exactly (Ctrl+W and Cmd+W).
      // Non-Apple: Alt+W only; Ctrl+W stays with the browser.
      if (isApplePlatform()) {
        if ((e.metaKey || e.ctrlKey) && e.key === "w") {
          const el = document.activeElement;
          if ((el instanceof HTMLTextAreaElement || el instanceof HTMLInputElement) && !el.dataset.editor) return;
          e.preventDefault();
          if (activeFileRef.current) handleCloseFile(activeFileRef.current);
        }
      } else if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.code === "KeyW") {
        const el = document.activeElement;
        if (el instanceof HTMLTextAreaElement || el instanceof HTMLInputElement) return;
        e.preventDefault();
        if (activeFileRef.current) handleCloseFile(activeFileRef.current);
      }
      // History back/forward, routed by the visible centre surface: files mode
      // steps the active file tab's history (todo 3288), chat mode steps the
      // chat stacks (todo 4736). Apple: Cmd+[ / Cmd+]. Non-Apple: Alt+ArrowLeft
      // / Alt+ArrowRight. Same guard shape as the close shortcut.
      const stepVisibleHistory = (direction: "back" | "forward") => {
        if (chatHideRef.current) {
          if (direction === "back") handleFileBack(); else handleFileForward();
        } else if (direction === "back") {
          handleChatBack();
        } else {
          handleChatForward();
        }
      };
      if (isApplePlatform()) {
        if (e.metaKey && !e.ctrlKey && !e.altKey && (e.key === "[" || e.key === "]")) {
          const el = document.activeElement;
          if ((el instanceof HTMLTextAreaElement || el instanceof HTMLInputElement) && !el.dataset.editor) return;
          e.preventDefault();
          stepVisibleHistory(e.key === "[" ? "back" : "forward");
        }
      } else if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && (e.code === "ArrowLeft" || e.code === "ArrowRight")) {
        const el = document.activeElement;
        if (el instanceof HTMLTextAreaElement || el instanceof HTMLInputElement) return;
        e.preventDefault();
        stepVisibleHistory(e.code === "ArrowLeft" ? "back" : "forward");
      }
    };
    // Sandboxed (origin-null) HTML preview iframes swallow keydown events when
    // focused, so global shortcuts stop firing once the user clicks into the
    // preview. FileViewer injects a bridge that postMessages those keydowns out;
    // replay them as synthetic window events so `handler` runs unchanged.
    // Skip already-handled events so a module/detail bridge that preventDefault'd
    // does not also close/switch host tabs (3084 H3).
    const onPreviewKeydown = (e: MessageEvent) => {
      const k = (e.data as { __yPreviewKeydown?: KeyboardEventInit })?.__yPreviewKeydown;
      if (!k) return;
      const synthetic = new KeyboardEvent("keydown", k);
      window.dispatchEvent(synthetic);
    };
    window.addEventListener("keydown", handler);
    window.addEventListener("message", onPreviewKeydown);
    return () => {
      window.removeEventListener("keydown", handler);
      window.removeEventListener("message", onPreviewKeydown);
    };
  }, [handleChatBack, handleChatForward, handleCloseFile, handleFileBack, handleFileForward, handleSelectFile, openEntryChat, openFileSearch, toggleCenterMaximized, toggleCentreMode, refreshFocusedRegion]);

  // Track the refresh region for Ctrl+R through a pure state machine (todo
  // 5158). Pointer presses and keyboard-driven focus changes (only while a
  // focus-navigation key is processed) update the region; focus changes caused
  // by a pointer gesture or arriving asynchronously, and any other keydown
  // including Ctrl+R itself, leave it unchanged. The selection outline updates
  // from the same recorded events but excludes the activity rail and
  // interactive items (todo 5158 feedback).
  useEffect(() => {
    const clearKeyboardFocusWindow = () => {
      if (keyboardFocusWindowTimerRef.current !== null) {
        window.clearTimeout(keyboardFocusWindowTimerRef.current);
        keyboardFocusWindowTimerRef.current = null;
      }
    };
    const applyTargetEvent = (
      event: Extract<RefreshRegionEvent, { type: "initial" | "pointerdown" | "focusin" }>,
      target: EventTarget | null,
    ) => {
      const previous = refreshRegionStateRef.current;
      const next = reduceRefreshRegion(previous, event);
      refreshRegionStateRef.current = next;
      const recorded = event.type !== "focusin" || previous.keyboardFocusPending;
      if (!recorded) return;
      const selected = refreshSelectionFromTarget(target, next.region);
      setSelectedRefreshRegion((current) => (current === selected ? current : selected));
    };
    const onPointerDown = (e: PointerEvent) => {
      clearKeyboardFocusWindow();
      applyTargetEvent({ type: "pointerdown", targetRegion: refreshRegionFromTarget(e.target) }, e.target);
    };
    const onFocusIn = (e: FocusEvent) => {
      if (!refreshRegionStateRef.current.keyboardFocusPending) return;
      clearKeyboardFocusWindow();
      applyTargetEvent({ type: "focusin", targetRegion: refreshRegionFromTarget(e.target) }, e.target);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (!isRefreshFocusNavigationKey(e.key)) return;
      refreshRegionStateRef.current = reduceRefreshRegion(refreshRegionStateRef.current, { type: "keydown", key: e.key });
      clearKeyboardFocusWindow();
      keyboardFocusWindowTimerRef.current = window.setTimeout(() => {
        keyboardFocusWindowTimerRef.current = null;
        refreshRegionStateRef.current = reduceRefreshRegion(refreshRegionStateRef.current, { type: "keyboard-window-end" });
      }, 0);
    };
    applyTargetEvent({ type: "initial", targetRegion: refreshRegionFromTarget(document.activeElement) }, document.activeElement);
    window.addEventListener("pointerdown", onPointerDown, true);
    window.addEventListener("focusin", onFocusIn, true);
    window.addEventListener("keydown", onKeyDown, true);
    return () => {
      clearKeyboardFocusWindow();
      window.removeEventListener("pointerdown", onPointerDown, true);
      window.removeEventListener("focusin", onFocusIn, true);
      window.removeEventListener("keydown", onKeyDown, true);
    };
  }, []);

  // Mouse back/forward buttons (button 3/4) step history instead of navigating
  // the browser out of the SPA (todo 3288 S5), routed by the visible centre
  // surface like the chord (todo 4736). Default is prevented only when that
  // surface actually has a step to take.
  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (e.button !== 3 && e.button !== 4) return;
      const direction = e.button === 3 ? "back" : "forward";
      if (chatHideRef.current) {
        const activeId = activeFileRef.current;
        if (!activeId) return;
        const stack = fileHistoryRef.current[activeId]?.[direction];
        if (!stack || stack.length === 0) return;
        e.preventDefault();
        if (direction === "back") handleFileBack(); else handleFileForward();
        return;
      }
      const stack = direction === "back" ? chatHistoryRef.current.back : chatHistoryRef.current.forward;
      if (stack.length === 0) return;
      e.preventDefault();
      if (direction === "back") handleChatBack(); else handleChatForward();
    };
    window.addEventListener("mousedown", handler);
    return () => window.removeEventListener("mousedown", handler);
  }, [handleChatBack, handleChatForward, handleFileBack, handleFileForward]);

  useEffect(() => {
    const dirty = Object.values(fileDirty).some(Boolean);
    if (!dirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [fileDirty]);

  useEffect(() => {
    localStorage.setItem("sidebarWidth", String(sidebarWidth));
  }, [sidebarWidth]);

  const handleResizeStart = useCallback((e: React.PointerEvent) => {
    startPanelResize(e, {
      axis: "x",
      min: 200,
      max: 600,
      start: sidebarWidth,
      onResize: setSidebarWidth,
      onStart: () => { resizingRef.current = true; },
      onEnd: () => { resizingRef.current = false; },
    });
  }, [sidebarWidth]);

  const handleRightPanelResizeStart = useCallback((e: React.PointerEvent) => {
    startPanelResize(e, {
      axis: "x",
      sign: -1,
      min: 150,
      max: 400,
      start: rightPanelWidth,
      onResize: setRightPanelWidth,
      onStart: () => { rightPanelResizingRef.current = true; },
      onEnd: () => { rightPanelResizingRef.current = false; },
    });
  }, [rightPanelWidth]);

  const handleBottomPanelResizeStart = useCallback((e: React.PointerEvent) => {
    startPanelResize(e, {
      axis: "y",
      sign: -1,
      min: 100,
      max: 500,
      start: bottomPanelHeight,
      onResize: setBottomPanelHeight,
      onStart: () => { bottomPanelResizingRef.current = true; },
      onEnd: () => { bottomPanelResizingRef.current = false; },
    });
  }, [bottomPanelHeight]);

  const handleChatCreated = useCallback((chatId: string) => {
    cancelOpenTodo();
    updateChatNav(EMPTY_CHAT_NAV);
    markViewSelectionLocal("selection");
    // R6: created from the empty composer, the new chat takes that entry's
    // place (no step recorded), so back returns to the chat the user came from.
    if (selectedChatIdRef.current === null) replaceChatSelection();
    else recordChatSelection(chatId);
    setSelectedChatId(chatId);
  }, [markViewSelectionLocal, recordChatSelection, replaceChatSelection, updateChatNav]);

  // D-B (pages/decision-3042-chat-shell-host-seam.md): host commands the chat
  // module shell emits that had no registerHostCommand wiring yet. `chat.open`
  // / `chat.setTraceFilter` are already registered above; list refresh is
  // module-local (todo 3141), not a host command. Each remaining handler
  // mirrors the equivalent built-in ChatView prop/callback so the module shell
  // drives the same host state. Kept in its own effect (below handlePreviewFile
  // / handleChatCreated) since those are declared after
  // the control-plane effect above.
  useEffect(() => {
    const unregisterChatCreated = registerHostCommand("chat.created", (payload) => {
      const chatId = chatIdFromPayload(payload);
      if (!chatId) return;
      handleChatCreated(chatId);
    });
    const unregisterChatCleared = registerHostCommand("chat.cleared", (payload) => {
      cancelOpenTodo();
      updateChatNav(EMPTY_CHAT_NAV);
      markViewSelectionLocal("selection");
      // A user clear is a step back to the empty composer (R3). A chat that
      // 404s on load only drops the selection: recording it would push the dead
      // chat onto `back`, wipe `forward`, and make back ping-pong through it,
      // which breaks "stepping into it still recovers with forward" (R7).
      if (chatClearReasonFromPayload(payload) === "user") recordChatSelection(null);
      setSelectedChatId(null);
    });
    const unregisterWorkDirChanged = registerHostCommand("chat.workDirChanged", (payload) => {
      if (!payload || typeof payload !== "object") return;
      const { workDir } = payload as { workDir?: unknown };
      if (workDir !== null && typeof workDir !== "string") return;
      setChatWorkDir(workDir);
    });
    const unregisterOpenFile = registerHostCommand("chat.openFile", (payload) => {
      if (!payload || typeof payload !== "object") return;
      const { path, line } = payload as { path?: unknown; line?: unknown };
      if (typeof path !== "string") return;
      handlePreviewFile(path, typeof line === "number" ? line : undefined);
    });
    // chat.openTrace is registered with todo.open / todo.openTrace in
    // registerTodoDetailEntryPoints (H2 seam); do not re-register here.
    return () => {
      unregisterChatCreated();
      unregisterChatCleared();
      unregisterWorkDirChanged();
      unregisterOpenFile();
    };
  }, [handleChatCreated, handleOpenFile, handlePreviewFile, markViewSelectionLocal, recordChatSelection, updateChatNav]);

  // Tag module click-to-navigate: one type-dispatch callback covering all 10
  // tag carriers. The actual dispatch logic lives in utils/tagNavigate.ts; this
  // supplies bound setters and closes the mobile sidebar drawer after navigating.
  // The same dependencies feed the host `tag.open` command.
  const handleTagNavigate = useCallback((entityType: string, item: TagResultItem) => {
    navigateTag(entityType, item, {
      setChatListTraceId: applyChatTraceFilter,
      setSelectedChatId: (id) => {
        recordChatSelection(id);
        setSelectedChatId(id);
      },
      clearChatNav: () => {
        cancelOpenTodo();
        updateChatNav(EMPTY_CHAT_NAV);
      },
      setChatHide,
      handleOpenFile,
      handlePreviewFile,
      defaultWorkDir,
      setSidebarPanel,
      moduleCatalog: catalogFromModules(moduleCatalogRef.current.modules),
      setChatNav: updateChatNav,
      requestFailedLabel: t("chat.shell.requestFailed"),
    });
    if (window.innerWidth < 768) applySurface(surfaceActionForHostNavigation("tag-navigate"));
  }, [handleOpenFile, handlePreviewFile, applyChatTraceFilter, defaultWorkDir, applySurface, recordChatSelection, updateChatNav, t]);

  const handleTagSelect = useCallback((tag: string) => {
    setArtifactIntent("tag", { kind: "select-tag", tag, nonce: Date.now() });
    handleOpenFile(artifactTabKey("tag"));
  }, [handleOpenFile]);

  const openModulesPanel = useCallback(() => {
    if (!uiArtifactBySlug.has("module")) return;
    setSidebarPanel("artifact:module");
    if (window.innerWidth < 768) {
      applySurface({ type: "open", surface: "left" });
    } else {
      setDesktopSidebarOpen(true);
    }
  }, [uiArtifactBySlug, applySurface]);

  useEffect(() => {
    const current = activityBarVisibilityRef.current;
    publishActivityBarVisibility(current);
    return registerActivityBarVisibilityCommands({
      get pinnedSlugs() { return activityBarVisibilityRef.current.pinnedSlugs; },
      get loaded() { return activityBarVisibilityRef.current.loaded; },
      get saving() { return activityBarVisibilityRef.current.saving; },
      get error() { return activityBarVisibilityRef.current.error; },
      setSlugVisible: (slug, visible) => activityBarVisibilityRef.current.setSlugVisible(slug, visible),
      retry: () => activityBarVisibilityRef.current.retry(),
    }, authorizedModuleSlugs);
  }, [
    activityBarVisibility.pinnedSlugs,
    activityBarVisibility.hiddenSlugs,
    activityBarVisibility.loaded,
    activityBarVisibility.saving,
    activityBarVisibility.error,
    authorizedModuleSlugs,
  ]);

  useEffect(() => {
    // Todo 3164: tag module result clicks open carrier viewers through the host.
    return registerHostCommand("tag.open", (payload) => {
      if (!payload || typeof payload !== "object") return;
      const { entityType, item } = payload as { entityType?: unknown; item?: unknown };
      if (typeof entityType !== "string" || !item || typeof item !== "object") return;
      const id = (item as { id?: unknown }).id;
      if (typeof id !== "string") return;
      const title = (item as { title?: unknown }).title;
      const resultItem: TagResultItem = typeof title === "string" ? { id, title } : { id };
      handleTagNavigate(entityType, resultItem);
    });
  }, [handleTagNavigate]);

  const handleLogout = useCallback(() => {
    auth.logout();
  }, [auth]);

  const closeTabShortcut = useMemo(() => closeTabShortcutLabel(), []);
  const commandActions: CommandAction[] = useMemo(() => [
    {
      id: 'close-file-tab',
      label: t("command.closeFileTab"),
      shortcut: closeTabShortcut,
      execute: () => {
        if (activeFileRef.current) handleCloseFile(activeFileRef.current);
      },
    },
    {
      id: 'close-all-editors',
      label: t("command.closeAllEditors"),
      execute: handleCloseAllFiles,
    },
  ], [closeTabShortcut, handleCloseAllFiles, handleCloseFile, t]);

  const sidebarPanelSlug = artifactSlugFromPanel(sidebarPanel);
  const sidebarArtifact = sidebarPanelSlug ? uiArtifactBySlug.get(sidebarPanelSlug) : undefined;
  const handleSidebarDetailAvailable = useMemo(() => {
    const slug = sidebarArtifact?.slug;
    if (!slug) return undefined;
    return (hasDetail: boolean) => setUiArtifactHasDetail((prev) => (
      prev[slug] === hasDetail ? prev : { ...prev, [slug]: hasDetail }
    ));
  }, [sidebarArtifact?.slug]);

  const viewportWidth = useViewportWidth();
  const isMobileViewport = viewportWidth < 768;
  // Only the right panel mount the user can actually see owns the shared
  // refresh chrome (todo 5082): the hidden desktop pane and the hidden mobile
  // drawer must not both register bound SWR mutates for "right-panel".
  const desktopRightPanelActive = viewportWidth >= 640 && !rightPanelCollapsed && !desktopRightBlocked(viewportWidth, chatListOpen);
  const mobileRightPanelActive = isMobileViewport && chatListOpen;
  const renderRightPanel = (mobile = false) => {
    const artifactSlug = artifactSlugFromPanel(rightPanel);
    const artifact = artifactSlug ? uiArtifactBySlug.get(artifactSlug) : undefined;
    const closeMobile = () => { if (mobile) applySurface(surfaceActionForHostNavigation("chat-select")); };
    const refreshActive = mobile ? mobileRightPanelActive : desktopRightPanelActive;

    if (artifact) {
      return (
        <ArtifactMount
          slug={artifact.slug}
          artifactId={artifact.module_id}
          version={artifact.active_version}
          label={moduleLabel(artifact)}
          surface="panel"
          panelLocation="right"
          onRolledBack={handleUiArtifactRolledBack}
          refreshRegistry={refreshActive ? rightPanelRefreshChrome.registryFor("right-panel") : null}
          refreshNonce={refreshActive ? rightPanelRefreshChrome.nonceFor("right-panel") : undefined}
        />
      );
    }
    if (!rightTodoId) {
      return <p className="text-sol-base01 italic text-xs p-3">{t("git.selectTodo")}</p>;
    }
    if (!rightRoots.diffRoot) {
      return <p className="text-sol-base01 italic text-xs p-3">{t("git.noWorktree")}</p>;
    }
    return <GitPanel isLoggedIn={auth.isLoggedIn} workDir={rightRoots.diffRoot} onSelectFile={(path) => { handleOpenDiffFile(path, rightRoots.diffRoot); closeMobile(); }} refreshKey={rightPanelRefreshKey} />;
  };
  // Mobile has no non-fullscreen mode (todo 5074): the three top header rows
  // stay hidden and the bottom bar carries the mobile actions. Desktop keeps
  // its own header and center mode tabs unchanged.
  const mobileCompactLayout = isMobileViewport && auth.isLoggedIn;
  // Expanded markdown reader (todo 4635): this toggle already hides both side
  // panes, so it also switches the file/entity markdown detail to the centred
  // reading column + active TOC (see host/readerLayout.ts).
  const centerMaximized = !desktopSidebarOpen && rightPanelCollapsed;
  useContentDrawerLifecycle({
    surface: mobileContentSurface(viewportWidth, sidebarOpen, chatListOpen),
    onClose: closeMobileContent,
  });
  const rightSurfaces = rightPanelSurfaces(viewportWidth, rightPanelCollapsed, chatListOpen);
  const refreshAvailability: RefreshRegionAvailability = {
    mobile: isMobileViewport,
    sidebarOpen,
    desktopSidebarOpen,
    chatListOpen,
    rightPanelCollapsed,
    chatHide,
    chatNavGateActive,
    workspaceActive,
  };
  const leftSidebarRefreshSelected = selectedRefreshRegion === "left-sidebar" && refreshRegionAvailable("left-sidebar", refreshAvailability);
  const rightSidebarRefreshSelected = selectedRefreshRegion === "right-sidebar" && refreshRegionAvailable("right-sidebar", refreshAvailability);

  return (
    <ErrorBoundary className="h-dvh">
    <div
      className="h-dvh flex flex-col overflow-hidden"
      style={mobileCompactLayout ? ({ "--y-mobile-fullscreen-bar-offset": MOBILE_FULLSCREEN_BAR_OFFSET } as CSSProperties) : undefined}
    >
      {/* Desktop-only header bar */}
      {auth.isLoggedIn && (
        <div data-drawer-background="">
        <DesktopHeaderBar
          leftOpen={desktopSidebarOpen}
          bottomOpen={!bottomPanelCollapsed}
          rightOpen={!rightPanelCollapsed}
          maximized={centerMaximized}
          onOpenFileSearch={openFileSearch}
          onToggleLeft={() => setDesktopSidebarOpen(v => !v)}
          onToggleBottom={() => setBottomPanelCollapsed(v => !v)}
          onToggleRight={() => setRightPanelCollapsed(v => !v)}
          onToggleMaximize={toggleCenterMaximized}
          meta={
            <>
              {chatListTraceId && (
                <button
                  onClick={() => applyTodoHeaderChip(chatListTraceId, { handlePreviewFile, setChatListTraceId: applyChatTraceFilter, clearChatNav: () => { cancelOpenTodo(); updateChatNav(EMPTY_CHAT_NAV); } })}
                  className="shrink-0 text-sol-base01 hover:text-sol-base1 text-xs font-mono cursor-pointer"
                >
                  #{chatListTraceId.slice(0, 8)}
                </button>
              )}
              <span className="min-w-0 truncate" title={effectiveWorkDir ?? undefined}>{effectiveWorkDir}</span>
            </>
          }
        />
        </div>
      )}
      <div className="flex flex-1 min-h-0">
        {/* Left: Activity Bar */}
        <ActivityBar
          isLoggedIn={auth.isLoggedIn}
          artifacts={uiArtifacts}
          artifactsLoaded={!auth.isLoggedIn || !uiArtifactsLoading}
          sidebarOpen={window.innerWidth < 768 ? sidebarOpen : desktopSidebarOpen}
          onToggleSidebar={() => {
            const isMobile = window.innerWidth < 768;
            if (isMobile) applySurface({ type: "toggle", surface: "left" });
            else setDesktopSidebarOpen((v) => !v);
          }}
          activePanel={sidebarPanel}
          onSelectPanel={(panel) => { setSidebarPanel(panel); recordPanelModule(panel); }}
          onOpenDetail={(slug) => handleOpenFile(artifactTabKey(slug))}
          email={auth.email}
          gsiReady={auth.gsiReady}
          onLogout={handleLogout}
          pinnedSlugs={activityBarVisibility.pinnedSlugs}
          modulesAvailable={uiArtifactBySlug.has("module")}
          onOpenModules={openModulesPanel}
        />
        {/* Mobile overlay backdrop (sidebar or activity bar) */}
        {activityBarOpen && (
          <div className="fixed inset-0 bg-black/40 z-20 md:hidden" onClick={() => applySurface({ type: "close", surface: "activity" })} />
        )}
        {/* Mobile: Activity Bar drawer */}
        <div
          className={`
            fixed top-0 bottom-[var(--y-mobile-fullscreen-bar-offset,0px)] left-0 z-30 transform transition-transform duration-200
            md:hidden
            shrink-0 border-r border-sol-base02 bg-sol-base03 overflow-y-auto
            ${activityBarOpen ? "translate-x-0" : "-translate-x-full hidden"}
          `}
          style={{ width: 200 }}
        >
          <ActivityBar
            mobile
            isLoggedIn={auth.isLoggedIn}
            artifacts={uiArtifacts}
            artifactsLoaded={!auth.isLoggedIn || !uiArtifactsLoading}
            sidebarOpen={sidebarOpen}
            onToggleSidebar={() => applySurface({ type: "toggle", surface: "left" })}
            activePanel={sidebarPanel}
            onSelectPanel={(panel) => { setSidebarPanel(panel); recordPanelModule(panel); applySurface({ type: "open", surface: "left" }); }}
            onOpenDetail={(slug) => { handleOpenFile(artifactTabKey(slug)); applySurface({ type: "close", surface: "activity" }); }}
            email={auth.email}
            gsiReady={auth.gsiReady}
            onLogout={handleLogout}
            pinnedSlugs={activityBarVisibility.pinnedSlugs}
            modulesAvailable={uiArtifactBySlug.has("module")}
            onOpenModules={openModulesPanel}
          />
        </div>
        {/* Left: Sidebar (global views) */}
        <LeftContentDrawer
          open={sidebarOpen}
          desktopOpen={desktopSidebarOpen}
          width={sidebarWidth}
          onClose={() => applySurface({ type: "close", surface: "left" })}
          onBackToModules={() => applySurface({ type: "open", surface: "activity" })}
          onResizePointerDown={handleResizeStart}
          refreshSelected={leftSidebarRefreshSelected}
        >
          {(() => {
            // Every module panel gets the unified header row (todo 4959); the
            // detail-surface check only decides the full-view button vs. a
            // module-name placeholder.
            const fullViewLabel = sidebarArtifact && uiArtifactHasDetail[sidebarArtifact.slug]
              ? t("shell.openFullView", { label: moduleLabel(sidebarArtifact) })
              : null;
            const headerProps = sidebarArtifact
              ? {
                  label: moduleLabel(sidebarArtifact),
                  fullViewLabel,
                  canRefresh: auth.isLoggedIn,
                  openingChat: openingModuleManager,
                  refreshing: sidebarRefreshChrome.isRefreshing(sidebarRefreshKey),
                  chatLabel: t("module.managerButton", { label: moduleLabel(sidebarArtifact) }),
                  refreshLabel: t("shell.refresh"),
                  onOpenFullView: () => handleOpenFile(artifactTabKey(sidebarArtifact.slug)),
                  onOpenChat: () => void openModuleManagerChat(sidebarArtifact.slug),
                  onPrefetchChat: () => prefetchModuleManagerChat(sidebarArtifact.slug),
                  onRefresh: () => sidebarRefreshChrome.triggerScoped(sidebarRefreshKey),
                }
              : null;
            // The panel refresh control uses the same scoped refresh chrome as
            // a centre detail tab: the registry and nonce are supplied
            // unconditionally below, so any module that adopts the mechanism
            // (or already reads through plain `useSWR`) gets it
            // revalidated/remounted the same way; the module may opt into
            // `useTabDirty` as its own guard.
            const body =
              sidebarArtifact ? (
                <div className="h-full overflow-auto" data-ui-artifact-sidebar={sidebarArtifact.slug}>
                  <ArtifactMount
                    slug={sidebarArtifact.slug}
                    artifactId={sidebarArtifact.module_id}
                    version={sidebarArtifact.active_version}
                    label={moduleLabel(sidebarArtifact)}
                    surface="panel"
                    panelLocation="left"
                    onRolledBack={handleUiArtifactRolledBack}
                    onDetailAvailable={handleSidebarDetailAvailable}
                    onMounted={() => {
                      if (sidebarArtifact.slug !== "chat") return;
                      chatPanelMountedRef.current = true;
                      if (!chatRoutineRestorePendingRef.current) return;
                      chatRoutineRestorePendingRef.current = false;
                      setChatIntentRestoreTick((n) => n + 1);
                    }}
                    refreshRegistry={sidebarRefreshChrome.registryFor(sidebarRefreshKey)}
                    refreshNonce={sidebarRefreshChrome.nonceFor(sidebarRefreshKey)}
                  />
                </div>
              ) : null;
            return (
              <div className="flex flex-col h-full min-h-0">
                {headerProps ? <SidebarModuleHeader {...headerProps} /> : null}
                <div className="flex-1 min-h-0 overflow-hidden">
                  <ErrorBoundary label={t("shell.panel")}>{body}</ErrorBoundary>
                </div>
              </div>
            );
          })()}
        </LeftContentDrawer>
        {/* Center + Right */}
        <div className="flex-1 flex min-w-0 min-h-0">
          {/* Center column */}
          <ReaderLayoutProvider expanded={centerMaximized}>
          <div data-drawer-background="" className="flex-1 flex flex-col min-w-0 min-h-0">
            {/* Center mode switcher header (desktop only; mobile uses the bottom bar) */}
            {!mobileCompactLayout && (
              <CentreModeTabs
                mode={chatHide ? "files" : "chat"}
                onModeChange={(mode) => switchCentreMode(mode === "files")}
              />
            )}
            {/* Center top: FileViewer / ChatView */}
            <div className="flex-1 min-w-0 min-h-0 flex flex-col overflow-hidden relative">
              {!viewSelectionReady && (
                <div className="absolute inset-0 z-10 flex items-center justify-center bg-sol-base03 text-sol-base01 text-xs font-mono">
                  {t("shell.loading")}
                </div>
              )}
              {/* Target-loading gate (todo 4996 r3 review repair): the async
                  todo lookup gate still paints instead of the old detail, but
                  FileViewer and the chat shell stay mounted and hidden so
                  module drafts and shell state survive every transition. The
                  direct chat.open path never sets this gate. */}
              {chatNavGateActive ? (() => {
                const target = chatNav.pending ?? chatNav.error?.target ?? null;
                const error = chatNav.error;
                return (
                  <div
                    className="absolute inset-0 z-20 flex flex-col items-center justify-center gap-2 bg-sol-base03 p-4 text-center"
                    role={error ? "alert" : "status"}
                    aria-live="polite"
                    data-testid="chat-nav-gate"
                  >
                    {target && (
                      <span className="font-mono text-xs text-sol-base1" title={target.id}>
                        {chatNavTargetLabel(target)}
                      </span>
                    )}
                    {error && target ? (
                      <>
                        <p className="text-sm text-sol-base1 break-words max-w-xl">
                          {t("chat.shell.loadFailed")}
                        </p>
                        {error.message && (
                          <p className="text-xs font-mono text-sol-base1 break-words max-w-xl">{error.message}</p>
                        )}
                        <button
                          type="button"
                          onClick={() => {
                            if (target.kind === "todo") runHostCommand("todo.open", { todoId: target.id });
                            else runHostCommand("chat.open", { chatId: target.id });
                          }}
                          className="px-2.5 py-1 text-xs font-semibold rounded bg-sol-base02/50 text-sol-base1 hover:underline cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sol-blue"
                        >
                          {t("trace.retry")}
                        </button>
                      </>
                    ) : (
                      <>
                        <svg
                          className="w-5 h-5 text-sol-blue animate-spin"
                          viewBox="0 0 24 24"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth="2.5"
                          strokeLinecap="round"
                          aria-hidden="true"
                        >
                          <path d="M21 12a9 9 0 1 1-6.219-8.56" />
                        </svg>
                        <p className="text-sm text-sol-base1">
                          {t("chat.shell.opening", {
                            target: target ? chatNavTargetLabel(target) : "",
                          })}
                        </p>
                      </>
                    )}
                  </div>
                );
              })() : null}
              {/* FileViewer (shown when chat hidden and no target gate paints) */}
              <LazyActivity active={workspaceActive}>
                <div className="absolute inset-0" data-refresh-region="center-tab">
                  <ErrorBoundary label={t("shell.panel")}>
                    <FileViewer visible={workspaceActive} openFiles={workspaceVisible ? openFiles : EMPTY_OPEN_FILES} activeFile={workspaceVisible ? activeFile : null} onSelectFile={handleSelectFile} onCloseFile={handleCloseFile} onReorderFiles={handleReorderFiles} workDir={effectiveWorkDir} defaultWorkDir={defaultWorkDir} diffWorkDirs={diffWorkDirs} onOpenDiffList={handleOpenDiffList} sharedItemTabs={sharedItemTabs} fileTabs={workspaceVisible ? fileTabs : EMPTY_FILE_TABS} linkTabMeta={linkTabMeta} fileDirty={fileDirty} fileFocus={fileFocus} detailRefreshNonces={detailRefreshNonces} detailPreviewToggleNonces={detailPreviewToggleNonces} uiArtifacts={mountedUiArtifacts} uiArtifactsLoaded={!auth.isLoggedIn || !uiArtifactsLoading} onUiArtifactRolledBack={handleUiArtifactRolledBack} onSelectChat={handleViewerSelectChat} previewFile={workspaceVisible ? previewFile : null} onPinFile={handlePinFile} fileHistory={fileHistory} onFileBack={handleFileBack} onFileForward={handleFileForward} tabRefreshChrome={fileTabRefreshChrome} hideTabStrip={mobileCompactLayout} />
                  </ErrorBoundary>
                </div>
              </LazyActivity>
              {/* Chat stays mounted while hidden. The shell module owns the live
                  view; ChatFallbackView covers a disabled or failed module. */}
              <EntryChatIdContext.Provider value={entryChatId}>
              <div className={`absolute inset-0 flex flex-col ${chatHide || chatNavGateActive ? "hidden" : ""}`} data-refresh-region="chat">
                {shellSlot === "loading" ? (
                  <div className="flex-1 flex items-center justify-center text-sol-base01 text-xs font-mono">
                    {t("shell.loadingChatSurface")}
                  </div>
                ) : shellSlot === "module" && shellArtifact ? (
                  // D1a: a module claiming `shell` replaces the host ChatView
                  // in this slot. Keyed only on version_id, so republishing an
                  // unrelated module or a slug reordering never remounts it.
                  // On bundle failure, keep ChatFallbackView under FailureCard
                  // so the conversation stays readable + sendable (D1f).
                  <ArtifactMount
                    key={shellArtifact.active_version.version_id}
                    slug={shellArtifact.slug}
                    artifactId={shellArtifact.module_id}
                    version={shellArtifact.active_version}
                    surface="shell"
                    onRolledBack={handleUiArtifactRolledBack}
                    fallback={
                      <ChatFallbackView
                        chatId={selectedChatId}
                        onChatCreated={handleChatCreated}
                      />
                    }
                  />
                ) : !auth.isLoggedIn ? (
                  <div className="flex-1 flex flex-col items-center justify-center gap-4">
                    <GoogleSignInButton gsiReady={auth.gsiReady} />
                  </div>
                ) : (
                  <ChatFallbackView
                    chatId={selectedChatId}
                    onChatCreated={handleChatCreated}
                  />
                )}
              </div>
              </EntryChatIdContext.Provider>
            </div>
            {/* Bottom panel: Terminal (VS Code style) */}
            {!bottomPanelCollapsed && (
              <>
                {/* Resize handle */}
                <div
                  className="hidden md:block h-1 cursor-row-resize shrink-0 group relative"
                  onPointerDown={handleBottomPanelResizeStart}
                >
                  <div className="absolute inset-x-0 top-0 h-1 hover:bg-sol-blue/40 active:bg-sol-blue/60" />
                </div>
                <div
                  className="hidden md:flex shrink-0 border-t border-sol-base02 bg-sol-base03 overflow-hidden flex-col"
                  style={{ height: bottomPanelHeight }}
                >
                  <TerminalView isLoggedIn={auth.isLoggedIn} vmName={null} workDir={effectiveWorkDir} />
                </div>
              </>
            )}
          </div>
          </ReaderLayoutProvider>
          {/* Right panel (scoped views, always visible independent of chatHide).
              Round-2 gap closure (plan-3046-right-sidebar.md R2/R3): the
              category row lives inside this resizable pane, above the body,
              so it disappears with the drawer on collapse. Category clicks
              only switch panels; Close (here or the header toggle below) is
              the only thing that collapses. */}
          <div
            data-drawer-background=""
            data-desktop-right-pane=""
            data-refresh-region="right-sidebar"
            className={`${rightSurfaces.desktopPaneActive ? "hidden md:flex" : "hidden"} shrink-0 border-l border-sol-base02 bg-sol-base03 overflow-hidden relative flex-col`}
            style={{ width: rightPanelWidth }}
          >
            {rightSurfaces.desktopPaneMounted && (
              <LazyActivity active={rightSurfaces.desktopPaneActive}>
                <div
                  className="absolute top-0 -left-2 w-4 lg:w-1 lg:left-0 h-full cursor-col-resize z-10 group"
                  onPointerDown={handleRightPanelResizeStart}
                >
                  <div className="absolute top-0 left-2 lg:left-0 w-1 h-full hover:bg-sol-blue/40 active:bg-sol-blue/60" />
                </div>
                <RightActivityBar
                  items={rightPanelItems}
                  activePanel={rightPanel}
                  onSelectPanel={(panel) => { setRightPanel(panel); recordPanelModule(panel); }}
                  onRefresh={refreshRightPanel}
                  onClose={() => setRightPanelCollapsed(true)}
                  refreshing={rightPanelSpinning}
                />
                <div className="flex-1 min-h-0 overflow-hidden">
                  <ErrorBoundary label={t("shell.panel")}>{renderRightPanel()}</ErrorBoundary>
                </div>
              </LazyActivity>
            )}
            <RefreshRegionSelection visible={rightSidebarRefreshSelected} />
          </div>
          <RightContentDrawer open={chatListOpen} width={rightPanelWidth} refreshSelected={rightSidebarRefreshSelected}>
            <RightActivityBar
              items={rightPanelItems}
              activePanel={rightPanel}
              onSelectPanel={(panel) => { setRightPanel(panel); recordPanelModule(panel); }}
              onRefresh={refreshRightPanel}
              onClose={() => applySurface({ type: "close", surface: "right" })}
              refreshing={rightPanelSpinning}
            />
            <div className={`flex-1 min-h-0 overflow-auto ${CONTENT_DRAWER_BODY_CLASS}`}>
              <ErrorBoundary label={t("shell.panel")}>{renderRightPanel(true)}</ErrorBoundary>
            </div>
          </RightContentDrawer>
        </div>
      </div>
      {mobileCompactLayout && (
        // Mobile always carries its actions (menu, files, chat, search, chat
        // list) in a bottom bar. It is a flex child of the root column so the
        // content area reserves its height instead of being covered.
        <div
          data-testid="mobile-fullscreen-controls"
          style={{ paddingBottom: "max(0.375rem, env(safe-area-inset-bottom))" }}
          className="md:hidden relative z-40 shrink-0 flex items-center justify-center gap-1 border-t border-sol-base02 bg-sol-base03 px-2 pt-1.5"
        >
          <button
            type="button"
            data-testid="mobile-fullscreen-entry"
            onClick={openEntryChat}
            title={t("role.entry")}
            aria-label={t("role.entry")}
            className={`${MOBILE_FULLSCREEN_BUTTON_CLASS} ${MOBILE_FULLSCREEN_BUTTON_IDLE_CLASS}`}
          >
            <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M3 11.5 12 4l9 7.5" /><path d="M5.5 10v9.5h13V10" /><path d="M10 19.5v-5h4v5" />
            </svg>
          </button>
          <button
            type="button"
            data-testid="mobile-fullscreen-menu"
            onClick={toggleMobileSidebar}
            title={t("shell.menu")}
            aria-label={t("shell.menu")}
            className={`${MOBILE_FULLSCREEN_BUTTON_CLASS} ${MOBILE_FULLSCREEN_BUTTON_IDLE_CLASS}`}
          >
            <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <line x1="3" y1="6" x2="21" y2="6" /><line x1="3" y1="12" x2="21" y2="12" /><line x1="3" y1="18" x2="21" y2="18" />
            </svg>
          </button>
          <button
            type="button"
            data-testid="mobile-fullscreen-files"
            onClick={() => switchCentreMode(true)}
            title={t("shell.filesMode")}
            aria-label={t("shell.filesMode")}
            className={`${MOBILE_FULLSCREEN_BUTTON_CLASS} ${MOBILE_FULLSCREEN_BUTTON_IDLE_CLASS}`}
          >
            <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" /><polyline points="14 2 14 8 20 8" /><line x1="16" y1="13" x2="8" y2="13" /><line x1="16" y1="17" x2="8" y2="17" /><polyline points="10 9 9 9 8 9" />
            </svg>
          </button>
          <button
            type="button"
            data-testid="mobile-fullscreen-chat"
            onClick={() => switchCentreMode(false)}
            title={t("shell.chatMode")}
            aria-label={t("shell.chatMode")}
            className={`${MOBILE_FULLSCREEN_BUTTON_CLASS} ${MOBILE_FULLSCREEN_BUTTON_IDLE_CLASS}`}
          >
            <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 16 16" fill="currentColor">
              <path d="M2 2a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2.586l1.707 1.707a1 1 0 0 0 1.414 0L9.414 14H14a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H2zm2 3h8v1H4V5zm0 3h6v1H4V8z"/>
            </svg>
          </button>
          <button
            type="button"
            data-testid="mobile-fullscreen-search"
            onClick={openFileSearch}
            title={t("shell.searchFiles")}
            aria-label={t("shell.searchFiles")}
            className={`${MOBILE_FULLSCREEN_BUTTON_CLASS} ${MOBILE_FULLSCREEN_BUTTON_IDLE_CLASS}`}
          >
            <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <circle cx="11" cy="11" r="8" /><line x1="21" y1="21" x2="16.65" y2="16.65" />
            </svg>
          </button>
          <button
            type="button"
            data-testid="mobile-fullscreen-chats"
            onClick={() => applySurface({ type: "toggle", surface: "right" })}
            title={t(chatListOpen ? "shell.hideChatList" : "shell.showChatList")}
            aria-label={t(chatListOpen ? "shell.hideChatList" : "shell.showChatList")}
            className={`${MOBILE_FULLSCREEN_BUTTON_CLASS} ${MOBILE_FULLSCREEN_BUTTON_IDLE_CLASS}`}
          >
            <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
            </svg>
          </button>
        </div>
      )}
      <CommandPalette open={commandPaletteOpen} onClose={() => setCommandPaletteOpen(false)} actions={commandActions} />
      {/* Host search is always available (zero-tab shell). Use the caller's
          VM/work-dir context for both the query and the result open identity. */}
      <FileSearchDialog
        open={fileSearchOpen}
        onClose={() => setFileSearchOpen(false)}
        onSelectFile={(path) => handlePreviewFile(path, undefined, fileSearchContext.vmName, fileSearchContext.workDir)}
        onSelectReference={handleTagNavigate}
        onSelectTag={handleTagSelect}
        vmName={fileSearchContext.vmName}
        workDir={fileSearchContext.workDir ?? undefined}
        openFiles={openFiles.map((key) => fileTabs[key]?.path ?? key)}
        recentOpened={recentOpened}
        modules={paletteModules}
        tabMeta={paletteTabMeta}
        onOpenModuleChat={(slug) => void openModuleManagerChat(slug)}
        onPrefetchModuleChat={prefetchModuleManagerChat}
        openingModuleChat={openingModuleManager}
        onCloseAll={handleCloseAllFiles}
        onCloseFile={handleCloseFileByPath}
        entryChatId={entryChatId}
        onSelectEntry={openEntryChat}
      />
    </div>
    </ErrorBoundary>
  );
}
