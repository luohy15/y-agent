import { useEffect, useRef } from "react";
import { preparePreviewHtml, withPreviewKbdBridge, withPreviewScrollBridge } from "../utils/previewHtml";

export interface HtmlPreviewProps {
  /** Raw HTML source; prepared into a sandboxed srcDoc before mounting. */
  source: string;
  /** Iframe title (accessibility name + document identity). */
  title: string;
  /** Iframe sizing/appearance classes; defaults to the in-app File preview's look. */
  className?: string;
  /** Only the in-app File preview enables the postMessage keyboard-shortcut bridge. */
  keyboardBridge?: boolean;
}

function isRendered(el: HTMLIFrameElement): boolean {
  if (!el.isConnected) return false;
  const rect = el.getBoundingClientRect();
  return rect.width > 0 && rect.height > 0;
}

/**
 * Sandboxed HTML document preview: the one iframe/srcDoc implementation
 * shared by the File module's in-app preview and the public shared-note HTML
 * viewer (todo 3406, extracted from the y-module File surface repaired in
 * todo 3402). Owns preparation, sandbox flags, and srcDoc construction.
 * Exactly `sandbox="allow-scripts"` — never `allow-same-origin`, popup, or
 * top-navigation flags, and never raw host-DOM insertion.
 *
 * Also preserves this iframe's scroll offset across ancestor hide/show
 * transitions (file/chat mode and file-tab switches) through the preview
 * scroll bridge, because display:none plus a layout change can reset it
 * (todo 4803). State is per mounted instance, so each file keeps its own
 * offset; a refresh remounts the preview and starts at the top.
 */
export default function HtmlPreview({ source, title, className, keyboardBridge = false }: HtmlPreviewProps) {
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const scrollYRef = useRef(0);
  const visibleRef = useRef(true);
  const restoringRef = useRef(false);
  const frameIdsRef = useRef<number[]>([]);
  const srcDoc = withPreviewScrollBridge(keyboardBridge ? withPreviewKbdBridge(source) : preparePreviewHtml(source));

  useEffect(() => {
    const el = iframeRef.current;
    if (!el) return;

    const cancelFrames = () => {
      frameIdsRef.current.forEach((id) => cancelAnimationFrame(id));
      frameIdsRef.current = [];
    };

    const restore = () => {
      const y = scrollYRef.current;
      const win = el.contentWindow;
      if (!win || y <= 0) return;
      restoringRef.current = true;
      const send = () => {
        if (!isRendered(el)) return;
        win.postMessage({ __yPreviewScrollRestore: { y } }, "*");
      };
      // Wait two frames so a reveal with a changed layout box has settled
      // before re-applying the saved offset.
      const r1 = requestAnimationFrame(() => {
        send();
        const r2 = requestAnimationFrame(() => {
          send();
          restoringRef.current = false;
        });
        frameIdsRef.current.push(r2);
      });
      frameIdsRef.current.push(r1);
    };

    const syncVisibility = () => {
      const visible = isRendered(el);
      if (visible === visibleRef.current) return;
      visibleRef.current = visible;
      if (visible) {
        restore();
      } else {
        restoringRef.current = false;
        cancelFrames();
      }
    };

    const resizeObserver = typeof ResizeObserver !== "undefined" ? new ResizeObserver(syncVisibility) : null;
    const intersectionObserver = typeof IntersectionObserver !== "undefined" ? new IntersectionObserver(syncVisibility, { threshold: 0 }) : null;
    resizeObserver?.observe(el);
    intersectionObserver?.observe(el);
    syncVisibility();
    return () => {
      resizeObserver?.disconnect();
      intersectionObserver?.disconnect();
      cancelFrames();
    };
  }, []);

  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      const el = iframeRef.current;
      if (!el || event.source !== el.contentWindow) return;
      const data = event.data as { __yPreviewScroll?: { y?: unknown } } | null;
      if (!data || typeof data !== "object" || !data.__yPreviewScroll) return;
      const y = data.__yPreviewScroll.y;
      if (typeof y !== "number" || !Number.isFinite(y)) return;
      // Hidden iframes report 0 after display:none collapses their viewport;
      // ignore that so the saved offset survives, but accept a late positive
      // report from just before the hide.
      if (!isRendered(el) && y === 0) return;
      if (restoringRef.current) return;
      scrollYRef.current = y;
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, []);

  return (
    <iframe
      ref={iframeRef}
      sandbox="allow-scripts"
      srcDoc={srcDoc}
      title={title}
      className={className ?? "w-full h-full border-0 bg-white"}
    />
  );
}
