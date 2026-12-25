// The `@y/host` surface (plan sub-task S5): the curated set of app internals
// an artifact is allowed to depend on without a host redeploy. Published into
// the runtime registry by registry.ts; an artifact imports it as a normal
// bare specifier (`import { API, jsonFetcher } from "@y/host"`), which
// `y ui publish`'s esbuild `alias` resolves to `web/sdk/shims/y-host.cjs`.
import { API, authFetch, getToken, jsonFetcher } from "../api";
import {
  actionBadgeClass,
  actionLabel,
  CHAT_BADGE,
  getTopicChartColors,
  getTopicColor,
  priorityColorClass,
  priorityLabel,
  roleLabel,
  statusBadgeClass,
  statusLabel,
  stripTracePrefix,
  topicBadgeClass,
  TRACE_BADGE,
} from "../components/badges";
import { ListEmpty, ListError, ListLoading } from "../components/ListStates";
import { HOST_CONTRACT_VERSION } from "./contract";
import { sanitizeEmailHtml } from "./sanitizeEmailHtml";
import { runHostCommand } from "./commands";
import { openArtifactDetail, useArtifactIntent } from "./intents";
import { useDetailContext } from "./detailContext";
import { useReaderLayout } from "./readerLayout";
import { usePanelLocation } from "./panelLocation";
import { useTabDirty, useTabRefresh } from "./tabRefresh";
import { navigateTo } from "./navigation";
import { readThemeColors, useThemeColors } from "./theme";
import { useUserPreference } from "../hooks/useUserPreference";
import {
  DEFAULT_LANGUAGE,
  formatDate,
  formatDateTime,
  formatTime,
  LANGUAGES,
  LanguageProvider,
  normalizeLanguage,
  translate,
  useI18n,
} from "../i18n";
import { optimisticListMutate } from "../utils/optimisticMutate";
import {
  LazyCodeEditor as CodeEditor,
  LazyHtmlPreview as HtmlPreview,
  LazyImageLightbox as ImageLightbox,
  LazyPatchDiff as PatchDiff,
  LazyTraceView as TraceView,
} from "../components/lazyHeavy";
import MarkdownPreview from "../components/shell/MarkdownPreview";
import MarkdownBodyPreview from "../components/shell/MarkdownBodyPreview";
import MarkdownMermaidBlock from "../components/shell/MarkdownMermaidBlock";
import { FrontMatterCard, MARKDOWN_ARTICLE_TABLE_CLASSES } from "../components/shell/FrontMatterCard";
import ChatMessagePresentation from "../components/chat/ChatMessagePresentation";
import ChatTurnList from "../components/chat/ChatTurnList";
import { ChatImage, ChatImageScope, ChatMessageFiles, ChatMessageImages } from "../components/ChatImage";
import ResolvedRangeLabel from "../components/ResolvedRangeLabel";
import TagsEditor from "../components/TagsEditor";
import {
  formatResolvedDateRange,
  formatResolvedInstantRange,
} from "../utils/resolvedRange";
import remarkStripComments from "../utils/remarkStripComments";
import remarkChatReferences from "../utils/remarkChatReferences";
import { parseChatHref } from "../utils/chatLinks";
import remarkEntityReferences from "../utils/remarkEntityReferences";
import { HOST_ENTITY_TYPES, entityHref, entityReferenceFromInlineCode, parseEntityHref, splitEntityContent, splitEntityReferences } from "../utils/entityLinks";
import { isAbsoluteHttpHref, isFileLikePath, isRelativeLocalHref, parseLocalFileReference, resolveRelativeFilePath } from "../utils/localFileLinks";
import { EntityReferenceChip, MarkdownFencedBlock, MarkdownPathAnchor, MarkdownPathCode, markdownPathTargetLabel } from "../components/shell/MarkdownPathLink";
import { HANDOFF_MARKER_TOKENS, splitHandoffMarkers } from "../utils/handoffMarker";
import { citationDomain, citationHostname } from "../components/citationDomain";
import { artifactIcon } from "../components/panelCatalog";
import { normalizeLinks } from "../components/citationLinks";
import { buildExportFilename, pickImageDelivery, toggleSelection, selectMessagesByIndices } from "../utils/messageExport";
import { deliverPng, exportElementToPng } from "../utils/exportImage";
import {
  extractContent,
  filterTrailingEmptyAssistantMessages,
  mergeToolArguments,
  mergeToolResult,
  parseChatMessages,
  parseRawChatMessage,
} from "../components/HostMessageView";

export const hostSdk = {
  HOST_CONTRACT_VERSION,

  // api.ts
  API,
  authFetch,
  jsonFetcher,
  getToken,

  // ListStates.tsx
  ListLoading,
  ListError,
  ListEmpty,

  // theme.ts (resolved colors, for libraries that cannot take a CSS var)
  useThemeColors,
  readThemeColors,

  // hooks/useUserPreference.ts (contract v35, todo 4489) — one debounced,
  // conflict-safe sync of a `user_preference` row per key. A module keeps its
  // own UI state and treats `serverValue` as the synced copy, so the 4453/4468
  // offline/conflict logic never gets copied across the module boundary.
  useUserPreference,

  // i18n (contract v36, todo 4653) — the host-owned catalog runtime. A module
  // calls `useI18n()` for `{ language, setLanguage, t }`; the fallback chain is
  // zhs -> en -> key and a fully missing key is recorded by the host. Modules
  // must not ship their own catalogs. `translate` / `normalizeLanguage` are the
  // pure halves for code that renders outside a hook.
  useI18n,
  LanguageProvider,
  translate,
  normalizeLanguage,
  LANGUAGES,
  DEFAULT_LANGUAGE,
  // i18n date/time (contract v37, todo 4653) — the only host date formatter.
  // `en` keeps the compact numeric form (12/07/2026 21:07:56); `zhs` uses the
  // Chinese Intl form (2026年12月7日 21:07:56). Pass the active language from
  // `useI18n()`, never the browser locale.
  formatDate,
  formatTime,
  formatDateTime,

  // badges.tsx
  TRACE_BADGE,
  CHAT_BADGE,
  topicBadgeClass,
  statusBadgeClass,
  priorityColorClass,
  actionBadgeClass,
  getTopicColor,
  getTopicChartColors,
  stripTracePrefix,
  // i18n label helpers (contract v36) — localized status/priority/action/role
  // words with the token itself as the fallback for an unknown value.
  statusLabel,
  priorityLabel,
  actionLabel,
  roleLabel,

  // navigation.ts
  navigateTo,

  // intents.ts
  useArtifactIntent,
  openArtifactDetail,

  // panelLocation.ts (contract v6) — which sidebar a `panel` surface is
  // mounted in ("left" activity bar vs. "right" drawer).
  usePanelLocation,

  // detailContext.ts (contract v8) — per-detail-mount host context.
  useDetailContext,

  // readerLayout.ts (contract v39, todo 4689) — whether the desktop "Maximize
  // center" reading layout is active. The chat module bounds its expanded footer
  // and empty-state composer to the same `--y-reading-column` measure the host
  // markdown reader uses. No provider reads as `{ expanded: false }`.
  useReaderLayout,

  // tabRefresh.ts (contract v18) — tab refresh is generic host logic on every
  // module tab; a module only reports an unsaved draft so the host confirms
  // before the remount stage. `useTabRefresh` is the superseded v17
  // registration channel, kept as a documented no-op while v17 module versions
  // are still rollback-reachable.
  useTabDirty,
  useTabRefresh,

  // commands.ts (contract v4) — artifact -> host named command channel
  runHostCommand,

  // optimisticMutate.ts (contract v4) — shared list optimistic patcher
  optimisticListMutate,

  // @pierre/diffs / ImageLightbox.tsx (contract v5, R2) — host-owned megabyte
  // leaves reached through @y/host instead of bundled.
  PatchDiff,
  ImageLightbox,

  // ChatImage.tsx (contract v15, todo 3612) — visibility-gated chat image
  // scope, markdown leaf, and attachment gallery. One physical copy for host
  // fallback/share/snapshot and the chat module bubbles.
  ChatImageScope,
  ChatImage,
  ChatMessageImages,
  ChatMessageFiles,

  // CodeEditor.tsx (contract v7, todo 3068 H3; `insertRequest` at v46, todo 4930)
  // — host-owned CodeMirror leaf. Keeps lazy per-language loading
  // (codeEditorLangs.ts) inside the host so a module never chooses which
  // grammars to eagerly bundle; only the wrapper call crosses the boundary.
  CodeEditor,

  // TraceView.tsx (contract v10, todo 3179 H1) — host-owned authenticated todo
  // detail / public-trace leaf. Modules mount the same physical implementation
  // used by the public reserved trace.md tab on /t/:shareId; heavy waterfall +
  // share code stays in the host bundle. Authenticated host FileViewer no longer
  // mounts this tab (todo 3179 H3).
  TraceView,

  // sanitizeEmailHtml.ts (contract v11, todo 3270 A3) — host-owned DOMPurify
  // leaf. The email module cannot resolve npm deps from its build tree, and the
  // host already ships DOMPurify for artifacts / markdown export.
  sanitizeEmailHtml,

  // TagsEditor.tsx (contract v12, todo 3285 S1) — shared chip editor used by
  // host todo detail and the file-module note surface (suggestions +
  // allowNew={false}, canonical tags only).
  TagsEditor,

  // HtmlPreview.tsx / previewHtml.ts (contract v13, todo 3406) — host-owned
  // sandboxed HTML document preview leaf, shared by the File module's in-app
  // preview and the public shared-note HTML viewer.
  HtmlPreview,

  // shell/MarkdownPreview.tsx (contract v21, todo 3708 A1) — host-owned markdown
  // leaf (front matter, TOC, highlighting, local-file links). Entity detail
  // mounts the same physical renderer as link and public-note consumers
  // instead of bundling a copy.
  MarkdownPreview,

  // shell/MarkdownMermaidBlock.tsx (contract v50, todo 5070) — one shared
  // lazy, themed, DOMPurify-sanitized renderer for `mermaid` flowchart/graph
  // fences. Host MarkdownPreview and the file module's markdown viewer both
  // delegate their `pre` renderer through it; any other block or failure keeps
  // the caller's fallback code block.
  MarkdownMermaidBlock,

  // shell/MarkdownPathLink.tsx (contract v40, todo 4719; chat branch v41,
  // todo 4730; entity branch v47, todo 5011) — the one shared in-app file-path,
  // chat-id and entity-reference leaf. Inline-code and Markdown-link paths
  // render through it in the chat bubble and the markdown preview; resolution
  // and the open action stay caller-supplied, so a module can add existence
  // validation without its own copy of the click/keyboard/hover/copy behavior.
  // `chatId` / `onOpenChat` / `verifyChat` are the chat counterparts; entity
  // refs use `entityType` / `entityId` / `onOpenEntity` / `verifyEntity` and
  // render an inert chip when both capabilities are absent (public views).
  MarkdownPathCode,
  MarkdownPathAnchor,
  MarkdownFencedBlock,
  markdownPathTargetLabel,

  // shell/FrontMatterCard.tsx (contract v28, todo 3884) — one presentational
  // metadata card for the public trace and the authenticated file module.
  // `tags` replaces the read-only chips when a module passes its own editor.
  FrontMatterCard,
  MARKDOWN_ARTICLE_TABLE_CLASSES,

  // shell/MarkdownBodyPreview.tsx (contract v29, todo 3892) — shared article
  // and responsive TOC chrome. Wrappers still supply body, metadata, headings
  // and link policy.
  MarkdownBodyPreview,

  // chat/ChatMessagePresentation.tsx (contract v29, todo 3892) — one
  // prop-driven message presenter for public/fallback adapters and the chat
  // module. No capabilities means no authenticated controls.
  ChatMessagePresentation,

  // chat/ChatTurnList.tsx (contract v30, todo 3892) — shared turn grouping,
  // process summary row and expanded process. Absent capabilities = no control.
  ChatTurnList,

  // resolvedRange.ts / ResolvedRangeLabel.tsx (contract v14, todo 3580) —
  // host-owned inclusive date/instant range formatter plus the presentational
  // label. One physical copy for the y-module surfaces;
  // `code/y-module/shared/ui/` cannot serve the host.
  formatResolvedDateRange,
  formatResolvedInstantRange,
  ResolvedRangeLabel,

  // remarkStripComments.ts / localFileLinks.ts / citationDomain.ts /
  // citationLinks.ts (contract v5, R2) — markdown rendering helpers shared
  // with HostMessageView. The path helpers moved here so a module reuses the
  // same recognition and traversal rules instead of a second copy (todo 4719).
  remarkStripComments,
  parseLocalFileReference,
  isFileLikePath,
  isRelativeLocalHref,
  isAbsoluteHttpHref,
  resolveRelativeFilePath,
  normalizeLinks,
  citationDomain,
  citationHostname,

  // remarkChatReferences.ts / chatLinks.ts (contract v42, todo 4730) — the
  // chat-id recognition rules and the remark plugin that marks them. Exported
  // so a module's markdown surface reuses the same rules as the chat bubble
  // instead of a second copy; existence validation and the open action stay
  // with the caller (the shared MarkdownPathLink leaf does the rendering).
  remarkChatReferences,
  parseChatHref,

  // entityLinks.ts / remarkEntityReferences.ts (contract v47, todo 5011) — the
  // generic entity-reference rules (`[label](<type>://<id>)`, typed prose and
  // inline code) and the remark plugin that marks them. The shared leaf renders
  // verified clickable chips or inert chips when no capability is supplied.
  remarkEntityReferences,
  parseEntityHref,
  entityHref,
  entityReferenceFromInlineCode,
  splitEntityReferences,
  splitEntityContent,
  HOST_ENTITY_TYPES,
  EntityReferenceChip,

  // utils/handoffMarker.ts (contract v38, todo 4673) — display-only split of
  // the stored `[context-handoff-reminder]` / `[context-handoff-turn]` head into
  // a tip plus the user's own text. The chat TOC labels an entry with its
  // `cleanContent`, so the marker never shows up as a message title.
  splitHandoffMarkers,
  HANDOFF_MARKER_TOKENS,

  // exportImage.ts / messageExport.ts (contract v5, R2 + V2b) — PNG capture
  // primitive and its pure helpers; the view is supplied by the caller.
  exportElementToPng,
  deliverPng,
  buildExportFilename,
  pickImageDelivery,

  // HostMessageView.tsx (contract v5, R2) — default parsing set a module
  // may use as-is or replace.
  parseRawChatMessage,
  parseChatMessages,
  mergeToolResult,
  mergeToolArguments,
  filterTrailingEmptyAssistantMessages,
  extractContent,
  toggleSelection,
  selectMessagesByIndices,

  // panelCatalog artifactIcon (contract v31, todo 4076). One glyph for a
  // registry key or a normalized module SVG, the same node the activity bar uses.
  ModuleIcon,
};

/** Registry key or inline module SVG. Same glyph as the activity bar. */
export function ModuleIcon({ icon }: { icon?: string | null }) {
  return artifactIcon(icon);
}

export type { ThemeColors } from "./theme";
export type {
  SyncStatus,
  UseUserPreferenceOptions,
  UseUserPreferenceResult,
} from "../hooks/useUserPreference";
export type {
  TraceViewProps,
  TraceChatsResponse,
  TraceLink,
  TraceNote,
  TraceCalendarEvent,
  TraceChat,
  TodoInfo,
  TodoPatch,
} from "../components/TraceView";
export type { TagsEditorProps } from "../components/TagsEditor";
export type { HtmlPreviewProps } from "../components/HtmlPreview";
export type { MarkdownPreviewProps } from "../components/shell/MarkdownPreview";
export type {
  MarkdownPathAnchorProps,
  MarkdownPathCodeProps,
  MarkdownChatVerifier,
  MarkdownEntityVerifier,
  MarkdownEntityOpener,
  MarkdownEntityOpenOptions,
  MarkdownPathResolver,
  MarkdownPathVerifier,
} from "../components/shell/MarkdownPathLink";
export type {
  EntityReference,
  EntityReferencePart,
  EntityContentPart,
  HostEntityType,
} from "../utils/entityLinks";
export type { MarkdownBodyPreviewProps, MarkdownBodyHeading } from "../components/shell/MarkdownBodyPreview";
export type { FrontMatterCardProps } from "../components/shell/FrontMatterCard";
export type {
  ChatMessagePresentationProps,
  ChatMessageRole,
  PresentedCitationLink,
  PresentedFileReference,
  PresentedVoice,
  PresentedVoiceTake,
  ResolveFileReference,
  PresentedContentState,
  LoadPresentedContent,
  GetPresentedContent,
} from "../components/chat/ChatMessagePresentation";
export type { ChatTurnListProps, ChatTurnMessage } from "../components/chat/ChatTurnList";
export type { HandoffMarker, HandoffMarkerKind, HandoffSplit } from "../utils/handoffMarker";
export type { ResolvedRangeLabelProps } from "../components/ResolvedRangeLabel";
export type {
  FormatResolvedRangeOptions,
  FormattedResolvedRange,
  ResolvedDateRange,
  ResolvedInstantRange,
} from "../utils/resolvedRange";
export type { ChatImageProps, ChatImageScopeMode } from "../components/ChatImage";
export type {
  I18nContextValue as I18n,
  Language,
  TFunction,
  TranslateParams,
} from "../i18n";
