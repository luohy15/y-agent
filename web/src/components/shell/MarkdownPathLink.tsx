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
import { createContext, useContext, useEffect, useMemo, useState, type AnchorHTMLAttributes, type ReactNode } from "react";
import { CopyButton } from "../chat/messageChrome";
import { useI18n } from "../../i18n";
import type { LocalFileReference } from "../../utils/localFileLinks";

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

export function markdownPathTargetLabel(target: LocalFileReference): string {
  const suffix = typeof target.line === "number"
    ? `:${target.line}${typeof target.column === "number" ? `:${target.column}` : ""}`
    : "";
  return `${target.path}${suffix}`;
}

const PATH_LINK_CLASSES =
  "cursor-pointer text-sol-cyan decoration-dotted underline-offset-2 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sol-cyan";

function useVerifiedTarget(
  target: LocalFileReference | null,
  verify?: MarkdownPathVerifier,
): boolean {
  const label = target ? markdownPathTargetLabel(target) : "";
  const [verification, setVerification] = useState<{ label: string; ok: boolean } | null>(null);

  useEffect(() => {
    if (!verify || !target) return;
    if (verification?.label === label) return;
    let cancelled = false;
    Promise.resolve(verify(target))
      .then((ok) => {
        if (!cancelled) setVerification({ label, ok });
      })
      .catch(() => {
        if (!cancelled) setVerification({ label, ok: false });
      });
    return () => {
      cancelled = true;
    };
  }, [label, target, verify, verification]);

  if (!verify) return Boolean(target);
  return Boolean(target) && verification?.label === label && verification.ok;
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
  /** Inline paths copy their resolved target from a hover/focus affordance. */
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
  copyable = false,
  children,
  rest,
}: MarkdownPathCodeProps) {
  const { t } = useI18n();
  const fenced = useContext(FencedCodeContext);
  // react-markdown's ExtraProps carries the mdast node; it is not a DOM prop.
  const { node: _node, ...domProps } = rest ?? {};
  const target = useMemo(() => {
    if (fenced || className || !resolver || !open) return null;
    return resolver(raw, { allowRelative: true });
  }, [fenced, raw, className, resolver, open]);
  const usable = useVerifiedTarget(target, verify);
  const label = target ? markdownPathTargetLabel(target) : "";

  if (!target || !usable || !open) {
    return <code className={className} {...domProps}>{children}</code>;
  }
  return (
    <span className="group/path inline">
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
        <CopyButton
          text={target.path}
          label={t("file.copyPath")}
          className="ml-1 align-middle opacity-0 transition-opacity group-hover/path:opacity-100 focus-visible:opacity-100 pointer-coarse:opacity-100"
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
  children?: ReactNode;
  /** react-markdown's ExtraProps carries the mdast node; it is not a DOM prop. */
  node?: unknown;
}

/**
 * Markdown-link counterpart: a `[text](./file.md)` never reaches the browser as
 * a file navigation; a resolved local target opens the in-app viewer, anything
 * else keeps the anchor the caller would render.
 */
export function MarkdownPathAnchor({
  href,
  resolver,
  open,
  verify,
  children,
  node: _node,
  ...anchorProps
}: MarkdownPathAnchorProps) {
  const target = useMemo(() => {
    if (!resolver || !open) return null;
    return resolver(href, { allowRelative: false });
  }, [href, resolver, open]);
  const usable = useVerifiedTarget(target, verify);
  const label = target ? markdownPathTargetLabel(target) : "";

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
