import { useEffect, useState, useRef, useCallback } from "react";
import { LazyPatchDiff as PatchDiff } from "./lazyHeavy";
import { API, authFetch } from "../api";
import { useI18n } from "../i18n";
import { useDiffWrap } from "../hooks/useDiffWrap";
import { DIFF_TAB_SIZE, diffViewerOptions } from "../utils/diffPreferences";

interface DiffViewerProps {
  filePath: string;
  vmName?: string | null;
  workDir?: string;
  /** Reveal the right Diff panel ("back to changes") when the target is gone. */
  onOpenDiffList?: () => void;
}

/** Why a diff cannot be shown; anything unknown reads as a load failure. */
type DiffUnavailableReason = "worktree" | "missing" | "load";

interface MarkerBlock {
  startRatio: number;
  endRatio: number;
}

const MINIMAP_WIDTH = 30;
const COL_WIDTH = 8;
const COL_GAP = 1;
/** Fallback silence that ends a scroll gesture without a `scrollend` event. */
const SCROLL_IDLE_MS = 150;

function mergeIntoBlocks(ratios: number[], lineHeight: number): MarkerBlock[] {
  if (ratios.length === 0) return [];
  const sorted = [...ratios].sort((a, b) => a - b);
  const blocks: MarkerBlock[] = [];
  let start = sorted[0];
  let end = sorted[0] + lineHeight;

  for (let i = 1; i < sorted.length; i++) {
    if (sorted[i] <= end + lineHeight * 0.1) {
      end = sorted[i] + lineHeight;
    } else {
      blocks.push({ startRatio: start, endRatio: end });
      start = sorted[i];
      end = sorted[i] + lineHeight;
    }
  }
  blocks.push({ startRatio: start, endRatio: end });
  return blocks;
}

function findShadowRoot(container: HTMLElement): HTMLElement | ShadowRoot {
  if (container.querySelector("[data-line-type]")) return container;
  const elements = container.querySelectorAll("*");
  for (const el of elements) {
    if (el.shadowRoot) return el.shadowRoot;
  }
  return container;
}

function getTopRelativeTo(el: Element, container: HTMLElement): number {
  let top = 0;
  let current: HTMLElement | null = el as HTMLElement;
  while (current && current !== container) {
    top += current.offsetTop;
    current = current.offsetParent as HTMLElement | null;
  }
  return top;
}

function ScrollbarMarkers({ containerRef }: { containerRef: React.RefObject<HTMLDivElement | null> }) {
  const [deletionBlocks, setDeletionBlocks] = useState<MarkerBlock[]>([]);
  const [additionBlocks, setAdditionBlocks] = useState<MarkerBlock[]>([]);
  const [cursorRatio, setCursorRatio] = useState<number | null>(null);
  const viewportBarRef = useRef<HTMLDivElement>(null);
  // Resolved render scope (shadow root, or the container when it renders in the
  // light DOM). Resolved once per mount and again only when it goes stale.
  const scopeRef = useRef<HTMLElement | ShadowRoot | null>(null);
  // Cached geometry so the scroll path never forces a layout read.
  const metricsRef = useRef({ scrollHeight: 0, clientHeight: 0 });
  const viewportRafRef = useRef(0);
  const recalcRafRef = useRef(0);
  // Scroll-idle gate: a recompute requested while the gesture is live is held
  // until it settles, so the O(lines) scan and its setState never run inside it.
  const scrollingRef = useRef(false);
  const deferredRecalcRef = useRef(false);
  const idleTimerRef = useRef(0);

  // The viewport bar is written straight to the DOM: driving it through React
  // state re-rendered the whole minimap at scroll frequency (todo 4696 round 2).
  const paintViewport = useCallback(() => {
    const container = containerRef.current;
    const bar = viewportBarRef.current;
    const metrics = metricsRef.current;
    if (!container || !bar || metrics.scrollHeight === 0) return;
    bar.style.top = `${(container.scrollTop / metrics.scrollHeight) * 100}%`;
    bar.style.height = `${(metrics.clientHeight / metrics.scrollHeight) * 100}%`;
  }, [containerRef]);

  const paintViewportSoon = useCallback(() => {
    if (viewportRafRef.current !== 0) return;
    viewportRafRef.current = requestAnimationFrame(() => {
      viewportRafRef.current = 0;
      paintViewport();
    });
  }, [paintViewport]);

  const recalculate = useCallback(() => {
    const container = containerRef.current;
    if (!container) return;

    const scrollHeight = container.scrollHeight;
    if (scrollHeight === 0) return;
    metricsRef.current = { scrollHeight, clientHeight: container.clientHeight };
    paintViewport();

    const scope = scopeRef.current;
    if (!scope) return;

    const additionRatios: number[] = [];
    const deletionRatios: number[] = [];
    let sampleLineHeight = 0;

    scope.querySelectorAll("[data-line-type='change-addition']").forEach((el) => {
      additionRatios.push(getTopRelativeTo(el, container) / scrollHeight);
      if (!sampleLineHeight) sampleLineHeight = (el as HTMLElement).offsetHeight / scrollHeight;
    });
    scope.querySelectorAll("[data-line-type='change-deletion']").forEach((el) => {
      deletionRatios.push(getTopRelativeTo(el, container) / scrollHeight);
      if (!sampleLineHeight) sampleLineHeight = (el as HTMLElement).offsetHeight / scrollHeight;
    });

    if (!sampleLineHeight) sampleLineHeight = 20 / scrollHeight;

    setDeletionBlocks(mergeIntoBlocks(deletionRatios, sampleLineHeight));
    setAdditionBlocks(mergeIntoBlocks(additionRatios, sampleLineHeight));

    // Find selected/hovered line for cursor column
    const selected = scope.querySelector("[data-selected-line]");
    setCursorRatio(selected ? getTopRelativeTo(selected, container) / scrollHeight : null);
  }, [containerRef, paintViewport]);

  // One frame-coalesced recompute shared by every observer below. A request
  // that arrives during a live scroll gesture is deferred to the end of it.
  const schedule = useCallback(() => {
    if (scrollingRef.current) {
      deferredRecalcRef.current = true;
      return;
    }
    if (recalcRafRef.current !== 0) return;
    recalcRafRef.current = requestAnimationFrame(() => {
      recalcRafRef.current = 0;
      // The gesture may have started after this frame was requested.
      if (scrollingRef.current) {
        deferredRecalcRef.current = true;
        return;
      }
      recalculate();
    });
  }, [recalculate]);

  // Track scroll for the viewport indicator. Nothing expensive may run per
  // scroll event: one coalesced frame, then a direct style write. `scrollend`
  // settles the gesture; without it a short silence does.
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const hasScrollEnd = "onscrollend" in window;

    const settle = () => {
      if (idleTimerRef.current !== 0) {
        window.clearTimeout(idleTimerRef.current);
        idleTimerRef.current = 0;
      }
      if (!scrollingRef.current) return;
      scrollingRef.current = false;
      if (deferredRecalcRef.current) {
        deferredRecalcRef.current = false;
        schedule();
      }
    };

    const hold = () => {
      scrollingRef.current = true;
      if (hasScrollEnd) return;
      if (idleTimerRef.current !== 0) window.clearTimeout(idleTimerRef.current);
      idleTimerRef.current = window.setTimeout(settle, SCROLL_IDLE_MS);
    };

    const onScroll = () => {
      paintViewportSoon();
      hold();
    };

    container.addEventListener("scroll", onScroll, { passive: true });
    if (hasScrollEnd) container.addEventListener("scrollend", settle);
    return () => {
      container.removeEventListener("scroll", onScroll);
      if (hasScrollEnd) container.removeEventListener("scrollend", settle);
      if (idleTimerRef.current !== 0) {
        window.clearTimeout(idleTimerRef.current);
        idleTimerRef.current = 0;
      }
      scrollingRef.current = false;
      deferredRecalcRef.current = false;
      if (viewportRafRef.current !== 0) {
        cancelAnimationFrame(viewportRafRef.current);
        viewportRafRef.current = 0;
      }
    };
  }, [containerRef, paintViewportSoon, schedule]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    let shadowObserver: MutationObserver | null = null;
    let lastWidth = container.clientWidth;
    let widthKnown = false;

    const observeScope = (scope: HTMLElement | ShadowRoot) => {
      shadowObserver?.disconnect();
      shadowObserver = new MutationObserver(schedule);
      shadowObserver.observe(scope, { childList: true, subtree: true });
    };

    // The cached scope is only re-resolved when it actually went away, so the
    // host mutation callback never rescans the tree.
    const refreshScope = () => {
      const scope = scopeRef.current;
      const alive =
        scope === container
          ? container.querySelector("[data-line-type]") !== null
          : scope instanceof ShadowRoot
            ? scope.host.isConnected
            : false;
      if (alive) return;
      const next = findShadowRoot(container);
      if (next === scope) return;
      scopeRef.current = next;
      observeScope(next);
    };

    const initialScope = scopeRef.current ?? findShadowRoot(container);
    scopeRef.current = initialScope;
    observeScope(initialScope);

    // The library renders into the scope during commit, but the first frame is
    // still scheduled here so a diff mounted with no further mutation paints.
    schedule();

    const resizeObserver = new ResizeObserver(() => {
      const width = container.clientWidth;
      // Never force a content layout here by measuring the document height:
      // the cached height is enough to repaint the bar, and any real height
      // change is followed by a recompute below.
      metricsRef.current.clientHeight = container.clientHeight;
      paintViewport();
      // Only a width change can reflow wrapped lines; height-only resizes (the
      // tablet dynamic viewport during a scroll) just move the viewport bar.
      // The first observation always computes the blocks once.
      if (widthKnown && width === lastWidth) return;
      widthKnown = true;
      lastWidth = width;
      schedule();
    });
    resizeObserver.observe(container);

    // Host-side observer watches only the container's own child list; the
    // shadow observer above already covers the rendered rows. `subtree` here
    // would walk the whole diff tree on every mutation.
    const hostObserver = new MutationObserver(() => {
      refreshScope();
      schedule();
    });
    hostObserver.observe(container, { childList: true });

    return () => {
      resizeObserver.disconnect();
      hostObserver.disconnect();
      shadowObserver?.disconnect();
      if (recalcRafRef.current !== 0) {
        cancelAnimationFrame(recalcRafRef.current);
        recalcRafRef.current = 0;
      }
    };
  }, [containerRef, recalculate, paintViewport, schedule]);

  const handleClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const container = containerRef.current;
    if (!container) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const ratio = (e.clientY - rect.top) / rect.height;
    container.scrollTop = ratio * container.scrollHeight - container.clientHeight / 2;
  };

  const MIN_HEIGHT = 3;
  const col1Left = 2;
  const col2Left = col1Left + COL_WIDTH + COL_GAP;
  const col3Left = col2Left + COL_WIDTH + COL_GAP;

  return (
    <div
      onClick={handleClick}
      style={{
        position: "absolute",
        right: 0,
        top: 0,
        width: `${MINIMAP_WIDTH}px`,
        height: "100%",
        cursor: "pointer",
        zIndex: 10,
        backgroundColor: "rgba(0, 43, 54, 0.5)",
      }}
    >
      {/* Viewport indicator — white translucent bar spanning all 3 columns.
          `top` and `height` are painted imperatively (paintViewport); the
          initial values only cover the frame before the first paint. */}
      <div
        ref={viewportBarRef}
        style={{
          position: "absolute",
          left: 0,
          width: "100%",
          top: 0,
          height: "100%",
          backgroundColor: "rgba(147, 161, 161, 0.15)",
          borderTop: "1px solid rgba(147, 161, 161, 0.3)",
          borderBottom: "1px solid rgba(147, 161, 161, 0.3)",
          pointerEvents: "none",
        }}
      />

      {/* Column 1: Current selection cursor */}
      {cursorRatio !== null && (
        <div
          style={{
            position: "absolute",
            left: `${col1Left}px`,
            top: `${cursorRatio * 100}%`,
            width: `${COL_WIDTH}px`,
            height: `${MIN_HEIGHT}px`,
            backgroundColor: "rgba(181, 137, 0, 0.8)",
          }}
        />
      )}

      {/* Column 2: Deletions (red) */}
      {deletionBlocks.map((b, i) => (
        <div
          key={`d${i}`}
          style={{
            position: "absolute",
            left: `${col2Left}px`,
            top: `${b.startRatio * 100}%`,
            width: `${COL_WIDTH}px`,
            minHeight: `${MIN_HEIGHT}px`,
            height: `${(b.endRatio - b.startRatio) * 100}%`,
            backgroundColor: "rgba(206, 71, 64, 0.65)",
          }}
        />
      ))}

      {/* Column 3: Additions (green) */}
      {additionBlocks.map((b, i) => (
        <div
          key={`a${i}`}
          style={{
            position: "absolute",
            left: `${col3Left}px`,
            top: `${b.startRatio * 100}%`,
            width: `${COL_WIDTH}px`,
            minHeight: `${MIN_HEIGHT}px`,
            height: `${(b.endRatio - b.startRatio) * 100}%`,
            backgroundColor: "rgba(80, 158, 47, 0.65)",
          }}
        />
      ))}
    </div>
  );
}

export default function DiffViewer({ filePath, vmName, workDir, onOpenDiffList }: DiffViewerProps) {
  const { t } = useI18n();
  const { wrap } = useDiffWrap();
  const [diff, setDiff] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  // The API reports whether the target is still diffable (todo 4701): a deleted
  // worktree / file must read as "unavailable", not as an empty patch or an
  // internal "unknown tab".
  const [unavailable, setUnavailable] = useState<DiffUnavailableReason | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const vmQuery = (vmName ? `&vm_name=${encodeURIComponent(vmName)}` : "") + (workDir ? `&work_dir=${encodeURIComponent(workDir)}` : "");

  useEffect(() => {
    setLoading(true);
    setUnavailable(null);
    setDiff(null);
    authFetch(`${API}/api/git/diff?path=${encodeURIComponent(filePath)}${vmQuery}`, { cache: "no-store" })
      .then((res) => {
        if (!res.ok) throw new Error("Failed to fetch diff");
        return res.json();
      })
      .then((data) => {
        setDiff(data.diff || "");
        if (data.available === false) {
          const reason = data.reason === "worktree" || data.reason === "missing" ? data.reason : "load";
          setUnavailable(reason);
        }
        setLoading(false);
      })
      .catch(() => {
        setUnavailable("load");
        setLoading(false);
      });
  }, [filePath, vmQuery]);

  if (loading) {
    return <p className="text-sol-base01 italic text-sm p-3">{t("diff.loading")}</p>;
  }
  if (unavailable) {
    return (
      <div className="h-full flex flex-col items-start gap-2 p-4">
        <p className="text-sol-base1 text-sm">{t("diff.unavailable")}</p>
        <p className="text-sol-base01 italic text-sm">
          {unavailable === "worktree"
            ? t("diff.unavailableWorktree")
            : unavailable === "missing"
            ? t("diff.unavailableMissing")
            : t("diff.unavailableLoadFailed")}
        </p>
        {onOpenDiffList && (
          <button
            type="button"
            onClick={onOpenDiffList}
            className="text-sol-blue hover:text-sol-base1 text-sm cursor-pointer"
          >
            {t("diff.backToList")}
          </button>
        )}
      </div>
    );
  }
  if (!diff) {
    return <p className="text-sol-base01 text-sm p-3">{t("git.noChanges")}</p>;
  }

  return (
    <div className="h-full flex">
      <div
        ref={containerRef}
        className={`h-full min-w-0 flex-1 ${wrap ? "overflow-y-auto overflow-x-hidden" : "overflow-auto"}`}
        style={{
          paddingRight: `${MINIMAP_WIDTH}px`,
          // Ask the browser to rasterize the scrolling contents up front, keep
          // scroll anchoring off the wrapped rows, and stop the gesture from
          // chaining out of the panel (todo 4696 round 3).
          willChange: "scroll-position",
          overflowAnchor: "none",
          overscrollBehavior: "contain",
        }}
      >
        {/* The library only appends its unsafeCSS <style> node and never
            removes it when the option goes away, so dropping the wrap-only
            override needs a remount; otherwise scroll mode would keep static
            line numbers. */}
        <PatchDiff
          patch={diff}
          key={wrap ? "wrap" : "scroll"}
          options={diffViewerOptions(wrap)}
          style={{ "--diffs-tab-size": String(DIFF_TAB_SIZE) } as React.CSSProperties}
        />
      </div>
      <ScrollbarMarkers containerRef={containerRef} />
    </div>
  );
}
