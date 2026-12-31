// Sandboxed HTML preview preparation, shared by the File module's in-app
// preview and the public shared-note HTML viewer (todo 3406). Ported from
// the y-module File surface (todo 3402); this host copy is the canonical
// one going forward, per pages/plan-3406-shared-note-html.md sub-task 1.

import PREVIEW_FIND_BRIDGE from "./previewFindBridge.js?raw";

const SRCDOC_BASE_HREF = "about:srcdoc";

export type PreviewTheme = "solarized-light" | "solarized-dark";

/** Design-language scrollbar recipe owned by the y-design project
 * (`/Users/roy/luohy15/code/y-design`), injected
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
// parent window's global shortcuts stop firing. This bridge forwards only the
// combinations the host's global keydown handler in App.tsx actually consumes,
// replaying each as a synthetic window keydown; every other key (Cmd+1-9,
// Cmd+T/N/L/S/R, clipboard/editing keys, etc.) is left untouched for the
// browser and OS (todo 5187, superseding the 4780 deny-list).
//
// The whitelist mirrors App.tsx and isApplePlatform() per platform:
// - Apple: Ctrl+R (!repeat), Ctrl+`, Cmd+F, Ctrl+F, Cmd/Ctrl+Shift+P,
//   Cmd/Ctrl+P, Cmd+E, Cmd/Ctrl+W, Cmd+[ / ], Cmd+Shift+V (preview toggle,
//   todo 5219), Ctrl+1-9. Cmd+1-9 is never intercepted.
// - Non-Apple: Ctrl+`, Ctrl+F, Ctrl+Shift+P, Ctrl+P, Alt+E, Alt+W,
//   Alt+ArrowLeft/Right, Ctrl+Shift+V (preview toggle, todo 5219), Ctrl+1-9.
//   Ctrl+R stays with the browser.
// Ctrl+1-9 is dynamic: the host posts the current availability through
// __yPreviewShortcutState (file mode with more than one open tab); until then
// it is passed through. The forwarded payload carries code and repeat so the
// host's e.code and !repeat checks match a real keydown.
//
// Only the in-app File preview enables the bridge: public shares have no
// application keyboard shortcuts to forward.
export const PREVIEW_KBD_BRIDGE = `<script>(function(){var IS_APPLE=/Mac|iPhone|iPad|iPod/i.test(navigator.platform)||/Mac OS X|iPhone|iPad|iPod/i.test(navigator.userAgent);var numberTabs=false;function isHostShortcut(e){var k=e.key,c=e.ctrlKey,m=e.metaKey,s=e.shiftKey,a=e.altKey;if(c&&k==='\`')return true;if(IS_APPLE){if(c&&!m&&!a&&!s&&k.toLowerCase()==='r'&&!e.repeat)return true;if(m&&!c&&!a&&!s&&k.toLowerCase()==='f')return true;if(c&&!m&&!a&&!s&&k==='f')return true;if((m||c)&&s&&k==='p')return true;if((m||c)&&!s&&k==='p')return true;if(m&&!c&&!a&&!s&&e.code==='KeyE')return true;if((m||c)&&k==='w')return true;if(m&&!c&&!a&&(k==='['||k===']'))return true;if(m&&!c&&!a&&s&&e.code==='KeyV')return true;if(c&&!m&&!a&&!s&&k>='1'&&k<='9')return numberTabs;return false;}if(c&&!m&&!a&&!s&&k==='f')return true;if((m||c)&&s&&k==='p')return true;if((m||c)&&!s&&k==='p')return true;if(a&&!c&&!m&&!s&&e.code==='KeyE')return true;if(a&&!c&&!m&&!s&&e.code==='KeyW')return true;if(a&&!c&&!m&&!s&&(e.code==='ArrowLeft'||e.code==='ArrowRight'))return true;if(c&&!m&&!a&&s&&e.code==='KeyV')return true;if(c&&!m&&!a&&!s&&k>='1'&&k<='9')return numberTabs;return false;}window.addEventListener('message',function(e){if(e.source!==parent)return;var d=e.data;if(!d||!d.__yPreviewShortcutState)return;numberTabs=!!d.__yPreviewShortcutState.numberTabs;});window.addEventListener('keydown',function(e){if(!isHostShortcut(e))return;e.preventDefault();parent.postMessage({__yPreviewKeydown:{key:e.key,code:e.code,ctrlKey:e.ctrlKey,metaKey:e.metaKey,shiftKey:e.shiftKey,altKey:e.altKey,repeat:e.repeat}},'*');});})();<\/script>`;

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
