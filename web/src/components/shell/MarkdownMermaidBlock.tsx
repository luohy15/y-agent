// Shared Markdown `mermaid` flowchart leaf (todo 5070). Host MarkdownPreview
// and the y-module file markdown viewer both render fenced code through this
// single implementation, so diagram behavior and security stay in one place.
//
// Only fenced blocks labeled `mermaid` whose first meaningful line is
// `flowchart` or `graph` are rendered; every other block, and any parse or
// render failure, returns the caller's existing `<pre>` fallback unchanged.
// Rendering is lazy (mermaid is a dynamic chunk), local, serialized, themed
// from the host Solarized tokens, and sanitized before injection.
import { isValidElement, useEffect, useMemo, useState, type ReactNode } from "react";
import DOMPurify from "dompurify";
import { useThemeColors, type ThemeColors } from "../../host/theme";

export interface MarkdownMermaidBlockProps {
  children?: ReactNode;
  fallback?: ReactNode;
}

interface MermaidFence {
  className: string;
  source: string;
}

// Module-level cache keyed by theme tokens + source, so remounts and tab
// switches restore the sanitized SVG synchronously without re-running mermaid.
const renderCache = new Map<string, string>();

let renderSeq = 0;
// Mermaid mutates shared document state while rendering, so calls run one at a
// time instead of racing each other.
let renderQueue: Promise<void> = Promise.resolve();

function childrenText(children: ReactNode): string {
  if (typeof children === "string") return children;
  if (typeof children === "number") return String(children);
  if (Array.isArray(children)) return children.map(childrenText).join("");
  return "";
}

function readFence(node: ReactNode): MermaidFence | null {
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = readFence(child);
      if (found) return found;
    }
    return null;
  }
  if (!isValidElement<{ className?: unknown; raw?: unknown; children?: ReactNode }>(node)) return null;
  const props = node.props;
  const className = typeof props.className === "string" ? props.className : "";
  const source = typeof props.raw === "string"
    ? props.raw
    : childrenText(props.children).replace(/\n$/, "");
  if (className || source) return { className, source };
  return readFence(props.children);
}

function isMermaidFlowchartFence(fence: MermaidFence): boolean {
  const hasMermaidLanguage = fence.className.split(/\s+/).includes("language-mermaid");
  if (!hasMermaidLanguage) return false;
  const firstLine = fence.source
    .split(/\r?\n/)
    .map((line) => line.trim())
    .find((line) => line !== "" && !line.startsWith("%%"));
  return firstLine !== undefined && /^(?:flowchart|graph)\b/i.test(firstLine);
}

function isDarkColors(colors: ThemeColors): boolean {
  const match = /^#([0-9a-f]{6})$/i.exec(colors.base03.trim());
  if (!match) return false;
  const value = Number.parseInt(match[1], 16);
  const red = (value >> 16) & 255;
  const green = (value >> 8) & 255;
  const blue = value & 255;
  return 0.2126 * red + 0.7152 * green + 0.0722 * blue < 128;
}

function mermaidThemeVariables(colors: ThemeColors): Record<string, string> {
  return {
    background: colors.base03,
    primaryColor: colors.base02,
    primaryTextColor: colors.base0,
    primaryBorderColor: colors.blue,
    lineColor: colors.base01,
    secondaryColor: colors.base02,
    secondaryTextColor: colors.base0,
    tertiaryColor: colors.base03,
    mainBkg: colors.base02,
    nodeBorder: colors.blue,
    nodeTextColor: colors.base0,
    clusterBkg: colors.base02,
    clusterBorder: colors.base01,
    titleColor: colors.base0,
    edgeLabelBackground: colors.base03,
    textColor: colors.base0,
    labelTextColor: colors.base0,
  };
}

function sanitizeSvg(svg: string): string {
  // Two non-obvious rules keep mermaid diagrams from rendering as an empty box:
  //
  // 1. No custom ALLOWED_URI_REGEXP. DOMPurify URI-validates every attribute that
  //    isn't in its URI-safe allowlist, so a narrow regexp rejects the values of
  //    geometry attributes (transform, viewBox, d, points, x/y, width/height…)
  //    and collapses the whole diagram to the origin. The default regexp still
  //    blocks javascript:/external schemes.
  // 2. Allow <foreignObject> + the html profile. mermaid 11 renders flowchart NODE
  //    labels as HTML inside <foreignObject> even with flowchart.htmlLabels:false
  //    (forcing it truly off makes node labels render empty), so forbidding it
  //    drops every node label. DOMPurify still sanitizes that embedded HTML
  //    (script tags, on* handlers, javascript: URIs are stripped), and
  //    href/xlink:href/src are forbidden below, so the label HTML stays inert.
  return DOMPurify.sanitize(svg, {
    USE_PROFILES: { svg: true, svgFilters: true, html: true },
    ADD_TAGS: ["foreignObject"],
    HTML_INTEGRATION_POINTS: { foreignobject: true },
    FORBID_TAGS: ["script", "iframe", "object", "embed"],
    FORBID_ATTR: ["onerror", "onload", "onclick", "onmouseover", "onfocus", "src", "href", "xlink:href"],
  });
}

async function renderMermaidSvg(
  source: string,
  colors: ThemeColors,
  cancelled: () => boolean,
): Promise<string | null> {
  let rendered: string | null = null;
  const task = renderQueue.then(async () => {
    if (cancelled()) return;
    const mermaid = (await import("mermaid")).default;
    if (cancelled()) return;
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      theme: "base",
      darkMode: isDarkColors(colors),
      themeVariables: mermaidThemeVariables(colors),
      suppressErrorRendering: true,
      flowchart: { useMaxWidth: false },
    });
    await mermaid.parse(source);
    if (cancelled()) return;
    const renderId = `y-markdown-mermaid-${++renderSeq}`;
    try {
      const { svg } = await mermaid.render(renderId, source);
      if (cancelled()) return;
      rendered = sanitizeSvg(svg);
    } finally {
      // Mermaid can leave its temporary nodes behind on error/cancellation.
      document.getElementById(renderId)?.remove();
      document.getElementById(`d${renderId}`)?.remove();
    }
  });
  renderQueue = task.then(() => undefined, () => undefined);
  await task;
  return rendered;
}

export default function MarkdownMermaidBlock({ children, fallback }: MarkdownMermaidBlockProps) {
  const colors = useThemeColors();
  const fence = useMemo(() => readFence(children), [children]);
  const candidate = fence !== null && isMermaidFlowchartFence(fence);
  const source = fence?.source ?? "";
  const themeKey = Object.values(colors).join("|");
  const cacheKey = `${themeKey}\n${source}`;
  const cached = candidate ? renderCache.get(cacheKey) : undefined;
  const [rendered, setRendered] = useState<{ key: string; svg: string } | null>(null);
  const [failedKey, setFailedKey] = useState<string | null>(null);
  const svg = cached ?? (rendered?.key === cacheKey ? rendered.svg : undefined);
  const failed = failedKey === cacheKey;

  useEffect(() => {
    if (!candidate || cached !== undefined || failed) return undefined;
    let cancelled = false;
    void renderMermaidSvg(source, colors, () => cancelled)
      .then((result) => {
        if (cancelled || result === null) return;
        renderCache.set(cacheKey, result);
        setRendered({ key: cacheKey, svg: result });
      })
      .catch(() => {
        if (!cancelled) setFailedKey(cacheKey);
      });
    return () => {
      cancelled = true;
    };
  }, [cacheKey, candidate, cached, failed, source, colors]);

  if (!candidate || svg === undefined) return <>{fallback}</>;
  return (
    <div className="my-3 overflow-x-auto rounded border border-sol-base01/30 bg-sol-base03/60 p-3">
      <div
        className="min-w-0 [&_svg]:h-auto [&_svg]:max-w-none"
        dangerouslySetInnerHTML={{ __html: svg }}
      />
    </div>
  );
}
