import type { ReactElement } from "react";
import { createRoot } from "react-dom/client";
import { CHAT_IMAGE_PENDING_ATTR } from "../components/ChatImage";
import { ARTIFACT_VIEW_PENDING_ATTR } from "../components/lazyHeavy";
import { buildExportFilename, pickImageDelivery } from "./messageExport";

function nextFrame(): Promise<void> {
  return new Promise((resolve) => requestAnimationFrame(() => resolve()));
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// Wait until every <img> in the subtree has finished loading (or errored — a broken
// cross-origin image must not block export). Also wait out chat-image pending
// markers (authenticated local fetches that have no <img> yet). Gated on the
// pending marker only, so a text-only export does not sleep. Bounded by `timeoutMs`.
async function waitForImages(root: HTMLElement, timeoutMs = 5000): Promise<void> {
  const start = Date.now();
  while (Date.now() - start < timeoutMs && root.querySelector(`[${CHAT_IMAGE_PENDING_ATTR}]`)) {
    await delay(50);
  }
  const imgs = Array.from(root.querySelectorAll("img"));
  if (imgs.length === 0) return;
  const remaining = Math.max(0, timeoutMs - (Date.now() - start));
  await Promise.race([
    Promise.all(
      imgs.map((img) =>
        img.complete
          ? Promise.resolve()
          : new Promise<void>((resolve) => {
              img.addEventListener("load", () => resolve(), { once: true });
              img.addEventListener("error", () => resolve(), { once: true });
            }),
      ),
    ),
    delay(remaining),
  ]);
}

// Wait until lazily-rendered artifacts (mermaid SVG, vega-lite chart) have painted.
// First wait out any lazy `ArtifactView` Suspense fallback markers, then wait until
// every `.artifact-renderer` has populated its SVG. Bounded by `timeoutMs` so a
// failed render degrades gracefully.
async function waitForArtifacts(root: HTMLElement, timeoutMs = 4000): Promise<void> {
  const start = Date.now();
  while (Date.now() - start < timeoutMs && root.querySelector(`[${ARTIFACT_VIEW_PENDING_ATTR}]`)) {
    await delay(50);
  }
  while (Date.now() - start < timeoutMs) {
    const containers = Array.from(root.querySelectorAll<HTMLElement>(".artifact-renderer"));
    if (containers.length === 0) return;
    if (containers.every((c) => c.childElementCount > 0)) break;
    await delay(100);
  }
}

// Decode the encoder's `data:` URL into a Blob without a network primitive.
// `fetch(dataUrl)` used to do this, which made local PNG export depend on the
// global fetch. A data URL carries its own bytes, so no request was ever
// needed.
export function dataUrlToBlob(dataUrl: string): Blob {
  const header = /^data:([^;,]*)((?:;[^,]*)*),/.exec(dataUrl);
  if (!header) throw new Error("Expected a data: URL from the PNG encoder.");
  const type = header[1] || "image/png";
  const body = dataUrl.slice(header[0].length);
  if (!header[2].split(";").includes("base64")) {
    return new Blob([decodeURIComponent(body)], { type });
  }
  const binary = atob(body);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return new Blob([bytes], { type });
}

// Render an element into an offscreen container and capture it as a PNG.
// Returns both a blob (for download / clipboard / share) and the data URL.
export async function exportElementToPng(
  element: ReactElement,
  opts: { scale?: number; backgroundColor?: string } = {},
): Promise<{ blob: Blob; dataUrl: string }> {
  const host = document.createElement("div");
  host.style.position = "fixed";
  host.style.left = "-99999px";
  host.style.top = "0";
  host.style.zIndex = "-1";
  host.style.pointerEvents = "none";
  document.body.appendChild(host);

  const root = createRoot(host);
  try {
    root.render(element);

    // Let React commit, then settle async content before capture.
    await nextFrame();
    await nextFrame();
    await waitForImages(host);
    if (document.fonts?.ready) await document.fonts.ready;
    await waitForArtifacts(host);
    await nextFrame();

    const target = host.firstElementChild as HTMLElement;
    const backgroundColor = opts.backgroundColor ?? getComputedStyle(document.documentElement)
      .getPropertyValue("--color-sol-base03")
      .trim();
    const { domToPng } = await import("modern-screenshot");
    const dataUrl = await domToPng(target, { scale: opts.scale ?? 2, backgroundColor });
    return { blob: dataUrlToBlob(dataUrl), dataUrl };
  } finally {
    root.unmount();
    host.remove();
  }
}

// Trigger a browser download of the PNG. This is the guaranteed delivery path.
export function downloadPng(dataUrl: string, filename = buildExportFilename()): void {
  const a = document.createElement("a");
  a.href = dataUrl;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
}

// Best-effort clipboard copy of the image. No-ops (returns false) where unsupported.
export async function copyPngToClipboard(blob: Blob): Promise<boolean> {
  try {
    if (!navigator.clipboard || typeof ClipboardItem === "undefined") return false;
    await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
    return true;
  } catch {
    return false;
  }
}

// Best-effort native share sheet (mobile). Returns false when unavailable / cancelled.
export async function sharePng(blob: Blob, filename = buildExportFilename()): Promise<boolean> {
  try {
    const file = new File([blob], filename, { type: "image/png" });
    const nav = navigator as Navigator & { canShare?: (data: ShareData) => boolean };
    if (!nav.share || (nav.canShare && !nav.canShare({ files: [file] }))) return false;
    await nav.share({ files: [file] });
    return true;
  } catch {
    return false;
  }
}

// Resolve current platform signals for the delivery picker. Touch = coarse pointer or a
// non-zero touch-point count; file-share support requires navigator.share plus a canShare
// that accepts a PNG file.
function resolveDeliverySignals(): { canShareFiles: boolean; isTouch: boolean } {
  const nav = navigator as Navigator & { canShare?: (data: ShareData) => boolean };
  const isTouch =
    nav.maxTouchPoints > 0 ||
    (typeof matchMedia === "function" && matchMedia("(pointer: coarse)").matches);
  const probe = new File([], "probe.png", { type: "image/png" });
  const canShareFiles =
    typeof nav.share === "function" && typeof nav.canShare === "function" && nav.canShare({ files: [probe] });
  return { canShareFiles, isTouch };
}

// Deliver the exported PNG through exactly ONE channel so a desktop never gets both a
// download dialog and the macOS share sheet. Touch devices that can share files use the
// share sheet only; desktop downloads only (plus a silent, prompt-free clipboard copy).
export async function deliverPng(blob: Blob, dataUrl: string, filename = buildExportFilename()): Promise<void> {
  if (pickImageDelivery(resolveDeliverySignals()) === "share") {
    await sharePng(blob, filename);
    return;
  }
  downloadPng(dataUrl, filename);
  await copyPngToClipboard(blob);
}
