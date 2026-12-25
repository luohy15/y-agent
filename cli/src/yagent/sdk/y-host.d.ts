/**
 * Host contract surface available to UI artifacts via bare imports.
 * Specifiers are resolved at build time to CJS alias shims that read
 * `globalThis.__Y_HOST__` (decision D1). Contract version lives in
 * contract.json and is stamped onto each published version as min_host_version.
 *
 * MODULE SHAPE (pages/decision-2412-module-shape.md)
 * One artifact is ONE module defining up to three production surfaces:
 *
 *     export const panel = MyPanel;    // optional with detail — left sidebar (~280px)
 *     export const detail = MyDetail;  // optional — center / full-width view
 *     export const shell = MyShell;    // optional — persistent center column
 *
 * A bare `export default MyPanel` is the shorthand for a panel-only artifact.
 * At least one of panel or detail is required (host v33). Detail-only claims
 * open a centre tab from the rail; panel modules keep their sidebar entry.
 * A detail can also open from the panel header. There is no dedicated URL for
 * a detail view; it restores as a persisted tab like any other file tab.
 * `shell` is claimed in module.json (`"surfaces"`), not inferred from the
 * bundle, is held by at most one module at a time, and falls back to the host's
 * own view when unclaimed. No surface receives props.
 */

declare module "react" {
  export type ReactNode = any;
  export type FC<P = {}> = (props: P) => ReactNode;
  export function useState<S>(initial: S | (() => S)): [S, (v: S | ((prev: S) => S)) => void];
  export function useEffect(effect: () => void | (() => void), deps?: readonly unknown[]): void;
  export function useMemo<T>(factory: () => T, deps: readonly unknown[]): T;
  export function useCallback<T extends (...args: any[]) => any>(fn: T, deps: readonly unknown[]): T;
  export function useRef<T>(initial: T): { current: T };
  export function useContext<T>(context: { Provider: any; Consumer: any; _currentValue?: T }): T;
  export function createContext<T>(defaultValue: T): {
    Provider: any;
    Consumer: any;
    _currentValue?: T;
  };
  export function createElement(type: any, props?: any, ...children: any[]): any;
  export function Fragment(props: { children?: any }): any;
  const React: {
    useState: typeof useState;
    useEffect: typeof useEffect;
    useMemo: typeof useMemo;
    useCallback: typeof useCallback;
    useRef: typeof useRef;
    useContext: typeof useContext;
    createContext: typeof createContext;
    createElement: typeof createElement;
    Fragment: typeof Fragment;
  };
  export default React;
}

declare module "react/jsx-runtime" {
  export const jsx: any;
  export const jsxs: any;
  export const Fragment: any;
}

declare namespace JSX {
  interface IntrinsicElements {
    [elemName: string]: any;
  }
  interface Element {
    [key: string]: any;
  }
}

declare module "react-dom" {
  export function createPortal(children: any, container: Element): any;
  const ReactDOM: { createPortal: typeof createPortal };
  export default ReactDOM;
}

declare module "react-dom/client" {
  export function createRoot(container: Element): { render: (node: any) => void; unmount: () => void };
}

declare module "swr" {
  export type Key = string | readonly unknown[] | null | undefined | false;
  export type Fetcher<Data> = (...args: any[]) => Data | Promise<Data>;
  export interface SWRResponse<Data = any, Error = any> {
    data: Data | undefined;
    error: Error | undefined;
    isLoading: boolean;
    isValidating: boolean;
    mutate: (data?: Data | Promise<Data> | ((current?: Data) => Data | undefined), opts?: any) => Promise<Data | undefined>;
  }
  export default function useSWR<Data = any, Error = any>(
    key: Key,
    fetcher?: Fetcher<Data>,
    config?: any,
  ): SWRResponse<Data, Error>;
  export function useSWRConfig(): {
    cache: { keys(): IterableIterator<string>; get(key: string): any; set(key: string, value: any): void; delete(key: string): void };
    mutate: (matcher: any, data?: any, opts?: any) => Promise<any>;
  };
  export const mutate: (matcher: any, data?: any, opts?: any) => Promise<any>;
}

// Contract v4 subpath external — same host-instance guarantee as top-level `swr`.
declare module "swr/infinite" {
  import type { Key, Fetcher, SWRResponse } from "swr";
  export type SWRInfiniteKeyLoader = (index: number, previousPageData: any) => Key;
  export interface SWRInfiniteResponse<Data = any, Error = any> extends SWRResponse<Data[], Error> {
    size: number;
    setSize: (size: number | ((size: number) => number)) => Promise<Data[] | undefined>;
  }
  export default function useSWRInfinite<Data = any, Error = any>(
    getKey: SWRInfiniteKeyLoader,
    fetcher?: Fetcher<Data>,
    config?: any,
  ): SWRInfiniteResponse<Data, Error>;
  export function infinite<Data = any, Error = any>(
    getKey: SWRInfiniteKeyLoader,
    fetcher?: Fetcher<Data>,
    config?: any,
  ): SWRInfiniteResponse<Data, Error>;
  export function unstable_serialize(getKey: SWRInfiniteKeyLoader): string;
}

declare module "recharts" {
  export const LineChart: any;
  export const BarChart: any;
  export const ComposedChart: any;
  export const PieChart: any;
  export const AreaChart: any;
  export const RadarChart: any;
  export const RadialBarChart: any;
  export const ScatterChart: any;
  export const Line: any;
  export const Bar: any;
  export const Area: any;
  export const Pie: any;
  export const Cell: any;
  export const XAxis: any;
  export const YAxis: any;
  export const ZAxis: any;
  export const CartesianGrid: any;
  export const Tooltip: any;
  export const Legend: any;
  export const ResponsiveContainer: any;
  export const ReferenceLine: any;
  export const ReferenceArea: any;
  export const Brush: any;
  export const LabelList: any;
  export const Label: any;
}

// Contract v5 external (R3): already eager in the host main chunk today, so
// a module reusing it costs the main chunk 0 bytes.
declare module "react-markdown" {
  export function defaultUrlTransform(value: string): string;
  const ReactMarkdown: (props: {
    children?: string;
    remarkPlugins?: unknown[];
    rehypePlugins?: unknown[];
    urlTransform?: (value: string) => string;
    components?: Record<string, unknown>;
    [key: string]: unknown;
  }) => any;
  export default ReactMarkdown;
}

// Contract v5 external (R3). See react-markdown above for the rationale.
declare module "remark-gfm" {
  const remarkGfm: (options?: unknown) => undefined;
  export default remarkGfm;
}

declare module "lightweight-charts" {
  export const AreaSeries: any;
  export enum ColorType {
    Solid = "solid",
    VerticalGradient = "gradient",
  }
  export function createChart(container: HTMLElement, options?: any): IChartApi;
  export function createSeriesMarkers<T = Time>(
    series: ISeriesApi<any>,
    markers?: SeriesMarker<T>[],
  ): ISeriesMarkersPluginApi<T>;

  export interface IChartApi {
    addSeries<T = unknown>(definition: any, options?: any): ISeriesApi<T>;
    applyOptions(options: any): void;
    timeScale(): { fitContent(): void; [key: string]: any };
    remove(): void;
  }
  export interface ISeriesApi<T = unknown> {
    setData(data: any[]): void;
    [key: string]: any;
  }
  export interface ISeriesMarkersPluginApi<T = Time> {
    setMarkers(markers: SeriesMarker<T>[]): void;
  }
  export interface SeriesMarker<T = Time> {
    time: T;
    position: "aboveBar" | "belowBar" | "inBar";
    color: string;
    shape: "arrowUp" | "arrowDown" | "circle" | "square";
    text?: string;
  }
  export type Time = number | { year: number; month: number; day: number } | string;
  export type UTCTimestamp = number & { readonly __brand: "UTCTimestamp" };
}

/**
 * `@y/host` surface — must match the runtime `hostSdk` object published by
 * the web host (`web/src/host/sdk.ts`). Names that are not on that object
 * typecheck cleanly here but throw at runtime when the shim reads the
 * registry. Do not invent helpers; add them to the host first.
 */
declare module "@y/host" {
  /** Contract version of the running host. Artifacts with a higher min_host_version refuse to mount. */
  export const HOST_CONTRACT_VERSION: number;

  // api.ts
  /** API base path used by the host (e.g. "/api"). */
  export const API: string;
  /** Authenticated fetch that attaches the session token. */
  export function authFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response>;
  /** JSON-decoding fetcher for useSWR. */
  export function jsonFetcher<T = any>(url: string): Promise<T>;
  /** Raw session token, e.g. to build an EventSource URL or check logged-in state. */
  export function getToken(): string | null;

  // ListStates.tsx — prop shapes mirror web/src/components/ListStates.tsx.
  // `className` replaces the default "p-2" padding on all three.
  export function ListLoading(props?: { className?: string }): any;
  /** Renders "Error: <message>" from a thrown value; an AbortError renders nothing. */
  export function ListError(props?: { error?: unknown; className?: string }): any;
  /** Renders "No <label> found" — `label` is the noun, e.g. "transactions". */
  export function ListEmpty(props: { label: string; className?: string }): any;

  // theme.ts — resolved colors for libraries that cannot take a CSS var (e.g. recharts)
  export interface ThemeColors {
    base03: string;
    base02: string;
    base01: string;
    base0: string;
    base1: string;
    blue: string;
    red: string;
    green: string;
    yellow: string;
    cyan: string;
    magenta: string;
    violet: string;
    orange: string;
  }
  export function useThemeColors(): ThemeColors;
  export function readThemeColors(): ThemeColors;

  // hooks/useUserPreference.ts (contract v35, todo 4489) — one synced
  // `user_preference` row per key: debounced PUT with conflict retry, offline
  // and page-hide flush. `serverValue` is the last known server copy;
  // `loaded` turns true after the first GET settles either way.
  export type SyncStatus = "idle" | "loading" | "syncing" | "synced" | "error" | "offline";
  export interface UseUserPreferenceOptions {
    enabled: boolean;
    debounceMs?: number;
  }
  export interface UseUserPreferenceResult<T> {
    serverValue: T | null;
    loaded: boolean;
    status: SyncStatus;
    setValue: (value: T | null) => void;
    /** Force a pending write now. Resolves true when the value reached the server. */
    flush: () => Promise<boolean>;
  }
  export function useUserPreference<T>(key: string, options: UseUserPreferenceOptions): UseUserPreferenceResult<T>;

  // i18n (contract v36, todo 4653) — the host-owned catalog runtime. A module
  // calls `useI18n()` and renders every string through `t`; it must not ship
  // its own catalogs. Fallback chain: `zhs` -> `en` -> key (a key missing from
  // both is recorded once by the host). `translate` / `normalizeLanguage` are
  // the pure halves for code that renders outside a hook.
  /** Closed language set. `zh` is accepted on read as a legacy alias of `zhs`. */
  export type Language = "en" | "zhs";
  export const LANGUAGES: readonly Language[];
  export const DEFAULT_LANGUAGE: Language;
  export interface TranslateParams {
    [name: string]: string | number;
  }
  export type TFunction = (key: string, params?: TranslateParams, fallback?: string) => string;
  export interface I18n {
    language: Language;
    /** Switch instantly in-app, then persist the account preference. */
    setLanguage: (language: Language) => void;
    t: TFunction;
  }
  export function useI18n(): I18n;
  /** Provider the host mounts once; modules never mount their own. */
  export function LanguageProvider(props: { children?: any }): any;
  /** Pure translator; `fallback` is used when the key is absent from both catalogs. */
  export function translate(
    language: Language | string | null | undefined,
    key: string,
    params?: TranslateParams,
    fallback?: string,
  ): string;
  /** Missing / invalid / legacy (`zh`) values resolve to the closed set. */
  export function normalizeLanguage(value: unknown): Language;

  // i18n date/time (contract v37, todo 4653) — the only host date formatter.
  export type DateValue = Date | number | string;
  export interface DateFormatOptions {
    /** `full` keeps the year; `short` is month/day only. Default `full`. */
    style?: "full" | "short";
    /** Include seconds in a time value. Default `false`. */
    seconds?: boolean;
    /** IANA zone; omit to use the viewer's local time. */
    timeZone?: string;
  }
  /** `en`: 12/07/2026; `zhs`: 2026年12月7日. Returns "" for an absent/invalid value. */
  export function formatDate(value: DateValue | null | undefined, language: Language, options?: DateFormatOptions): string;
  /** 24-hour clock time; pass `{ seconds: true }` for HH:MM:SS. */
  export function formatTime(value: DateValue | null | undefined, language: Language, options?: DateFormatOptions): string;
  /** Date and time separated by a space, localized in the same call. */
  export function formatDateTime(value: DateValue | null | undefined, language: Language, options?: DateFormatOptions): string;

  // badges.tsx
  export const TRACE_BADGE: string;
  export const CHAT_BADGE: string;
  export function topicBadgeClass(topic: string): string;
  export function statusBadgeClass(status: string): string;
  /** Localized todo status label (contract v36); unknown tokens stay as-is. */
  export function statusLabel(status: string, language?: Language): string;
  export function priorityColorClass(priority: string): string;
  /** Localized todo priority label; unknown tokens stay as-is. */
  export function priorityLabel(priority: string, language?: Language): string;
  export function actionBadgeClass(action: string): string;
  /** Localized todo history action label; unknown tokens stay as-is. */
  export function actionLabel(action: string, language?: Language): string;
  /** Localized closed role name (manager / leader), empty for other values. */
  export function roleLabel(role: string, language?: Language): string;
  export function getTopicColor(topic: string): { bg: string; text: string };
  export function getTopicChartColors(topic: string): { fill: string; stroke: string };
  /** Strip a leading `[trace:<id> ...]` / `[from:... to_chat:...]` / `[routine:<name>]` prefix from message content. */
  export function stripTracePrefix(content: string): string;

  // navigation.ts — push history + popstate (artifacts cannot import react-router)
  export function navigateTo(path: string): void;

  // intents.ts — host->artifact focus channel (contract v3). The store is
  // retained: a late-mounting subscriber still gets the latest intent set for
  // its slug before it mounted.
  /** Read + subscribe to the latest focus intent the host set for `slug`. */
  export function useArtifactIntent<T = unknown>(slug: string): T | null;
  /** Ask the host to open this artifact's detail surface as a tab. */
  export function openArtifactDetail(slug: string): void;

  // panelLocation.ts (contract v6) — which sidebar this `panel` surface is
  // mounted in. Always "left" outside a "panel" surface (detail/shell do not
  // provide it) and for older/unspecified host call sites.
  /** Which sidebar this `panel` surface is mounted in: "left" or "right". */
  export function usePanelLocation(): "left" | "right";

  // detailContext.ts (contract v8) — host-provided per-detail-mount context.
  // Null outside a detail surface or when the host did not pass detailContext.
  /** Read the host-only context for this detail mount (generic; shape is host-defined). */
  export function useDetailContext<T = unknown>(): T | null;

  // readerLayout.ts (contract v39, todo 4689) — whether the desktop "Maximize
  // center" reading layout is active. Use it to bound a full-width chat chrome
  // (footer / composer) to the host's shared `.y-reading-column` measure, so the
  // expanded chat reads in the same centred column as the markdown reader.
  // No provider (public /t/ and /n/, sidebar mounts, compact) reads as
  // `expanded: false`, which keeps the pre-existing compact layout.
  export interface ReaderLayout {
    expanded: boolean;
  }
  export function useReaderLayout(): ReaderLayout;

  // tabRefresh.ts (contract v18; extended to `panel` surfaces at v19, todo
  // 3680) — refresh is generic host logic. Every module detail tab gets the
  // control unconditionally, and a left-sidebar panel gets it wherever the
  // host renders a host refresh row above it: the host revalidates every SWR
  // key the mount subscribes to, then remounts its subtree. A module
  // registers nothing and cannot opt out. A refresh discards in-component
  // state for that mount (drafts, scroll, transient expand state), through
  // the remount and also through a revalidation whose fresh payload makes the
  // surface swap the editor out; persisted state (localStorage,
  // user_preference, module-level stores) and every other tab/panel survive.
  /** Report an unsaved draft in this detail or panel surface. While this is
   * true the host confirms before it starts a refresh at all, and cancelling
   * leaves both the revalidation and the remount unstarted. Not a capability
   * gate — refresh works without it. No-op outside a detail/panel surface, or
   * where the host renders no refresh chrome for this mount. */
  export function useTabDirty(dirty: boolean): void;

  // Superseded v17 registration channel, kept as a documented no-op while v17
  // module versions are still rollback-reachable. Do not call it in new code.
  /** @deprecated No-op since contract v18. The host owns tab refresh
   * generically; use `useTabDirty` to guard a draft. */
  export function useTabRefresh(
    handler: (() => void | PromiseLike<unknown>) | null,
    options?: { title?: string },
  ): void;

  // commands.ts — artifact->host named command channel (contract v4). An
  // unregistered name is a silent no-op. Registration is host-internal and
  // not exported here (same partition as setArtifactIntent).
  /**
   * Ask the host to run a named command. Known names include:
   * `todo.open`, `todo.openTrace`, `chat.open`, `chat.setTraceFilter`,
   * `file.open`, `file.reveal` (`{ path, location?, workDir? }`, contract v44;
   * `location` defaults to `left`, and `right` retargets the right Files
   * context to `workDir` before switching and opening the right Files panel),
   * `link.open` (`{ activityId, contentKey? }`),
   * `calendar.focusDate` (`{ date }`), `trace.clearRoute` (replace `/trace/:id`),
   * `module.openView` (`{ slug }`, contract v24). `module.openView` opens that
   * module's full view from the caller's module list. It does not change the
   * URL, and it is not a link: middle-click, open-in-new-tab, and browser
   * Back/Forward are unsupported. An unknown slug is a no-op. A disabled,
   * unpublished, or UI-less row opens `ui:module` and latches `openView` on
   * the `module` intent (`{ moduleId, slug, reason, explanation, nonce }`)
   * without enabling or publishing.
   * `module.openRecord` (`{ slug, type, id }`, contract v25) opens
   * `ui:<slug>` when that slug is in the current catalog, enabled, and has a
   * detail UI, and `type` / `id` are non-empty and bounded. It needs no tag
   * carrier declaration and no title. It latches in-memory `openRecord`
   * (`{ type, id, nonce }`) on that slug; the receiving module validates the
   * type and fetches the record itself. An unknown, disabled, or
   * detail-less slug is a no-op. `module.openView` is unchanged.
   * `module.openManagerChat` (`{ slug }`, contract v48; `{ tag }` added in
   * contract v49, todo 5051) ensures that module/tag's persistent Manager chat
   * and opens it; a non-object payload or an empty/non-string slug/tag is a
   * no-op, and a failed ensure stays silent. See docs/prd/module-system.md.
   */
  export function runHostCommand(name: string, payload?: unknown): void;

  // optimisticMutate.ts — shared optimistic list patcher (contract v4).
  // `swr` must come from `useSWRConfig()`, never the top-level `swr` mutate.
  export type CacheKeyMatcher = string | RegExp | ((key: string) => boolean);
  export interface SWRCacheHandle {
    cache: { keys(): IterableIterator<string>; get(key: string): any; set(key: string, value: any): void; delete(key: string): void };
    mutate: (matcher: any, data?: any, opts?: any) => Promise<any>;
  }
  export function optimisticListMutate<T>(
    swr: SWRCacheHandle,
    matcher: CacheKeyMatcher,
    idKey: keyof T,
    id: string,
    patch: Partial<T>,
    request: () => Promise<unknown>,
  ): Promise<void>;

  // @pierre/diffs / ImageLightbox.tsx (contract v5, R2) — host-owned megabyte
  // leaves (@pierre/diffs, react-zoom-pan-pinch) reached through @y/host rather
  // than bundled. Contract v43 removed the inline chart leaf (mermaid /
  // vega-lite / sanitized-svg renderer).
  export function PatchDiff(props: { patch: string; options?: Record<string, unknown> }): any;
  export function ImageLightbox(props: {
    images: string[];
    index: number;
    onClose: () => void;
    onNext: () => void;
    onPrev: () => void;
    prefetchNeighbors?: boolean;
  }): any;

  // ChatImage.tsx (contract v15, todo 3612) — visibility-gated chat image
  // scope, markdown leaf, and attachment gallery. Host fallback/share/snapshot
  // and the chat module bubbles share this physical copy. Consumers MUST wrap
  // ChatImage / ChatMessageImages in ChatImageScope and MUST remount the
  // scope with `key={scopeId}` when conversation/share identity changes;
  // changing `scopeId` in place does not re-arm already-mounted slots.
  // Without a scope, ChatImage returns null and ChatMessageImages never loads.
  export type ChatImageScopeMode = "visible" | "export";
  export function ChatImageScope(props: {
    scopeId: string;
    root?: HTMLElement | null;
    rootRef?: { current: HTMLElement | null };
    mode?: ChatImageScopeMode;
    // Omit to keep the legacy token gate. false denies local attachments
    // even when a token is present.
    allowLocalAttachments?: boolean;
    children?: any;
  }): any;
  export function ChatImage(props: {
    src?: string;
    alt?: string;
    width?: string | number;
    height?: string | number;
    className?: string;
    title?: string;
  }): any;
  export function ChatMessageImages(props: { images?: string[] }): any;
  // Contract v32: click-to-download file chips; inert without a scope/token
  // or when allowLocalAttachments is false. No fetch on render or export.
  export function ChatMessageFiles(props: { files?: string[] }): any;

  // CodeEditor.tsx (contract v7, todo 3068 H3) — host-owned CodeMirror leaf.
  // Language grammars stay host-lazy via codeEditorLangs.ts; modules only pass
  // the file path / value / save callbacks across the boundary. `insertRequest`
  // (contract v46, todo 4930) replaces the current selection with `text` (or
  // inserts at the cursor for an empty selection), places the cursor after the
  // text, focuses and scrolls it into view; each new `id` runs once, including
  // when the lazy editor mounts after the request was set.
  export function CodeEditor(props: {
    value: string;
    onChange: (value: string) => void;
    filePath: string;
    onSave?: (filePath: string) => void;
    readOnly?: boolean;
    className?: string;
    initialLine?: number;
    onInitialLineApplied?: () => void;
    insertRequest?: { id: number; text: string };
  }): any;

  // TagsEditor.tsx (contract v12, todo 3285 S1) — shared chip editor. Todo
  // detail and the note surface both pass `suggestions` with
  // `allowNew={false}` (canonical tags only). Omit `suggestions` to keep a
  // free-text chip field with no list.
  export interface TagsEditorProps {
    value: string[];
    onChange: (next: string[]) => void;
    suggestions?: readonly string[];
    allowNew?: boolean;
  }
  export function TagsEditor(props: TagsEditorProps): any;

  // HtmlPreview.tsx (contract v13, todo 3406) — host-owned sandboxed HTML
  // document preview leaf shared by the File module's in-app preview and the
  // public shared-note HTML viewer. Owns preparation, sandbox flags, and
  // srcDoc; always `sandbox="allow-scripts"`, never `allow-same-origin`.
  export interface HtmlPreviewProps {
    source: string;
    title: string;
    className?: string;
    keyboardBridge?: boolean;
  }
  export function HtmlPreview(props: HtmlPreviewProps): any;

  // shell/MarkdownPreview.tsx (contract v21, todo 3708 A1) — host-owned markdown
  // leaf shared by FileViewer, public notes, and the entity module.
  // Front matter, TOC, highlighting and local-file link handling stay in the
  // host; a module passes content and optional open/external-link callbacks.
  export interface MarkdownPreviewProps {
    content: string;
    currentFilePath?: string;
    onOpenFile?: (path: string, line?: number) => void;
    onExternalLinkClick?: (url: string) => void;
  }
  export function MarkdownPreview(props: MarkdownPreviewProps): any;

  // shell/MarkdownMermaidBlock.tsx (contract v50, todo 5070) — shared renderer
  // for `mermaid` flowchart/graph fences. A module's `pre` renderer passes the
  // react-markdown children and its existing code-block fallback; every other
  // block, and any parse/render failure, returns that fallback unchanged.
  export interface MarkdownMermaidBlockProps {
    children?: any;
    fallback?: any;
  }
  export function MarkdownMermaidBlock(props: MarkdownMermaidBlockProps): any;

  // shell/MarkdownPathLink.tsx (contract v40, todo 4719; chat branch v41,
  // todo 4730; entity branch v47, todo 5011) — the one shared in-app file-path,
  // chat-id and entity-reference leaf. Inline-code and Markdown-link paths
  // render through it in the chat bubble and the markdown preview; resolution
  // and the open action stay caller-supplied, so a module can add existence
  // validation without its own copy of the click/keyboard/hover/copy behavior.
  // A chat id reaches it as `chatId`, as a `chat://<id>` href, or from the
  // inline code's own text: when the remark marker never arrives the leaf
  // re-derives the id with the plugin's rule, so `chatId: undefined` means
  // "not marked" and `chatId: null` means the caller forbids it (link text, a
  // surface without chat access). It becomes clickable only when both
  // `onOpenChat` and `verifyChat` are present and the verification passes.
  // Entity references (`<entity_type>://<id>`, `entityType`/`entityId`) use
  // `onOpenEntity`/`verifyEntity` the same way; when both are absent (public
  // share, read-only snapshot, fallback) the leaf renders an inert chip and
  // sends no existence request. A rejected target stays plain text. A
  // leaf-rendered anchor also marks its own children as link text, so an inline
  // code inside it stays plain.
  export type MarkdownPathResolver = (
    raw?: string | null,
    options?: { allowRelative?: boolean },
  ) => LocalFileReference | null;
  export type MarkdownPathVerifier = (target: LocalFileReference) => boolean | Promise<boolean>;
  export type MarkdownChatVerifier = (chatId: string) => boolean | Promise<boolean>;
  export type MarkdownEntityVerifier = (entityType: string, id: string) => boolean | Promise<boolean>;
  export interface MarkdownEntityOpenOptions {
    title?: string;
    newTab?: boolean;
  }
  export type MarkdownEntityOpener = (
    entityType: string,
    id: string,
    options?: MarkdownEntityOpenOptions,
  ) => void;
  export function markdownPathTargetLabel(target: LocalFileReference): string;
  export interface EntityReference {
    entityType: string;
    id: string;
  }
  export interface EntityReferencePart {
    text: string;
    entityType?: string;
    id?: string;
  }
  export interface EntityContentPart {
    text?: string;
    entityType?: string;
    id?: string;
    label?: string;
  }
  export type HostEntityType =
    | "todo"
    | "chat"
    | "note"
    | "calendar_event"
    | "link"
    | "entity"
    | "reminder"
    | "routine"
    | "email"
    | "rss_feed";
  /** Wrap a Markdown `pre` renderer's children so fenced blocks are never
   * scanned for paths (works even when a fence has no language class). */
  export function MarkdownFencedBlock(props: { children?: any }): any;
  export interface MarkdownPathCodeProps {
    raw: string;
    className?: string;
    resolver?: MarkdownPathResolver;
    open?: (target: LocalFileReference) => void;
    verify?: MarkdownPathVerifier;
    /** Recognised chat id; `null` = do not derive one here (todo 4730). */
    chatId?: string | null;
    onOpenChat?: (chatId: string) => void;
    verifyChat?: MarkdownChatVerifier;
    /** Entity reference marker (todo 5011). */
    entityType?: string | null;
    entityId?: string | null;
    onOpenEntity?: MarkdownEntityOpener;
    verifyEntity?: MarkdownEntityVerifier;
    copyable?: boolean;
    children?: any;
    rest?: Record<string, unknown>;
  }
  export function MarkdownPathCode(props: MarkdownPathCodeProps): any;
  export interface MarkdownPathAnchorProps {
    href?: string;
    resolver?: MarkdownPathResolver;
    open?: (target: LocalFileReference) => void;
    verify?: MarkdownPathVerifier;
    onOpenChat?: (chatId: string) => void;
    verifyChat?: MarkdownChatVerifier;
    onOpenEntity?: MarkdownEntityOpener;
    verifyEntity?: MarkdownEntityVerifier;
    children?: any;
    [key: string]: unknown;
  }
  export function MarkdownPathAnchor(props: MarkdownPathAnchorProps): any;
  export interface EntityReferenceChipProps {
    entityType: string;
    id: string;
    children?: any;
    verifyEntity?: MarkdownEntityVerifier;
    onOpenEntity?: MarkdownEntityOpener;
    rejected?: any;
  }
  export function EntityReferenceChip(props: EntityReferenceChipProps): any;

  // shell/FrontMatterCard.tsx (contract v28, todo 3884) — presentational
  // front-matter card. `tags` replaces the read-only chips. `forceTagsBlock`
  // keeps the tags area when a caller has an editor but no tag values yet.
  export const MARKDOWN_ARTICLE_TABLE_CLASSES: string;
  export interface FrontMatterCardProps {
    data: Record<string, unknown>;
    tags?: any;
    forceTagsBlock?: boolean;
  }
  export function FrontMatterCard(props: FrontMatterCardProps): any;

  // shell/MarkdownBodyPreview.tsx (contract v29, todo 3892) — shared body
  // column and the three responsive TOC surfaces. Callers pass rendered
  // children, a metadata slot, collected headings and article classes.
  export interface MarkdownBodyHeading {
    text: string;
    id: string;
    level: number;
  }
  export interface MarkdownBodyPreviewProps {
    children?: any;
    metadata?: any;
    headings: MarkdownBodyHeading[];
    articleClassName: string;
    rootClassName?: string;
    articleRef?: { current: HTMLElement | null };
    tocItemClassName?: (level: number) => string;
  }
  export function MarkdownBodyPreview(props: MarkdownBodyPreviewProps): any;

  // chat/ChatMessagePresentation.tsx (contract v29, todo 3892) — shared
  // message chrome. Callbacks are optional; public adapters omit them.
  export type ChatMessageRole = "user" | "assistant" | "tool_pending" | "tool_result" | "tool_denied" | "system";
  export interface PresentedContentState {
    status: "loading" | "loaded" | "error";
    content?: string;
    error?: string;
  }
  export type LoadPresentedContent = (toolCallId: string) => void;
  export type GetPresentedContent = (toolCallId: string) => PresentedContentState | undefined;
  /** One stored take a message produced (contract v35, todo 4489). */
  export interface PresentedVoiceTake {
    take_id: string;
    duration_ms: number;
  }
  /** Legacy single `take_id`/`duration_ms` or the multi-take `takes` list. */
  export interface PresentedVoice {
    take_id?: string;
    duration_ms?: number;
    takes?: PresentedVoiceTake[];
  }
  export interface ChatMessagePresentationProps {
    role: ChatMessageRole;
    content: string;
    toolName?: string;
    arguments?: Record<string, unknown>;
    timestamp?: string;
    images?: string[];
    files?: string[];
    voice?: PresentedVoice;
    links?: Array<string | { url: string; title?: string; snippet?: string; last_updated?: string }>;
    dimmed?: boolean;
    toolCallId?: string;
    contentTruncated?: boolean;
    contentLength?: number;
    onLoadFullContent?: LoadPresentedContent;
    getFullContent?: GetPresentedContent;
    onOpenFile?: (path: string, line?: number) => void;
    onShowSources?: (links: Array<string | { url: string; title?: string }>) => void;
    onSelectChat?: (chatId: string) => void;
    onSelectTrace?: (traceId: string) => void;
    resolveFileReference?: (href?: string | null, options?: { allowRelative?: boolean }) => { path: string; line?: number } | null;
    /** Chat-id existence check for rendered `chat://<id>` references; absent
     * means no chat-id linkification (contract v41, todo 4730). */
    verifyChat?: MarkdownChatVerifier;
    /** Entity-reference capability (contract v47, todo 5011). Absent both =
     * inert chips with no existence request (public/read-only views). */
    verifyEntity?: MarkdownEntityVerifier;
    onOpenEntity?: MarkdownEntityOpener;
    /** Extra entity type codes (module carriers) recognized in prose/code. */
    entityTypes?: readonly string[];
    /** Play-control capability for `voice`; absent = text only. */
    voiceControl?: (voice: PresentedVoice) => any;
  }
  export function ChatMessagePresentation(props: ChatMessagePresentationProps): any;

  // chat/ChatTurnList.tsx (contract v30, todo 3892) — shared turn list.
  export interface ChatTurnMessage {
    role: ChatMessageRole;
    content: string;
    toolName?: string;
    arguments?: Record<string, unknown>;
    toolCallId?: string;
    timestamp?: string;
    images?: string[];
    files?: string[];
    voice?: PresentedVoice;
    links?: ChatMessagePresentationProps["links"];
    contentTruncated?: boolean;
    contentLength?: number;
  }
  export interface ChatTurnListProps {
    messages: ChatTurnMessage[];
    scopeId: string;
    running?: boolean;
    centered?: boolean;
    inline?: boolean;
    allowLocalAttachments?: boolean;
    showProgress?: boolean;
    scrollContainerRef?: { current: HTMLDivElement | null };
    selectMode?: boolean;
    selectedIndices?: Set<number>;
    onToggleSelect?: (index: number) => void;
    resolveFileReference?: ChatMessagePresentationProps["resolveFileReference"];
    onOpenFile?: (path: string, line?: number) => void;
    onShowSources?: (links: Array<string | { url: string; title?: string; snippet?: string; last_updated?: string }>, messageIndex?: number) => void;
    onSelectChat?: (chatId: string) => void;
    onSelectTrace?: (traceId: string) => void;
    onLoadFullContent?: LoadPresentedContent;
    getFullContent?: GetPresentedContent;
    /** Chat-id existence check forwarded to every bubble (contract v41). */
    verifyChat?: ChatMessagePresentationProps["verifyChat"];
    /** Entity-reference capability forwarded to every bubble (contract v47). */
    verifyEntity?: ChatMessagePresentationProps["verifyEntity"];
    onOpenEntity?: ChatMessagePresentationProps["onOpenEntity"];
    entityTypes?: ChatMessagePresentationProps["entityTypes"];
    /** Play-control capability for `message.voice`; absent = text only. */
    voiceControl?: (voice: PresentedVoice) => any;
  }
  export function ChatTurnList(props: ChatTurnListProps): any;

  // panelCatalog artifactIcon (contract v31, todo 4076). Registry key or
  // normalized module SVG, rendered the same way as the activity bar.
  export function ModuleIcon(props: { icon?: string | null }): any;

  // resolvedRange.ts / ResolvedRangeLabel.tsx (contract v14, todo 3580) —
  // host-owned inclusive date/instant range formatter and presentational
  // label. Calendar `from_date`/`to_date` are YYYY-MM-DD and are never
  // reinterpreted into another zone. `zone` is an optional visible suffix;
  // bot usage omits it (tooltip-only via `zoneTitle`).
  export interface ResolvedDateRange {
    input?: string | null;
    recognized?: boolean;
    from_date?: string | null;
    to_date?: string | null;
  }
  export interface ResolvedInstantRange {
    recognized?: boolean;
    input?: string | null;
    start?: string | Date | number | null;
    end?: string | Date | number | null;
  }
  export interface FormatResolvedRangeOptions {
    zone?: string | null;
    zoneTitle?: string | null;
    locale?: string;
  }
  export interface FormattedResolvedRange {
    text: string;
    title: string;
  }
  export function formatResolvedDateRange(
    range: ResolvedDateRange | null | undefined,
    options?: FormatResolvedRangeOptions,
  ): FormattedResolvedRange | null;
  export function formatResolvedInstantRange(
    range: ResolvedInstantRange | null | undefined,
    options?: FormatResolvedRangeOptions,
  ): FormattedResolvedRange | null;
  export interface ResolvedRangeLabelProps extends FormatResolvedRangeOptions {
    range?: ResolvedDateRange | null;
    instantRange?: ResolvedInstantRange | null;
    className?: string;
  }
  export function ResolvedRangeLabel(props: ResolvedRangeLabelProps): any;

  // TraceView.tsx (contract v10, todo 3179 H1) — host-owned authenticated todo
  // detail / public-trace leaf. One physical implementation; modules mount it
  // rather than copying waterfall / share / todo-detail code.
  export interface TraceChat {
    chat_id: string;
    title: string;
    topic: string;
    skill?: string;
    backend?: string;
    bot_name?: string;
    segments: Array<{ start_unix: number; end_unix: number }>;
    messages?: unknown[];
  }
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
  }
  export interface TodoInfo {
    todo_id: string;
    name: string;
    status: string;
    desc?: string;
    tags?: string[];
    priority?: string;
    due_date?: string;
    progress?: string;
    completed_at?: string;
    handle_chat?: string | null;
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
  }
  export interface TraceLink {
    link_id: string;
    base_url: string;
    title?: string;
    download_status?: string | null;
    activity_id?: string;
  }
  export interface TraceNote {
    note_id: string;
    content_key: string;
    front_matter?: Record<string, any> | null;
    created_at?: string;
    share_id?: string;
    has_password?: boolean;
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
  export interface TraceViewProps {
    isLoggedIn: boolean;
    selectedTraceId: string | null;
    defaultWorkDir?: string;
    onSelectChat?: (chatId: string) => void;
    onPreviewLink?: (activityId: string) => void;
    onSelectCalendarEvent?: (startTime: string) => void;
    onOpenFile?: (path: string) => void;
    onTraceTodoDirtyChange?: (dirty: boolean) => void;
    injectedData?: TraceChatsResponse | null;
    onOpenNote?: (note: TraceNote) => void;
    onBack?: () => void;
    requireTodo?: boolean;
    /** Latched once per selectedTraceId while unavailable; treat as idempotent. */
    onUnavailable?: () => void;
  }
  export function TraceView(props: TraceViewProps): any;

  // sanitizeEmailHtml.ts (contract v11, todo 3270 A3) — host-owned DOMPurify
  // leaf for untrusted email HTML. Config is whole-document parsing plus the
  // forbidden-tag list; the module keeps the shadow-root / forced-light wrapper.
  export function sanitizeEmailHtml(html: string): string;

  // handoffMarker.ts (contract v38, todo 4673) — display-only split of a stored
  // user message's `[context-handoff-reminder]` head (marker line, blank line,
  // then the body) and its `[context-handoff-turn]` dispatch line. `markers`
  // render as a tip, `cleanContent` is the user's own text; the stored message
  // and the model-facing prompt are untouched. A message that does not match
  // that shape returns no markers and the content unchanged.
  export interface HandoffMarker {
    kind: "reminder" | "turn";
    /** Everything after the marker token on the stored line, verbatim. */
    detail: string;
  }
  export interface HandoffSplit {
    markers: HandoffMarker[];
    cleanContent: string;
  }
  export const HANDOFF_MARKER_TOKENS: {
    readonly reminder: "[context-handoff-reminder]";
    readonly turn: "[context-handoff-turn]";
  };
  export function splitHandoffMarkers(content: string): HandoffSplit;

  // remarkStripComments.ts / localFileLinks.ts / citationDomain.ts /
  // citationLinks.ts (contract v5, R2) — markdown rendering helpers shared
  // with HostMessageView.
  /** Remark plugin: drop standalone/inline HTML-comment mdast nodes. */
  export function remarkStripComments(): (tree: unknown) => void;
  export interface LocalFileReference {
    path: string;
    line?: number;
    column?: number;
  }
  export function parseLocalFileReference(
    href?: string | null,
    options?: { allowRelative?: boolean },
  ): LocalFileReference | null;
  export function isFileLikePath(path: string): boolean;
  export function isRelativeLocalHref(href: string): boolean;
  export function isAbsoluteHttpHref(href: string): boolean;
  /** Resolve a relative link against its document. The href is percent-decoded
   * first; a malformed escape, URL scheme, query, control character, decoded
   * absolute path, or a `..` that would climb above the base's root is
   * rejected with null (path traversal, todo 4719). An absolute base anchors
   * at the filesystem root, so workspace containment remains the verifier's
   * job. */
  export function resolveRelativeFilePath(baseFilePath: string, href: string): string | null;
  export type NormalizedCitationLink = {
    url: string;
    title?: string;
    snippet?: string;
    last_updated?: string;
  };
  export function normalizeLinks(links?: unknown[]): NormalizedCitationLink[];
  export function citationDomain(url: string): string;
  export function citationHostname(url: string): string;

  // remarkChatReferences.ts / chatLinks.ts (contract v42, todo 4730) — the
  // chat-id recognition rules and the remark plugin that marks them, so a
  // module markdown surface reuses the chat bubble's rules instead of a second
  // copy. Recognised inline code carries `data-chat-id` (forward it to
  // `MarkdownPathCode.chatId`), a prose `chat <id>` reference becomes a
  // `chat://<id>` link, and `parseChatHref` turns that href back into the id
  // (null for another scheme, uppercase, or a wrong length). Existence
  // validation and the open action stay caller-supplied, exactly like the
  // file-path branch.
  export function remarkChatReferences(): (tree: unknown) => void;
  export function parseChatHref(href?: string | null): string | null;

  // entityLinks.ts / remarkEntityReferences.ts (contract v47, todo 5011) — the
  // generic entity-reference rules (`[label](<entity_type>://<id>)`, typed
  // inline code and prose keywords) and the remark plugin that marks them.
  // `parseEntityHref` decodes the percent-encoded id; `entityHref` produces
  // the canonical link; `splitEntityContent` tokenizes user-message text.
  export function remarkEntityReferences(options?: {
    extraTypes?: readonly string[];
  }): (tree: unknown) => void;
  export function parseEntityHref(href?: string | null): EntityReference | null;
  export function entityHref(entityType: string, id: string): string;
  export function entityReferenceFromInlineCode(
    raw: string | null | undefined,
    extraTypes?: readonly string[],
  ): EntityReference | null;
  export function splitEntityReferences(
    value: string,
    extraTypes?: readonly string[],
  ): EntityReferencePart[];
  export function splitEntityContent(
    value: string,
    extraTypes?: readonly string[],
  ): EntityContentPart[];
  export const HOST_ENTITY_TYPES: readonly HostEntityType[];

  // exportImage.ts / messageExport.ts (contract v5, R2 + V2b) — PNG capture
  // primitive and its pure helpers; the caller supplies the React element to
  // render offscreen, so a module-rendered conversation exports module bubbles.
  export function exportElementToPng(
    element: unknown,
    opts?: { scale?: number; backgroundColor?: string },
  ): Promise<{ blob: Blob; dataUrl: string }>;
  export function deliverPng(blob: Blob, dataUrl: string, filename?: string): Promise<void>;
  export function buildExportFilename(date?: Date): string;
  export function pickImageDelivery(signals: { canShareFiles: boolean; isTouch: boolean }): "share" | "download";

  // chatMessageParser.ts / MessageList.tsx (contract v5, R2) — default
  // parsing set the module may use as-is or replace with its own.
  export interface ChatMessage {
    role: string;
    content: string;
    toolName?: string;
    arguments?: Record<string, unknown>;
    toolCallId?: string;
    timestamp?: string;
    images?: string[];
    files?: string[];
    links?: NormalizedCitationLink[] | string[];
  }
  export function parseRawChatMessage(evt: unknown): ChatMessage[];
  /** Batch wrapper over parseRawChatMessage + mergeToolResult + the trailing-empty filter. */
  export function parseChatMessages(rawMessages: unknown[]): ChatMessage[];
  export function mergeToolResult(pending: ChatMessage, result: ChatMessage): ChatMessage;
  export function mergeToolArguments(
    startArgs?: Record<string, unknown>,
    resultArgs?: Record<string, unknown>,
  ): Record<string, unknown> | undefined;
  export function filterTrailingEmptyAssistantMessages(messages: ChatMessage[]): ChatMessage[];
  export function extractContent(content?: string | Array<{ type: string; text?: string }>): string;
  export function toggleSelection(selected: Set<number>, index: number): Set<number>;
  export function selectMessagesByIndices(messages: ChatMessage[], selectedIndices: Iterable<number>): ChatMessage[];
}
