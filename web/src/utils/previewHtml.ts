// Sandboxed HTML preview preparation, shared by the File module's in-app
// preview and the public shared-note HTML viewer (todo 3406). Ported from
// the y-module File surface (todo 3402); this host copy is the canonical
// one going forward, per pages/plan-3406-shared-note-html.md sub-task 1.

import PREVIEW_FIND_BRIDGE from "./previewFindBridge.js?raw";

const SRCDOC_BASE_HREF = "about:srcdoc";

export type PreviewTheme = "solarized-light" | "solarized-dark";

/** Design-language scrollbar recipe (docs/prd/design-language.html), injected
 * into the sandboxed preview document because it does not inherit host CSS.
 * The host posts its current polarity through the theme bridge; the default
 * tokens are Solarized Light, matching the host's `:root` default. */
const PREVIEW_SCROLLBAR_CSS = `
:root {
  --y-preview-scrollbar-track: #fdf6e3;
  --y-preview-scrollbar-thumb: #eee8d5;
  --y-preview-scrollbar-thumb-hover: #93a1a1;
}
:root[data-y-preview-theme="solarized-dark"] {
  --y-preview-scrollbar-track: #002b36;
  --y-preview-scrollbar-thumb: #073642;
  --y-preview-scrollbar-thumb-hover: #586e75;
}
* {
  scrollbar-width: thin;
  scrollbar-color: var(--y-preview-scrollbar-thumb) var(--y-preview-scrollbar-track);
}
::-webkit-scrollbar {
  width: 8px;
  height: 8px;
}
::-webkit-scrollbar-track {
  background: var(--y-preview-scrollbar-track);
}
::-webkit-scrollbar-thumb {
  background: var(--y-preview-scrollbar-thumb);
  border-radius: 4px;
}
::-webkit-scrollbar-thumb:hover {
  background: var(--y-preview-scrollbar-thumb-hover);
}
`;

/** First `<base>` element in tree order carrying a non-empty `href`, per the
 * HTML "frozen base URL" algorithm (a target-only `<base target="_blank">`
 * does not count as an authored base URL). */
function findAuthoredBaseHref(node: Element): Element | null {
  if (node.tagName === "BASE" && node.getAttribute("href")) return node;
  for (const child of Array.from(node.children)) {
    const found = findAuthoredBaseHref(child);
    if (found) return found;
  }
  return null;
}

function serializeDoctype(doctype: DocumentType | null): string {
  if (!doctype) return "";
  const { name, publicId, systemId } = doctype;
  if (publicId) return `<!DOCTYPE ${name} PUBLIC "${publicId}"${systemId ? ` "${systemId}"` : ""}>`;
  if (systemId) return `<!DOCTYPE ${name} SYSTEM "${systemId}">`;
  return `<!DOCTYPE ${name}>`;
}

/** Prepares HTML text for a sandboxed `srcDoc` preview iframe (todo 3402). A
 * srcdoc document's URL is `about:srcdoc`, but a relative `href="#id"` falls
 * back to resolving against the embedding application's URL instead, so
 * activating it navigates the iframe to the app instead of scrolling to the
 * in-document target. Supplying an explicit base keeps fragment navigation
 * (category/back-to-top links, `:target` highlighting) inside the srcdoc
 * document. A document that already authors a `base[href]` is left
 * untouched. Parsing is preparation, not sanitization: the iframe's
 * `sandbox="allow-scripts"` (no `allow-same-origin`) is the security
 * boundary. */
export function preparePreviewHtml(html: string): string {
  const doc = new DOMParser().parseFromString(html, "text/html");
  if (!findAuthoredBaseHref(doc.documentElement)) {
    const base = doc.createElement("base");
    base.setAttribute("href", SRCDOC_BASE_HREF);
    doc.head.insertBefore(base, doc.head.firstChild);
  }
  const scrollbarStyle = doc.createElement("style");
  scrollbarStyle.setAttribute("data-y-preview-scrollbar", "");
  scrollbarStyle.textContent = PREVIEW_SCROLLBAR_CSS;
  doc.head.appendChild(scrollbarStyle);
  return serializeDoctype(doc.doctype) + doc.documentElement.outerHTML;
}

// The sandboxed preview cannot read host CSS variables, so the host sends its
// current theme polarity through postMessage (todo 5177). Only the known
// Solarized values are applied; anything else leaves the default in place.
export const PREVIEW_THEME_BRIDGE = `<script>(function(){function apply(t){if(t==='solarized-light'||t==='solarized-dark')document.documentElement.setAttribute('data-y-preview-theme',t);}window.addEventListener('message',function(e){if(e.source!==parent)return;var d=e.data;if(!d||!d.__yPreviewTheme)return;apply(d.__yPreviewTheme.theme);});})();<\/script>`;

export function withPreviewThemeBridge(html: string): string {
  return PREVIEW_THEME_BRIDGE + html;
}

// Sandboxed (origin-null) preview iframes swallow keydown when focused, so the
// parent window's global shortcuts (Ctrl+`, Ctrl+F, Ctrl+1-9, Cmd/Ctrl+P,
// Cmd/Ctrl+Shift+P, Cmd/Ctrl+W, Cmd+[ / ]) stop firing. This bridge forwards
// Ctrl/Cmd-modified keydowns via postMessage; the host's global keydown handler
// in App.tsx owns those shortcuts and replays each forwarded combination as a
// synthetic window keydown.
//
// Clipboard and editing combinations (c v x a z) are exempt and never reach
// preventDefault or postMessage here: preventDefault would cancel the
// browser's own copy / paste / cut / select-all / undo, and the parent replay
// does not perform them either, so Cmd+C inside the preview copied nothing
// (todo 4780). Leaving them to the iframe keeps native copy working. This is
// deliberately a small deny-list, not an allow-list of the shortcuts the host
// handles: an allow-list would suddenly release keys the bridge has always
// swallowed (Cmd+R reloads the preview, Cmd+S opens a save dialog).
//
// Only the in-app File preview enables the bridge: public shares have no
// application keyboard shortcuts to forward.
export const PREVIEW_KBD_BRIDGE = `<script>(function(){var NATIVE_EDIT_KEYS='cvxaz';window.addEventListener('keydown',function(e){if(!e.ctrlKey&&!e.metaKey)return;if(NATIVE_EDIT_KEYS.indexOf(e.key.toLowerCase())!==-1)return;e.preventDefault();parent.postMessage({__yPreviewKeydown:{key:e.key,ctrlKey:e.ctrlKey,metaKey:e.metaKey,shiftKey:e.shiftKey,altKey:e.altKey}},'*');});})();<\/script>`;

export function withPreviewKbdBridge(html: string): string {
  return PREVIEW_KBD_BRIDGE + preparePreviewHtml(html);
}

/** In-page find bridge (todo 4832): only the in-app File preview enables it.
 * The host posts find queries/steps/clears and renders the count; the iframe
 * matches text nodes and highlights them without creating a Selection, so
 * the existing copy behavior (todo 4780) is untouched. */
export function withPreviewFindBridge(html: string): string {
  return `<script>${PREVIEW_FIND_BRIDGE}<\/script>` + html;
}

// Sandboxed previews do not expose their scroll offset to the parent, and an
// ancestor `display:none` change can drop the offset when the layout box
// changes while hidden (or in browsers such as WebKit). This bridge reports
// the iframe's scrollY to the parent and re-applies a saved offset when the
// parent asks, so file/chat and file-tab switches preserve each file's scroll
// position (todo 4803).
export const PREVIEW_SCROLL_BRIDGE = `<script>(function(){var last=-1;function currentY(){return window.scrollY||window.pageYOffset||document.documentElement.scrollTop||0;}function report(){var y=currentY();if(y===last)return;last=y;parent.postMessage({__yPreviewScroll:{y:y}},'*');}window.addEventListener('scroll',report,{passive:true});window.addEventListener('message',function(e){if(e.source!==parent)return;var d=e.data;if(!d||!d.__yPreviewScrollRestore)return;var y=d.__yPreviewScrollRestore.y;if(typeof y!=='number'||!isFinite(y))return;y=Math.max(0,y);function apply(){window.scrollTo(0,y);}apply();requestAnimationFrame(function(){apply();requestAnimationFrame(function(){apply();last=currentY();parent.postMessage({__yPreviewScrollRestored:{y:last}},'*');});});});report();})();<\/script>`;

export function withPreviewScrollBridge(html: string): string {
  return PREVIEW_SCROLL_BRIDGE + html;
}

/** Reads an HTML document's nonempty `<title>` as plain text, or null when
 * absent/empty (todo 3406). Used to prefer the authored document title over
 * note front matter / content-key fallbacks; reads `Document.title` (a text
 * property), never interpolates the value back into markup. */
export function extractHtmlTitle(html: string): string | null {
  const doc = new DOMParser().parseFromString(html, "text/html");
  const title = doc.title.trim();
  return title.length > 0 ? title : null;
}
