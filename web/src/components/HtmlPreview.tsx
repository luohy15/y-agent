import { useCallback, useEffect, useRef, useState } from "react";
import { useI18n } from "../i18n";
import { isHtmlPreviewIframeRendered as isRendered, registerHtmlPreviewFindTarget } from "../utils/htmlPreviewFindTargets";
import { preparePreviewHtml, withPreviewFindBridge, withPreviewKbdBridge, withPreviewScrollBridge, withPreviewThemeBridge, type PreviewTheme } from "../utils/previewHtml";
import { getPreviewShortcutState, subscribePreviewShortcutState, type PreviewShortcutState } from "../utils/previewShortcutPolicy";

function readPreviewTheme(): PreviewTheme {
  return document.documentElement.dataset.theme === "solarized-dark" ? "solarized-dark" : "solarized-light";
}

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
  const { t } = useI18n();
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const scrollYRef = useRef(0);
  const visibleRef = useRef(true);
  const restoringRef = useRef(false);
  const frameIdsRef = useRef<number[]>([]);
  const [findOpen, setFindOpen] = useState(false);
  const [findQuery, setFindQuery] = useState("");
  const [findResult, setFindResult] = useState<{ query: string; total: number; current: number } | null>(null);
  const findOpenRef = useRef(false);
  const findQueryRef = useRef("");
  const findInputRef = useRef<HTMLInputElement | null>(null);
  const srcDoc = withPreviewThemeBridge(
    withPreviewScrollBridge(
      keyboardBridge ? withPreviewFindBridge(withPreviewKbdBridge(source)) : preparePreviewHtml(source),
    ),
  );

  const [previewTheme, setPreviewTheme] = useState<PreviewTheme>(readPreviewTheme);
  const [shortcutState, setShortcutState] = useState<PreviewShortcutState>(getPreviewShortcutState);

  useEffect(() => {
    const root = document.documentElement;
    const sync = () => setPreviewTheme(readPreviewTheme());
    sync();
    const observer = new MutationObserver(sync);
    observer.observe(root, { attributes: true, attributeFilter: ["data-theme"] });
    return () => observer.disconnect();
  }, []);

  useEffect(() => subscribePreviewShortcutState(setShortcutState), []);

  const sendPreviewTheme = useCallback((theme: PreviewTheme) => {
    const win = iframeRef.current?.contentWindow;
    if (!win) return;
    win.postMessage({ __yPreviewTheme: { theme } }, "*");
  }, []);

  useEffect(() => {
    sendPreviewTheme(previewTheme);
  }, [previewTheme, sendPreviewTheme]);

  const sendShortcutState = useCallback((state: PreviewShortcutState) => {
    const win = iframeRef.current?.contentWindow;
    if (!win) return;
    win.postMessage({ __yPreviewShortcutState: { numberTabs: state.numberTabs } }, "*");
  }, []);

  useEffect(() => {
    if (!keyboardBridge) return;
    sendShortcutState(shortcutState);
  }, [keyboardBridge, shortcutState, sendShortcutState]);

  const postFindMessage = useCallback((message: Record<string, unknown>) => {
    const win = iframeRef.current?.contentWindow;
    if (!win) return;
    win.postMessage({ __yPreviewFind: message }, "*");
  }, []);

  const sendQuery = useCallback(
    (query: string) => {
      findQueryRef.current = query;
      postFindMessage({ type: "query", query });
    },
    [postFindMessage],
  );

  const sendStep = useCallback(
    (delta: number) => {
      postFindMessage({ type: "step", delta });
    },
    [postFindMessage],
  );

  const sendClear = useCallback(() => {
    postFindMessage({ type: "clear" });
  }, [postFindMessage]);

  const openFind = useCallback(() => {
    if (findOpenRef.current) {
      findInputRef.current?.focus();
      findInputRef.current?.select();
      return;
    }
    findOpenRef.current = true;
    setFindOpen(true);
  }, []);

  const hideFind = useCallback(
    (focusIframe: boolean) => {
      findOpenRef.current = false;
      setFindOpen(false);
      setFindResult(null);
      sendClear();
      if (focusIframe) iframeRef.current?.focus();
    },
    [sendClear],
  );

  const closeFind = useCallback(() => {
    hideFind(true);
  }, [hideFind]);

  useEffect(() => {
    if (!keyboardBridge) return;
    const el = iframeRef.current;
    if (!el) return;
    return registerHtmlPreviewFindTarget({ iframe: el, openFind });
  }, [keyboardBridge, openFind]);

  useEffect(() => {
    if (!findOpen) return;
    const input = findInputRef.current;
    input?.focus();
    input?.select();
    sendQuery(findQueryRef.current);
  }, [findOpen, sendQuery]);

  useEffect(() => {
    if (!keyboardBridge) return;
    const el = iframeRef.current;
    return () => {
      const win = el?.contentWindow;
      if (!win) return;
      try {
        win.postMessage({ __yPreviewFind: { type: "clear" } }, "*");
      } catch {
        // The iframe window can already be gone during teardown.
      }
    };
  }, [keyboardBridge]);

  useEffect(() => {
    if (!keyboardBridge) return;
    const onMessage = (event: MessageEvent) => {
      const el = iframeRef.current;
      if (!el || event.source !== el.contentWindow) return;
      const data = event.data as {
        __yPreviewFindReady?: unknown;
        __yPreviewFindResult?: { query?: unknown; total?: unknown; current?: unknown };
      } | null;
      if (!data || typeof data !== "object") return;
      if (data.__yPreviewFindReady === true) {
        if (findOpenRef.current) sendQuery(findQueryRef.current);
        return;
      }
      const result = data.__yPreviewFindResult;
      if (!result || typeof result !== "object") return;
      if (typeof result.query !== "string" || typeof result.total !== "number" || typeof result.current !== "number") {
        return;
      }
      if (!Number.isFinite(result.total) || !Number.isFinite(result.current) || result.total < 0) return;
      if (!findOpenRef.current) return;
      if (result.query !== findQueryRef.current) return;
      setFindResult({ query: result.query, total: result.total, current: result.current });
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [keyboardBridge, sendQuery]);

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
        if (findOpenRef.current) hideFind(false);
      }
    };

    const resizeObserver = typeof ResizeObserver !== "undefined" ? new ResizeObserver(syncVisibility) : null;
    const intersectionObserver = typeof IntersectionObserver !== "undefined" ? new IntersectionObserver(syncVisibility, { threshold: 0 }) : null;
    resizeObserver?.observe(el);
    intersectionObserver?.observe(el);
    // React 19.2 <Activity> destroys effects while hidden and re-creates them
    // on reveal without clearing refs (todo 5083). Treat every effect mount as
    // a fresh visibility transition so the saved offset is re-applied.
    visibleRef.current = false;
    syncVisibility();
    return () => {
      visibleRef.current = false;
      restoringRef.current = false;
      resizeObserver?.disconnect();
      intersectionObserver?.disconnect();
      cancelFrames();
    };
  }, [hideFind]);

  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      const el = iframeRef.current;
      if (!el || event.source !== el.contentWindow) return;
      const data = event.data as {
        __yPreviewScroll?: { y?: unknown };
        __yPreviewScrollRestored?: { y?: unknown };
      } | null;
      if (!data || typeof data !== "object") return;
      if (data.__yPreviewScrollRestored) {
        // The bridge finished applying the requested offset; late collapse
        // reports no longer need to be suppressed.
        restoringRef.current = false;
        return;
      }
      if (!data.__yPreviewScroll) return;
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

  const activeResult = findOpen && findResult && findResult.query === findQuery ? findResult : null;
  const findStatus =
    findQuery.length === 0
      ? t("htmlPreview.find.count", { current: 0, total: 0 })
      : activeResult
        ? activeResult.total === 0
          ? t("htmlPreview.find.noMatches")
          : t("htmlPreview.find.count", { current: activeResult.current + 1, total: activeResult.total })
        : "";

  const iframe = (
    <iframe
      ref={iframeRef}
      sandbox="allow-scripts"
      srcDoc={srcDoc}
      title={title}
      className={className ?? "w-full h-full border-0 bg-white"}
      onLoad={() => {
        sendPreviewTheme(previewTheme);
        if (keyboardBridge) sendShortcutState(shortcutState);
      }}
    />
  );
  if (!keyboardBridge) return iframe;
  return (
    <div className="relative w-full h-full">
      {iframe}
      {findOpen && (
        <div
          role="search"
          aria-label={t("htmlPreview.find.label")}
          className="absolute top-3 right-3 z-[100] flex items-center gap-1 rounded-lg border border-sol-base01 bg-sol-base03 px-2 py-1.5 text-sol-base0 shadow-float"
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.preventDefault();
              e.stopPropagation();
              closeFind();
            }
          }}
        >
          <input
            ref={findInputRef}
            type="text"
            data-editor="true"
            value={findQuery}
            onChange={(e) => {
              const value = e.target.value;
              setFindQuery(value);
              setFindResult(null);
              sendQuery(value);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                sendStep(e.shiftKey ? -1 : 1);
              } else if (e.key === "ArrowDown") {
                e.preventDefault();
                sendStep(1);
              } else if (e.key === "ArrowUp") {
                e.preventDefault();
                sendStep(-1);
              }
            }}
            placeholder={t("htmlPreview.find.placeholder")}
            aria-label={t("htmlPreview.find.label")}
            spellCheck={false}
            className="w-44 rounded bg-sol-base02 px-2 py-0.5 text-sm text-sol-base1 outline-none placeholder:text-sol-base01 focus:ring-1 focus:ring-sol-blue"
          />
          <span className="min-w-[3.5rem] text-center text-xs font-mono text-sol-base01" aria-live="polite">
            {findStatus}
          </span>
          <button
            type="button"
            aria-label={t("htmlPreview.find.previous")}
            title={t("htmlPreview.find.previous")}
            onClick={() => sendStep(-1)}
            onMouseDown={(e) => e.preventDefault()}
            className="rounded px-1.5 py-0.5 text-xs text-sol-base01 hover:bg-sol-base02 hover:text-sol-base1"
          >
            ↑
          </button>
          <button
            type="button"
            aria-label={t("htmlPreview.find.next")}
            title={t("htmlPreview.find.next")}
            onClick={() => sendStep(1)}
            onMouseDown={(e) => e.preventDefault()}
            className="rounded px-1.5 py-0.5 text-xs text-sol-base01 hover:bg-sol-base02 hover:text-sol-base1"
          >
            ↓
          </button>
          <button
            type="button"
            aria-label={t("htmlPreview.find.close")}
            title={t("htmlPreview.find.close")}
            onClick={closeFind}
            onMouseDown={(e) => e.preventDefault()}
            className="rounded px-1.5 py-0.5 text-xs text-sol-base01 hover:bg-sol-base02 hover:text-sol-base1"
          >
            ×
          </button>
        </div>
      )}
    </div>
  );
}
