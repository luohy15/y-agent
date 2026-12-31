// One shared, in-app file-path link for every Markdown surface (todo 4719).
//
// Recognition and opening were born in the chat message bubble: an inline-code
// span whose text parses as a local file reference becomes a focusable,
// clickable code span, and a Markdown link whose `href` resolves to a local
// file opens the same viewer instead of navigating. The file viewer, notes and
// public Markdown leaves need exactly the same behavior, so the leaf lives here
// and both `ChatMessagePresentation` and `MarkdownPreview` render through it.
//
// Boundary rules stay in one place:
// - fenced code blocks carry a `className`, so they are never linkified;
// - only a sync parser result produced by the caller's resolver is a link;
//   anything else falls back to the untouched `<code>` / `<a>` text;
// - an optional stable verifier may reject a target (missing, outside the
//   workspace) before it becomes a link, so no dead link is rendered;
// - the click/Enter handler only forwards the resolved target to the caller's
//   open callback. Directory fallback and workspace containment are the
//   caller's resolution policy, not this leaf's.
//
// Contract v41 (todo 4730) adds a second target kind: a chat id. The remark
// plugin marks inline code with `chatId` and prose links with `chat://<id>`;
// `onOpenChat` / `verifyChat` are the chat counterparts of `open` / `verify`,
// and the click/keyboard/hover/copy behavior stays this one implementation. A
// chat target without an open callback or a passing verifier stays plain text,
// so no `chat://` href ever reaches the DOM. Inline code also carries the id
// itself: when the plugin's marker never arrives the leaf re-derives it from the
// raw span (todo 4730 fix), and `chatId={null}` is the caller's explicit "do not
// derive" for a fenced block or link text.
import { createContext, useContext, useEffect, useMemo, useState, type AnchorHTMLAttributes, type ReactNode } from "react";
import { CopyButton } from "../chat/messageChrome";
import { translate, useI18n } from "../../i18n";
import { parseLocalFileReference, type LocalFileReference } from "../../utils/localFileLinks";
import { chatIdFromInlineCode, isChatId, parseChatHref } from "../../utils/chatLinks";
import { isChatImagePath, isNotePathCandidate, parseEntityHref } from "../../utils/entityLinks";
import { hostReferenceTypeLabel, referenceTypeLabel } from "../../utils/referenceSearch";
import { useReferenceTypeInfo } from "../../hooks/useReferenceTypeInfo";

/** Marks the `<code>` elements rendered inside a fenced block. A fenced block
 * may have no language class (` ``` `), so the class alone cannot tell inline
 * code from a block; the `pre` renderer supplies this instead (todo 4719). */
const FencedCodeContext = createContext(false);

/** Wrap the children of a Markdown `pre` renderer so no fenced block is ever
 * scanned for paths. */
export function MarkdownFencedBlock({ children }: { children?: ReactNode }) {
  return <FencedCodeContext.Provider value={true}>{children}</FencedCodeContext.Provider>;
}

/** Marks the `<code>` elements rendered inside a link's text (todo 4730 fix).
 * Same shape as `MarkdownFencedBlock`: the leaf cannot see its parent, so the
 * caller that owns an anchor states the nesting rule. Inline code inside link
 * text keeps the parent's click target: deriving a chat id there would nest a
 * second link inside the anchor, which is the exclusion the remark plugin
 * already applies by not scanning link subtrees. */
const LinkTextContext = createContext(false);

/** Wrap the children of a Markdown anchor so an inline-code chat id inside it
 * stays plain text. `MarkdownPathAnchor` already applies this to the anchors it
 * renders itself (`chat://` ids, file targets, pass-through hrefs), so a caller
 * only needs it around anchors it renders outside this leaf. */
export function MarkdownLinkText({ children }: { children?: ReactNode }) {
  return <LinkTextContext.Provider value={true}>{children}</LinkTextContext.Provider>;
}

export interface MarkdownImageReferenceRenderProps {
  raw: string;
  noteId?: string;
  fallback: ReactNode;
}

export type MarkdownImageReferenceRenderer = (props: MarkdownImageReferenceRenderProps) => ReactNode;

/** Host-internal hook for chat message inline code that names a local image
 * (todo 5057). Only `ChatMessagePresentation` supplies it, so other Markdown
 * surfaces keep their existing path rendering. */
const MarkdownImageReferenceContext = createContext<MarkdownImageReferenceRenderer | null>(null);

export function MarkdownImageReferenceProvider({
  render,
  children,
}: {
  render: MarkdownImageReferenceRenderer;
  children?: ReactNode;
}) {
  return <MarkdownImageReferenceContext.Provider value={render}>{children}</MarkdownImageReferenceContext.Provider>;
}

export type MarkdownPathResolver = (
  raw?: string | null,
  options?: { allowRelative?: boolean },
) => LocalFileReference | null;

/** Optional asynchronous existence/containment check. Must be referentially
 * stable (`useCallback`); a rejected or throwing check renders plain text. */
export type MarkdownPathVerifier = (target: LocalFileReference) => boolean | Promise<boolean>;

/** Chat counterpart of `MarkdownPathVerifier` (contract v41, todo 4730). Also
 * referenced by `ChatMessagePresentation` / `ChatTurnList`; referentially
 * stable for the same reason. */
export type MarkdownChatVerifier = (chatId: string) => boolean | Promise<boolean>;

/** Entity-reference counterpart (todo 5011). Verifies one `(entityType, id)`
 * pair for the current owner; referentially stable for the same reason. */
export type MarkdownEntityVerifier = (entityType: string, id: string) => boolean | Promise<boolean>;

export interface MarkdownEntityOpenOptions {
  /** Visible label text, useful as a title for module record tabs. */
  title?: string;
  /** True when a modifier key asked for a new tab/window. */
  newTab?: boolean;
}

/** Opens one verified entity reference. A missing opener or verifier renders
 * the reference as an inert chip (public/read-only views). */
export type MarkdownEntityOpener = (
  entityType: string,
  id: string,
  options?: MarkdownEntityOpenOptions,
) => void;

const ENTITY_REF_CLASSES =
  "inline-flex items-center rounded px-1.5 py-0.5 font-mono text-[0.857143em] font-medium leading-none no-underline whitespace-nowrap align-middle";
const ENTITY_REF_ACTIVE_CLASSES =
  "bg-sol-cyan/12 text-sol-cyan cursor-pointer transition-colors hover:bg-sol-cyan/22 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-cyan";
const ENTITY_REF_INERT_CLASSES =
  "bg-sol-base01/10 text-sol-base0 cursor-default";

function entityChildrenText(children: ReactNode): string {
  if (typeof children === "string") return children;
  if (typeof children === "number") return String(children);
  if (Array.isArray(children)) return children.map(entityChildrenText).join("");
  return "";
}

function noteReferenceChipPath(id: string, label: string): string {
  return id.includes("/") ? id : label.includes("/") ? label : "";
}

/** Note reference chips show only the file name (basename). The note path can
 * live in the id (`content_key`) or in the original visible label; the full
 * label stays in the chip tooltip and in the rejected fallback. */
function noteReferenceChipLabel(id: string, label: string): string {
  const path = noteReferenceChipPath(id, label);
  if (!path) return label || id;
  const slash = path.lastIndexOf("/");
  return slash >= 0 && slash < path.length - 1 ? path.slice(slash + 1) : label || id;
}

/** Strip the localized composer type prefix (`Link `, `链接 `, `photo `) from a
 * reference label so the chip shows only the name/title. Stored labels keep the
 * sender's language, so both catalogs plus the raw type token are tried. A
 * custom Markdown label without such a prefix stays untouched. */
function stripEntityTypePrefix(label: string, prefixes: readonly string[]): string {
  if (!label) return label;
  for (const prefix of prefixes) {
    if (!prefix) continue;
    const withSpace = `${prefix} `;
    if (label.toLowerCase().startsWith(withSpace.toLowerCase())) {
      return label.slice(withSpace.length) || label;
    }
  }
  return label;
}

/** Tooltip target for the label-less chip (todo 5034): full note path, `#id`
 * for chat/todo, and the name/title without the leading type word for every
 * other entity type. */
function entityReferenceTarget(
  entityType: string,
  id: string,
  label: string,
  strippedLabel: string,
): string {
  if (entityType === "note") return noteReferenceChipPath(id, label) || label || id;
  if (entityType === "chat" || entityType === "todo") return `#${id}`;
  return strippedLabel || id;
}

/** Visible text for the label-less chip: basename for notes, `#id` for todos,
 * the id for chat, and the name/title (type prefix stripped) for other types. */
function entityReferenceDisplay(
  entityType: string,
  id: string,
  label: string,
  strippedLabel: string,
): string {
  if (entityType === "note") return noteReferenceChipLabel(id, label);
  if (entityType === "todo") return `#${id}`;
  if (entityType === "chat") return id;
  return strippedLabel || id;
}

/** One entity reference chip. With both capabilities the target is verified
 * first: a passing target becomes focusable/clickable, while pending and
 * rejected targets render the same inert gray chip geometry (no dead link)
 * unless a rejected target has a caller-supplied `rejected` fallback such as
 * the path-shaped note-code fallback. Without capabilities (public share,
 * read-only snapshot, fallback view) it renders an inert chip and makes no
 * request. */
export function EntityReferenceChip({
  entityType,
  id,
  children,
  verifyEntity,
  onOpenEntity,
  rejected,
}: {
  entityType: string;
  id: string;
  children?: ReactNode;
  verifyEntity?: MarkdownEntityVerifier;
  onOpenEntity?: MarkdownEntityOpener;
  rejected?: ReactNode;
}) {
  const { t, language } = useI18n();
  const target = useMemo(() => ({ entityType, id }), [entityType, id]);
  const state = useVerifiedTargetState(
    target,
    `${entityType}:${id}`,
    verifyEntity ? (value) => verifyEntity(value.entityType, value.id) : undefined,
  );
  const typeInfo = useReferenceTypeInfo(entityType, Boolean(onOpenEntity && verifyEntity));
  const typeLabel = typeInfo
    ? referenceTypeLabel(typeInfo, t, language)
    : hostReferenceTypeLabel(entityType, t);
  const label = entityChildrenText(children);
  const typeKey = `reference.type.${entityType}`;
  const moduleLabels = typeInfo?.source === "module"
    ? [typeInfo.label, typeInfo.label_zhs]
    : [];
  const strippedLabel = stripEntityTypePrefix(label, [
    typeLabel,
    ...moduleLabels,
    t(typeKey, {}, ""),
    translate("en", typeKey, {}, ""),
    translate("zhs", typeKey, {}, ""),
    entityType,
  ].filter((prefix): prefix is string => Boolean(prefix && prefix.trim())));
  const tooltipTarget = entityReferenceTarget(entityType, id, label, strippedLabel);
  const title = `${typeLabel} · ${tooltipTarget}`;
  const openTitle = entityType === "note" && label
    ? (label.includes("/") ? label : id.includes("/") ? id : label)
    : label || `${typeLabel} ${id}`;
  const display = entityReferenceDisplay(entityType, id, label, strippedLabel);
  if (onOpenEntity && verifyEntity) {
    if (state === "ok") {
      return (
        <a
          role="link"
          tabIndex={0}
          title={title}
          aria-label={title}
          className={`${ENTITY_REF_CLASSES} ${ENTITY_REF_ACTIVE_CLASSES}`}
          onClick={(event) => {
            event.preventDefault();
            event.stopPropagation();
            onOpenEntity(entityType, id, {
              title: openTitle,
              newTab: Boolean(event.metaKey || event.ctrlKey || event.shiftKey),
            });
          }}
          onKeyDown={(event) => openOnKey(event, () => onOpenEntity(entityType, id, { title: openTitle }))}
        >
          <span>{display}</span>
        </a>
      );
    }
    if (state === "rejected" && rejected !== undefined) return <>{rejected}</>;
  }
  return (
    <span className={`${ENTITY_REF_CLASSES} ${ENTITY_REF_INERT_CLASSES}`} title={title} aria-label={title}>
      <span>{display}</span>
    </span>
  );
}

export function markdownPathTargetLabel(target: LocalFileReference): string {
  const suffix = typeof target.line === "number"
    ? `:${target.line}${typeof target.column === "number" ? `:${target.column}` : ""}`
    : "";
  return `${target.path}${suffix}`;
}

/** Shared path-link affordance. Chat message inline code and Markdown
 * surfaces override the text color and underline with the shared inline-code
 * pill recipe in `style.css` (todos 5038 / 5052); prose links keep this
 * treatment. */
const PATH_LINK_CLASSES =
  "cursor-pointer text-sol-cyan decoration-dotted underline-offset-2 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sol-cyan";

/** Inline-code path links get color, hover and focus from the shared
 * `.y-chat-message-text` / `.y-markdown-inline-code` recipe, so no underline
 * utilities are emitted here (todo 5052). */
const CODE_PATH_LINK_CLASSES =
  "cursor-pointer text-sol-cyan focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sol-cyan";

/** Fallback marker for path-like inline code that is not clickable (read-only,
 * rejected or missing target); the shared inline-code stylesheet gives it the
 * quieter inert tint (todos 5038 / 5052). */
const INERT_CODE_CLASS = "y-inline-code-inert";

/** Hover/focus copy affordance, out of the inline flow: no reserved blank gap
 * and no reflow when it appears. */
const COPY_OVERLAY_CLASSES =
  "absolute left-full top-1/2 z-10 -translate-y-1/2 opacity-0 pointer-events-none transition-opacity group-hover/path:pointer-events-auto group-hover/path:opacity-100 group-focus-within/path:pointer-events-auto group-focus-within/path:opacity-100";

/**
 * One verification slot for both target kinds. `value` is the verifier input
 * (a file reference or a chat id), `label` its cache key. An unstable verifier
 * or a shifting label would re-run the check on every render, so both callers
 * pass prop-derived values only.
 */
type VerifiedTargetState = "pending" | "ok" | "rejected";

function useVerifiedTargetState<T>(
  value: T | null,
  label: string,
  verify?: (value: T) => boolean | Promise<boolean>,
): VerifiedTargetState {
  const [verification, setVerification] = useState<{ label: string; ok: boolean } | null>(null);

  useEffect(() => {
    if (!verify || value === null) return;
    if (verification?.label === label) return;
    let cancelled = false;
    Promise.resolve(verify(value))
      .then((ok) => {
        if (!cancelled) setVerification({ label, ok });
      })
      .catch(() => {
        if (!cancelled) setVerification({ label, ok: false });
      });
    return () => {
      cancelled = true;
    };
  }, [label, value, verify, verification]);

  if (!verify) return value !== null ? "ok" : "rejected";
  if (value === null) return "rejected";
  if (verification?.label !== label) return "pending";
  return verification.ok ? "ok" : "rejected";
}

function useVerifiedTargetKey<T>(
  value: T | null,
  label: string,
  verify?: (value: T) => boolean | Promise<boolean>,
): boolean {
  return useVerifiedTargetState(value, label, verify) === "ok";
}

function useVerifiedPathTarget(
  target: LocalFileReference | null,
  verify?: MarkdownPathVerifier,
): boolean {
  return useVerifiedTargetKey(target, target ? markdownPathTargetLabel(target) : "", verify);
}

function openOnKey(event: { key: string; preventDefault: () => void }, open: () => void): void {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    open();
  }
}

export interface MarkdownPathCodeProps {
  /** Raw inline-code text; the trailing parser newline is dropped by the caller
   * or here, whichever is more convenient. */
  raw: string;
  /** Fenced-block language class. Its presence means "not inline code", so the
   * span stays a plain code element (requirement: code blocks are untouched). */
  className?: string;
  resolver?: MarkdownPathResolver;
  open?: (target: LocalFileReference) => void;
  verify?: MarkdownPathVerifier;
  /** Recognised chat id from the remark plugin (`data-chat-id`). Takes
   * precedence over the file resolver; verified and opened through
   * `verifyChat` / `onOpenChat` (contract v41, todo 4730).
   *
   * Three states (todo 4730 fix): a string is the caller's id, `null` means the
   * caller says "not a chat id here" (no derivation), and `undefined` means the
   * marker never arrived, so the leaf re-derives it from `raw` with the same
   * rule the remark plugin uses. */
  chatId?: string | null;
  onOpenChat?: (chatId: string) => void;
  verifyChat?: MarkdownChatVerifier;
  /** Entity reference marker (todo 5011); generalizes the chat-only branch. */
  entityType?: string | null;
  entityId?: string | null;
  onOpenEntity?: MarkdownEntityOpener;
  verifyEntity?: MarkdownEntityVerifier;
  /** Inline paths copy their resolved target from a hover/focus affordance. The
   * button is an absolute overlay so it never reserves inline space: no blank
   * gap after the path and no reflow when it appears. */
  copyable?: boolean;
  children?: ReactNode;
  rest?: Record<string, unknown>;
}

/**
 * Inline-code path link. Without a resolver result, an open callback or a
 * passing verifier it renders the original `<code>` unchanged, so a false
 * positive degrades to plain monospace text with no dead link.
 */
export function MarkdownPathCode({
  raw,
  className,
  resolver,
  open,
  verify,
  chatId,
  onOpenChat,
  verifyChat,
  entityType,
  entityId,
  onOpenEntity,
  verifyEntity,
  copyable = false,
  children,
  rest,
}: MarkdownPathCodeProps) {
  const { t } = useI18n();
  const fenced = useContext(FencedCodeContext);
  const insideLink = useContext(LinkTextContext);
  const renderImageReference = useContext(MarkdownImageReferenceContext);
  // react-markdown's ExtraProps carries the mdast node; it is not a DOM prop.
  // The remark plugin's marker props are leaf input only: never let them
  // reach the DOM, in the linked or the fallback state (todo 4730 round 2).
  const {
    node: _node,
    "data-chat-id": _chatIdMarker,
    "data-entity-type": entityTypeMarker,
    "data-entity-id": entityIdMarker,
    ...domProps
  } = rest ?? {};
  const resolvedEntityType = typeof entityType === "string"
    ? entityType
    : (typeof entityTypeMarker === "string" ? entityTypeMarker : null);
  const resolvedEntityId = typeof entityId === "string"
    ? entityId
    : (typeof entityIdMarker === "string" ? entityIdMarker : null);
  const entityTarget = useMemo(() => {
    if (fenced || className || insideLink) return null;
    if (!resolvedEntityType || !resolvedEntityId) return null;
    return { entityType: resolvedEntityType, id: resolvedEntityId };
  }, [fenced, className, insideLink, resolvedEntityType, resolvedEntityId]);
  const chatTarget = useMemo(() => {
    if (entityTarget) return null;
    if (fenced || className || insideLink) return null;
    if (chatId === null) return null;
    if (chatId !== undefined) return isChatId(chatId) ? chatId : null;
    // No marker: re-derive from the span's own text. The marker is a delivery
    // detail (mdast `hProperties` -> DOM prop -> caller), and any segment of
    // that chain can drop it; the rule itself is cheap and lives in one place,
    // so a dropped marker degrades to the same recognition instead of plain
    // text (todo 4730 fix).
    return chatIdFromInlineCode(raw);
  }, [fenced, className, insideLink, chatId, raw]);
  const chatUsable = useVerifiedTargetKey(chatTarget, chatTarget ?? "", verifyChat);
  const pathCandidate = useMemo(() => {
    if (chatTarget || fenced || className || !resolver) return null;
    return resolver(raw, { allowRelative: true });
  }, [chatTarget, fenced, raw, className, resolver]);
  const target = useMemo(() => (open ? pathCandidate : null), [open, pathCandidate]);
  const usable = useVerifiedPathTarget(target, verify);
  const label = target ? markdownPathTargetLabel(target) : "";
  const notePathCandidate = Boolean(
    entityTarget && entityTarget.entityType === "note" && isNotePathCandidate(entityTarget.id),
  );
  const inlineCode = !fenced && !className;
  const inertCode = inlineCode && !insideLink && Boolean(
    entityTarget
      || chatTarget
      || pathCandidate
      || (!resolver && parseLocalFileReference(raw, { allowRelative: true })),
  );
  const fallbackClassName = inertCode
    ? `${className ?? ""} ${INERT_CODE_CLASS}`.trim()
    : className;
  const pathNode = (!target || !usable || !open)
    ? <code className={fallbackClassName} {...domProps}>{children}</code>
    : (
      <span className="group/path relative inline">
        <code
          {...domProps}
          role="link"
          tabIndex={0}
          title={label}
          aria-label={label}
          className={`${className ?? ""} ${CODE_PATH_LINK_CLASSES}`.trim()}
          onClick={(event) => {
            event.preventDefault();
            event.stopPropagation();
            open(target);
          }}
          onKeyDown={(event) => openOnKey(event, () => open(target))}
        >
          {children}
        </code>
        {copyable && (
          // Out of the inline flow: the affordance appears over the gap after the
          // path on hover/focus and disappears again without moving any text.
          // While hidden it ignores pointer events, so it cannot swallow a click
          // meant for the neighbouring text.
          <CopyButton
            text={target.path}
            label={t("file.copyPath")}
            className={COPY_OVERLAY_CLASSES}
          />
        )}
      </span>
    );

  if (entityTarget) {
    const chip = (
      <EntityReferenceChip
        entityType={entityTarget.entityType}
        id={entityTarget.id}
        verifyEntity={verifyEntity}
        onOpenEntity={onOpenEntity}
        rejected={notePathCandidate ? pathNode : undefined}
      >
        {children}
      </EntityReferenceChip>
    );
    if (
      renderImageReference
      && inlineCode
      && !insideLink
      && entityTarget.entityType === "note"
      && isChatImagePath(entityTarget.id)
    ) {
      return (
        <>
          {renderImageReference({
            raw,
            noteId: entityTarget.id,
            fallback: chip,
          })}
        </>
      );
    }
    return chip;
  }

  if (chatTarget && onOpenChat && verifyChat && chatUsable) {
    const chatLabel = `#${chatTarget}`;
    return (
      <span className="group/path relative inline">
        <code
          {...domProps}
          role="link"
          tabIndex={0}
          title={chatLabel}
          aria-label={chatLabel}
          className={`${className ?? ""} ${CODE_PATH_LINK_CLASSES}`.trim()}
          onClick={(event) => {
            event.preventDefault();
            event.stopPropagation();
            onOpenChat(chatTarget);
          }}
          onKeyDown={(event) => openOnKey(event, () => onOpenChat(chatTarget))}
        >
          {children}
        </code>
        {copyable && (
          <CopyButton text={chatTarget} label={t("chat.copyChatId")} className={COPY_OVERLAY_CLASSES} />
        )}
      </span>
    );
  }

  return pathNode;
}

export interface MarkdownPathAnchorProps extends AnchorHTMLAttributes<HTMLAnchorElement> {
  href?: string;
  resolver?: MarkdownPathResolver;
  open?: (target: LocalFileReference) => void;
  verify?: MarkdownPathVerifier;
  /** Prose chat reference (`chat://<id>` from the remark plugin); recognised
   * here so one leaf owns both target kinds (contract v41, todo 4730). */
  onOpenChat?: (chatId: string) => void;
  verifyChat?: MarkdownChatVerifier;
  /** Generic entity reference target: `<entity_type>://<id>` href (todo 5011).
   * Legacy chat-only `onOpenChat` / `verifyChat` remain supported. */
  onOpenEntity?: MarkdownEntityOpener;
  verifyEntity?: MarkdownEntityVerifier;
  children?: ReactNode;
  /** react-markdown's ExtraProps carries the mdast node; it is not a DOM prop. */
  node?: unknown;
}

/**
 * Markdown-link counterpart: a `[text](./file.md)` never reaches the browser as
 * a file navigation; a resolved local target opens the in-app viewer, anything
 * else keeps the anchor the caller would render. A `chat://<id>` href opens the
 * chat instead and never keeps that scheme in the DOM.
 */
export function MarkdownPathAnchor({
  href,
  resolver,
  open,
  verify,
  onOpenChat,
  verifyChat,
  onOpenEntity,
  verifyEntity,
  children,
  node: _node,
  ...anchorProps
}: MarkdownPathAnchorProps) {
  const { t } = useI18n();
  const entityRef = parseEntityHref(href);
  const genericEntity = Boolean(entityRef && onOpenEntity && verifyEntity);
  const chatId = entityRef && !genericEntity && entityRef.entityType === "chat" && onOpenChat && verifyChat
    ? parseChatHref(href)
    : null;
  const chatUsable = useVerifiedTargetKey(chatId, chatId ?? "", verifyChat);
  const target = useMemo(() => {
    if (chatId || !resolver || !open) return null;
    return resolver(href, { allowRelative: false });
  }, [chatId, href, resolver, open]);
  const usable = useVerifiedPathTarget(target, verify);
  const label = target ? markdownPathTargetLabel(target) : "";

  if (entityRef && !chatId) {
    // Generic entity reference (`<entity_type>://<id>`). With capabilities the
    // leaf verifies before rendering a clickable chip; without any capability
    // (public share, read-only snapshot, fallback) it renders an inert chip and
    // sends no request. A legacy chat-only caller still takes the chat branch
    // below when its href is a valid chat id.
    return (
      <EntityReferenceChip
        entityType={entityRef.entityType}
        id={entityRef.id}
        verifyEntity={genericEntity ? verifyEntity : undefined}
        onOpenEntity={genericEntity ? onOpenEntity : undefined}
        rejected={entityRef.entityType === "note" && isNotePathCandidate(entityRef.id) ? <span>{children}</span> : undefined}
      >
        {children}
      </EntityReferenceChip>
    );
  }

  if (chatId) {
    // No open callback or verifier: keep the prose text, no anchor and no
    // `chat://` href, so a public/fallback view can never render a dead link,
    // and a host deployed before a module that passes `verifyChat` degrades to
    // plain text instead of an unverified link. A rejected legacy chat id uses
    // the same inert gray chip as the generic entity reference.
    if (!onOpenChat || !verifyChat) return <span>{children}</span>;
    const chatLabel = `#${chatId}`;
    if (!chatUsable) {
      const title = `${hostReferenceTypeLabel("chat", t)} · ${chatLabel}`;
      return (
        <span className={`${ENTITY_REF_CLASSES} ${ENTITY_REF_INERT_CLASSES}`} title={title} aria-label={title}>
          <span>{chatId}</span>
        </span>
      );
    }
    return (
      <span className="group/path relative inline">
        <a
          {...anchorProps}
          role="link"
          tabIndex={0}
          title={anchorProps.title ?? chatLabel}
          aria-label={anchorProps["aria-label"] ?? chatLabel}
          className={`${anchorProps.className ?? ""} ${PATH_LINK_CLASSES}`.trim()}
          onClick={(event) => {
            event.preventDefault();
            event.stopPropagation();
            onOpenChat(chatId);
          }}
          onKeyDown={(event) => openOnKey(event, () => onOpenChat(chatId))}
        >
          <MarkdownLinkText>{children}</MarkdownLinkText>
        </a>
        <CopyButton text={chatId} label={t("chat.copyChatId")} className={COPY_OVERLAY_CLASSES} />
      </span>
    );
  }

  if (!target || !open) {
    return <a href={href} {...anchorProps}><MarkdownLinkText>{children}</MarkdownLinkText></a>;
  }
  if (!usable) {
    // A verifier rejected the target (missing or outside the workspace): keep
    // the prose text but render no anchor, so nothing navigates to a dead file.
    return <span>{children}</span>;
  }
  return (
    <a
      {...anchorProps}
      href={href}
      title={anchorProps.title ?? label}
      onClick={(event) => {
        event.preventDefault();
        event.stopPropagation();
        open(target);
      }}
    >
      <MarkdownLinkText>{children}</MarkdownLinkText>
    </a>
  );
}
