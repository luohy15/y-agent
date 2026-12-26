import { useEffect, useRef, useState, type CSSProperties, type MouseEvent, type ReactNode, type RefObject } from "react";
import { useReaderLayout } from "../../host/readerLayout";

export interface MarkdownBodyHeading {
  text: string;
  id: string;
  level: number;
}

export interface MarkdownBodyPreviewProps {
  children?: ReactNode;
  metadata?: ReactNode;
  headings: MarkdownBodyHeading[];
  articleClassName: string;
  rootClassName?: string;
  articleRef?: RefObject<HTMLDivElement | null>;
  tocItemClassName?: (level: number) => string;
}

function defaultTocItemClassName(level: number): string {
  return level === 3 ? "pl-3" : "";
}

// Expanded reader layout (todo 4635): the body reads as a centred, bounded
// document column instead of running the full window width. The class goes on
// the article (its direct block children are bounded in style.css), not on a
// wrapper element: the compact DOM and typography's direct-child rules
// (`> :first-child`, `> ul > li p`, …) stay exactly as they were, toggling still
// only changes classes, and the article remains the full-width scroll container
// so the scrollbar sits beside the TOC.
const EXPANDED_COLUMN_CLASS = "y-markdown-reader-column";

// A heading becomes the active TOC entry once its top is within this many px of
// the article's (scroll container) top edge.
const ACTIVE_HEADING_OFFSET_PX = 96;

function findHeadingNode(root: ParentNode, id: string): Element | null {
  if (typeof CSS !== "undefined" && typeof CSS.escape === "function") {
    return root.querySelector(`#${CSS.escape(id)}`);
  }
  return Array.from(root.querySelectorAll("[id]")).find((node) => node.id === id) ?? null;
}

function MarkdownToc({
  headings,
  articleRef,
  itemClassName,
  onSelect,
  activeId = null,
  expanded = false,
  compact = false,
}: {
  headings: MarkdownBodyHeading[];
  articleRef: RefObject<HTMLDivElement | null>;
  itemClassName: (level: number) => string;
  onSelect?: () => void;
  activeId?: string | null;
  expanded?: boolean;
  compact?: boolean;
}) {
  return (
    <ul className={compact ? undefined : "space-y-1"}>
      {headings.map((heading) => {
        const active = expanded && activeId === heading.id;
        const common = {
          href: `#${heading.id}`,
          "aria-current": active ? ("location" as const) : undefined,
          onClick: (event: MouseEvent<HTMLAnchorElement>) => {
            event.preventDefault();
            const root = articleRef.current ?? document;
            const target = findHeadingNode(root, heading.id);
            target?.scrollIntoView({ block: "start" });
            onSelect?.();
          },
        };
        if (compact) {
          return (
            <li key={heading.id}>
              <a
                {...common}
                className={`y-toc-row ${itemClassName(heading.level)}${active ? " text-sol-blue font-medium" : ""}`}
              >
                {heading.text}
              </a>
            </li>
          );
        }
        return (
          <li key={heading.id} className={itemClassName(heading.level)}>
            <a
              {...common}
              className={`text-xs no-underline block cursor-pointer ${expanded ? "break-words" : "truncate"} ${active ? "text-sol-blue font-medium" : "text-sol-base0 hover:text-sol-blue"}`}
            >
              {heading.text}
            </a>
          </li>
        );
      })}
    </ul>
  );
}

function TocIcon({ size }: { size: number }) {
  return (
    <svg xmlns="http://www.w3.org/2000/svg" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <line x1="8" y1="6" x2="21" y2="6" /><line x1="8" y1="12" x2="21" y2="12" /><line x1="8" y1="18" x2="21" y2="18" />
      <line x1="3" y1="6" x2="3.01" y2="6" /><line x1="3" y1="12" x2="3.01" y2="12" /><line x1="3" y1="18" x2="3.01" y2="18" />
    </svg>
  );
}

export default function MarkdownBodyPreview({
  children,
  metadata,
  headings,
  articleClassName,
  rootClassName = "flex h-full relative",
  articleRef: articleRefProp,
  tocItemClassName = defaultTocItemClassName,
}: MarkdownBodyPreviewProps) {
  const internalRef = useRef<HTMLDivElement | null>(null);
  const articleRef = articleRefProp ?? internalRef;
  const [tocOpen, setTocOpen] = useState(false);
  const [tocCollapsed, setTocCollapsed] = useState(() => localStorage.getItem("markdownTocCollapsed") === "true");
  const { expanded } = useReaderLayout();
  const [activeHeadingId, setActiveHeadingId] = useState<string | null>(null);

  // Escape closes the shared tablet/mobile TOC popover (todo 5091).
  useEffect(() => {
    if (!tocOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setTocOpen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [tocOpen]);

  // Expanded TOC follows the article's own scroll position (the article is the
  // scroll container in both callers). Passive listener + rAF coalescing; the
  // compact view keeps no highlight, so this effect is a no-op when collapsed.
  useEffect(() => {
    if (!expanded || headings.length === 0) {
      setActiveHeadingId(null);
      return;
    }
    const article = articleRef.current;
    if (!article) return;
    let frame = 0;
    // FileViewer keeps inactive file tabs mounted under display:none (and other
    // surfaces may mount the reader with no box). There every rect reads 0, so
    // "last heading within the offset" would wrongly win. Measure only when the
    // article has a layout box; a ResizeObserver rebuilds as soon as it gets one
    // (tab re-activation, panel reveal), and the captured load listener covers
    // image loads that shift heading positions without a scroll or an article
    // resize. The rAF coalescing keeps repeated observer/scroll bursts cheap.
    const hasLayoutBox = () => article.clientHeight > 0 && article.offsetParent !== null;
    const updateActiveHeading = () => {
      frame = 0;
      if (!hasLayoutBox()) return;
      const articleTop = article.getBoundingClientRect().top;
      let next: string | null = headings[0]?.id ?? null;
      for (const heading of headings) {
        const node = findHeadingNode(article, heading.id);
        if (!node) continue;
        if (node.getBoundingClientRect().top - articleTop > ACTIVE_HEADING_OFFSET_PX) break;
        next = heading.id;
      }
      // A short trailing section never reaches the top edge, so at the document
      // bottom the last heading is current. Only when the article really
      // scrolls; a page that fits entirely keeps its first section highlighted.
      const scrollable = article.scrollHeight - article.clientHeight > 2;
      if (scrollable && article.scrollTop + article.clientHeight >= article.scrollHeight - 2) {
        next = headings[headings.length - 1]?.id ?? next;
      }
      setActiveHeadingId(next);
    };
    const schedule = () => {
      if (frame === 0) frame = window.requestAnimationFrame(updateActiveHeading);
    };
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(schedule);
    observer?.observe(article);
    article.addEventListener("scroll", schedule, { passive: true });
    // Image (and other resource) loads shift heading positions without a scroll
    // and without resizing the article itself, so catch their captured events.
    article.addEventListener("load", schedule, true);
    updateActiveHeading();
    return () => {
      article.removeEventListener("scroll", schedule);
      article.removeEventListener("load", schedule, true);
      observer?.disconnect();
      if (frame !== 0) window.cancelAnimationFrame(frame);
    };
  }, [expanded, headings, articleRef]);

  // Expanded layout is centred on the page, not on the area left of the TOC: the
  // article reserves the rendered TOC width on its left as a transparent border
  // (inside its border-box), so its content box is symmetric about the page
  // centre. The reserve tracks the TOC state (w-60 expanded, w-8 rail), so
  // expanding or collapsing the TOC never moves the column, and the column can
  // only shrink inside that box, so the TOC never covers body text. When the
  // page cannot hold 46rem plus that reserve, style.css swaps the desktop TOC for
  // the tablet popover and drops the reserve, so the body keeps its measure and
  // the page centre instead of being squeezed. The width transition is dropped
  // while expanded so the reserve and the TOC width cannot disagree mid-animation.
  const tocReserve = tocCollapsed ? "2rem" : "15rem";
  const rootStyle = expanded && headings.length > 0
    ? ({ "--reader-toc-reserve": tocReserve } as CSSProperties)
    : undefined;

  return (
    <div
      className={expanded ? `${rootClassName} y-markdown-reader-expanded` : rootClassName}
      style={rootStyle}
    >
      <div
        ref={(node) => { articleRef.current = node; }}
        className={expanded ? `${articleClassName} ${EXPANDED_COLUMN_CLASS}` : articleClassName}
      >
        {metadata}
        {children}
      </div>
      {headings.length > 0 && (
        <nav className={`y-markdown-toc-desktop flex-col shrink-0 border-l border-sol-base02 ${expanded ? "" : "transition-all duration-200"} ${tocCollapsed ? "w-8" : expanded ? "w-60" : "w-48"}`} data-testid="toc-desktop">
          <button
            type="button"
            onClick={() => setTocCollapsed((value) => {
              const next = !value;
              localStorage.setItem("markdownTocCollapsed", String(next));
              return next;
            })}
            className="p-2 text-sol-base01 hover:text-sol-base0 cursor-pointer text-xs shrink-0"
            title={tocCollapsed ? "Expand TOC" : "Collapse TOC"}
          >
            {tocCollapsed ? "◀" : "▶"}
          </button>
          {!tocCollapsed && (
            <div className="overflow-y-auto px-3 pb-3">
              <div className="text-xs text-sol-base01 mb-2">Contents</div>
              <MarkdownToc headings={headings} articleRef={articleRef} itemClassName={tocItemClassName} activeId={activeHeadingId} expanded={expanded} />
            </div>
          )}
        </nav>
      )}
      {headings.length > 0 && (
        <div className="y-markdown-toc-tablet" data-testid="toc-tablet">
          <button type="button" onClick={() => setTocOpen((value) => !value)} className="y-toc-trigger y-toc-trigger--tablet" title="Table of contents" aria-label="Table of contents" aria-expanded={tocOpen}>
            <TocIcon size={16} />
          </button>
          {tocOpen && (
            <>
              <div className="fixed inset-0 z-40" onClick={() => setTocOpen(false)} />
              <nav className="y-toc-panel y-toc-panel--tablet" aria-label="Table of contents">
                <div className="y-toc-heading">Contents</div>
                <MarkdownToc headings={headings} articleRef={articleRef} itemClassName={tocItemClassName} onSelect={() => setTocOpen(false)} activeId={activeHeadingId} expanded={expanded} compact />
              </nav>
            </>
          )}
        </div>
      )}
      {headings.length > 0 && (
        <div className="y-markdown-toc-mobile" data-testid="toc-mobile">
          <button type="button" onClick={() => setTocOpen((value) => !value)} className="y-toc-trigger y-toc-trigger--mobile" title="Table of contents" aria-label="Table of contents" aria-expanded={tocOpen}>
            <TocIcon size={18} />
          </button>
          {tocOpen && (
            <>
              <div className="fixed inset-0 z-40" onClick={() => setTocOpen(false)} />
              <nav className="y-toc-panel y-toc-panel--mobile" aria-label="Table of contents">
                <div className="y-toc-heading">Contents</div>
                <MarkdownToc headings={headings} articleRef={articleRef} itemClassName={tocItemClassName} onSelect={() => setTocOpen(false)} activeId={activeHeadingId} expanded={expanded} compact />
              </nav>
            </>
          )}
        </div>
      )}
    </div>
  );
}
