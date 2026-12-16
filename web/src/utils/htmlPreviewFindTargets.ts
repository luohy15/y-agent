export interface HtmlPreviewFindTarget {
  iframe: HTMLIFrameElement;
  openFind: () => void;
}

const targets = new Set<HtmlPreviewFindTarget>();

export function isHtmlPreviewIframeRendered(el: HTMLIFrameElement): boolean {
  if (!el.isConnected) return false;
  const rect = el.getBoundingClientRect();
  return rect.width > 0 && rect.height > 0;
}

export function registerHtmlPreviewFindTarget(target: HtmlPreviewFindTarget): () => void {
  targets.add(target);
  return () => {
    targets.delete(target);
  };
}

/**
 * Opens the find bar on the visible in-app HTML preview (todo 4832). Prefers
 * the iframe that currently owns focus; otherwise uses the most recently
 * registered visible preview. Returns false when no preview is visible, so
 * the caller can fall back to its other Cmd/Ctrl+F behavior.
 */
export function openActiveHtmlPreviewFind(): boolean {
  const visible = Array.from(targets).filter((target) => isHtmlPreviewIframeRendered(target.iframe));
  if (visible.length === 0) return false;
  const active = document.activeElement;
  const focused = visible.find((target) => target.iframe === active);
  const chosen = focused ?? visible[visible.length - 1];
  chosen.openFind();
  return true;
}
