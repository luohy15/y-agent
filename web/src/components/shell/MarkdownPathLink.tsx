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
// so no `chat://` href ever reaches the DOM.
import { createContext, useContext, useEffect, useMemo, useState, type AnchorHTMLAttributes, type ReactNode } from "react";
import { CopyButton } from "../chat/messageChrome";
import { useI18n } from "../../i18n";
import type { LocalFileReference } from "../../utils/localFileLinks";
import { isChatId, parseChatHref } from "../../utils/chatLinks";

/** Marks the `<code>` elements rendered inside a fenced block. A fenced block
 * may have no language class (` ``` `), so the class alone cannot tell inline
 * code from a block; the `pre` renderer supplies this instead (todo 4719). */
const FencedCodeContext = createContext(false);

/** Wrap the children of a Markdown `pre` renderer so no fenced block is ever
 * scanned for paths. */
export function MarkdownFencedBlock({ children }: { children?: ReactNode }) {
  return <FencedCodeContext.Provider value={true}>{children}</FencedCodeContext.Provider>;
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

export function markdownPathTargetLabel(target: LocalFileReference): string {
  const suffix = typeof target.line === "number"
    ? `:${target.line}${typeof target.column === "number" ? `:${target.column}` : ""}`
    : "";
  return `${target.path}${suffix}`;
}

const PATH_LINK_CLASSES =
  "cursor-pointer text-sol-cyan decoration-dotted underline-offset-2 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sol-cyan";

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
function useVerifiedTargetKey<T>(
  value: T | null,
  label: string,
  verify?: (value: T) => boolean | Promise<boolean>,
): boolean {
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

  if (!verify) return value !== null;
  return value !== null && verification?.label === label && verification.ok;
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
   * `verifyChat` / `onOpenChat` (contract v41, todo 4730). */
  chatId?: string;
  onOpenChat?: (chatId: string) => void;
  verifyChat?: MarkdownChatVerifier;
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
  copyable = false,
  children,
  rest,
}: MarkdownPathCodeProps) {
  const { t } = useI18n();
  const fenced = useContext(FencedCodeContext);
  // react-markdown's ExtraProps carries the mdast node; it is not a DOM prop.
  // The remark plugin's `data-chat-id` marker is leaf input only: never let it
  // reach the DOM, in the linked or the fallback state (todo 4730 round 2).
  const { node: _node, "data-chat-id": _chatIdMarker, ...domProps } = rest ?? {};
  const chatTarget = !fenced && !className && chatId && isChatId(chatId) ? chatId : null;
  const chatUsable = useVerifiedTargetKey(chatTarget, chatTarget ?? "", verifyChat);
  const target = useMemo(() => {
    if (chatTarget || fenced || className || !resolver || !open) return null;
    return resolver(raw, { allowRelative: true });
  }, [chatTarget, fenced, raw, className, resolver, open]);
  const usable = useVerifiedPathTarget(target, verify);
  const label = target ? markdownPathTargetLabel(target) : "";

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
          className={`${className ?? ""} ${PATH_LINK_CLASSES}`.trim()}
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

  if (!target || !usable || !open) {
    return <code className={className} {...domProps}>{children}</code>;
  }
  return (
    <span className="group/path relative inline">
      <code
        {...domProps}
        role="link"
        tabIndex={0}
        title={label}
        aria-label={label}
        className={`${className ?? ""} ${PATH_LINK_CLASSES}`.trim()}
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
  children,
  node: _node,
  ...anchorProps
}: MarkdownPathAnchorProps) {
  const { t } = useI18n();
  const chatId = parseChatHref(href);
  const chatUsable = useVerifiedTargetKey(chatId, chatId ?? "", verifyChat);
  const target = useMemo(() => {
    if (chatId || !resolver || !open) return null;
    return resolver(href, { allowRelative: false });
  }, [chatId, href, resolver, open]);
  const usable = useVerifiedPathTarget(target, verify);
  const label = target ? markdownPathTargetLabel(target) : "";

  if (chatId) {
    // No open callback, no verifier or a rejected id: keep the prose text, no
    // anchor and no `chat://` href, so a public/fallback view can never render a
    // dead link, and a host deployed before a module that passes `verifyChat`
    // degrades to plain text instead of an unverified link.
    if (!onOpenChat || !verifyChat || !chatUsable) return <span>{children}</span>;
    const chatLabel = `#${chatId}`;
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
          {children}
        </a>
        <CopyButton text={chatId} label={t("chat.copyChatId")} className={COPY_OVERLAY_CLASSES} />
      </span>
    );
  }

  if (!target || !open) {
    return <a href={href} {...anchorProps}>{children}</a>;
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
      {children}
    </a>
  );
}
