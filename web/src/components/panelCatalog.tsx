import { cloneElement, isValidElement, type ReactElement, type ReactNode } from "react";
import type { Language, TFunction } from "../i18n";
import DOMPurify from "dompurify";
import { artifactLabel, artifactLabelZhs, artifactPanelKey, isDetailOnlyArtifact, mountableUiArtifacts, type Module } from "../host/artifacts";
import { scaleInlineSvgStroke } from "../utils/iconSvg";

export interface PanelItem<Key extends string = string> {
  key: Key;
  label: string;
  /** Optional module.json `label_zhs` (todo 4653); absent for older modules. */
  labelZhs?: string;
  icon: ReactNode;
  opensDetail?: boolean;
}

/** Panel label for the account language: the module's own `label_zhs` under
 * zhs, then the host catalog's `module.<slug>` translation, then the published
 * English label. */
export function panelItemLabel(item: PanelItem, language: Language, t: TFunction): string {
  if (language === "zhs" && item.labelZhs) return item.labelZhs;
  const slug = item.key.startsWith("artifact:") ? item.key.slice("artifact:".length) : item.key;
  return t(`module.${slug}`, undefined, item.label);
}

export const DEFAULT_MODULE_ICON = (
  <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m21 8-9-5-9 5 9 5 9-5Z" /><path d="m3 12 9 5 9-5M3 16l9 5 9-5" /></svg>
);

export const MODULE_ICONS: Record<string, ReactNode> = {
  chart: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 3v18h18" /><path d="m7 16 4-5 4 3 5-7" /></svg>,
  calendar: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="4" width="18" height="17" rx="2" /><path d="M16 2v4M8 2v4M3 10h18" /></svg>,
  list: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M8 6h13M8 12h13M8 18h13" /><path d="M3 6h.01M3 12h.01M3 18h.01" /></svg>,
  bot: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="5" y="7" width="14" height="10" rx="2" /><path d="M12 7V3" /><circle cx="9" cy="12" r="1" /><circle cx="15" cy="12" r="1" /><path d="M9 17v2" /><path d="M15 17v2" /></svg>,
  todo: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M9 11l3 3L22 4" /><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" /></svg>,
  file: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" /></svg>,
  "file-text": <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" /><polyline points="14 2 14 8 20 8" /><line x1="16" y1="13" x2="8" y2="13" /><line x1="16" y1="17" x2="8" y2="17" /><polyline points="10 9 9 9 8 9" /></svg>,
  package: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m7.5 4.27 9 5.15M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z" /><path d="M3.29 7 12 12l8.71-5M12 22V12" /></svg>,
  box: DEFAULT_MODULE_ICON,
  message: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 16 16" fill="currentColor"><path d="M2 2a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2.586l1.707 1.707a1 1 0 0 0 1.414 0L9.414 14H14a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H2zm2 3h8v1H4V5zm0 3h6v1H4V8z" /></svg>,
  tag: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 2H2v10l9.29 9.29c.94.94 2.48.94 3.42 0l6.58-6.58c.94-.94.94-2.48 0-3.42L12 2Z" /><path d="M7 7h.01" /></svg>,
  activity: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12" /></svg>,
  mail: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M4 4h16c1.1 0 2 .9 2 2v12c0 1.1-.9 2-2 2H4c-1.1 0-2-.9-2-2V6c0-1.1.9-2 2-2z" /><polyline points="22,6 12,13 2,6" /></svg>,
  bell: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9" /><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0" /></svg>,
  clock: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="9" /><polyline points="12 7 12 12 15 14" /></svg>,
  utensils: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 2v7c0 1.1.9 2 2 2h4a2 2 0 0 0 2-2V2" /><path d="M7 2v20" /><path d="M21 15V2a5 5 0 0 0-5 5v6c0 1.1.9 2 2 2h3Zm0 0v7" /></svg>,
  // Verbatim legacy activity-bar SVGs (ActivityBar.tsx entity / dev). Browser
  // contract v21 (todo 3708 batch 2) so the UI-only modules can declare them.
  entity: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M20 7h-9" /><path d="M14 17H5" /><circle cx="17" cy="17" r="3" /><circle cx="7" cy="7" r="3" /></svg>,
  "git-branch": <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="6" y1="3" x2="6" y2="15" /><circle cx="18" cy="6" r="3" /><circle cx="6" cy="18" r="3" /><path d="M18 9a9 9 0 0 1-9 9" /></svg>,
  // Verbatim legacy activity-bar SVG (ActivityBar.tsx english). Browser
  // contract v22 (todo 3708 batch 3) so the UI-only English module can declare it.
  pencil: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 20h9" /><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" /></svg>,
  // Verbatim legacy activity-bar SVG (ActivityBar.tsx links). Browser
  // contract v23 (todo 3708 batch 4) so the UI-only link module can declare it.
  link: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" /><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" /></svg>,
  // Browser contract v25 (todo 3838). Photos declares this key.
  camera: <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M14.5 4h-5L7 7H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-3l-2.5-3z" /><circle cx="12" cy="13" r="3" /></svg>,
};

// Inline module glyphs (browser contract v27, todo 3861). Keyed by the stored
// markup so a rail re-render does not re-sanitize the same string.
const inlineIconCache = new Map<string, ReactNode>();

function sanitizeModuleIcon(svg: string): string {
  // No custom ALLOWED_URI_REGEXP: DOMPurify would then reject path `d` and
  // viewBox the same way the retired chart sanitizer had to avoid.
  return DOMPurify.sanitize(svg, {
    USE_PROFILES: { svg: true },
    FORBID_TAGS: ["script", "iframe", "object", "embed", "foreignObject"],
    FORBID_ATTR: [
      "onerror", "onload", "onclick", "onmouseover", "onfocus",
      "src", "href", "xlink:href", "style", "width", "height",
    ],
  });
}

function iconSizeClass(size: number): string {
  return size === 14 ? "[&>svg]:w-3.5 [&>svg]:h-3.5" : "[&>svg]:w-[18px] [&>svg]:h-[18px]";
}

function sizedIcon(node: ReactNode, size: number): ReactNode {
  if (!isValidElement(node)) return node;
  const props: { width: number; height: number; strokeWidth?: number } = {
    width: size,
    height: size,
  };
  if (size !== 18) {
    // Keep the rendered stroke weight the same as the 18px activity-bar icons.
    props.strokeWidth = Math.round((2 * 18 / size) * 100) / 100;
  }
  return cloneElement(
    node as ReactElement<{ width?: number; height?: number; strokeWidth?: number }>,
    props,
  );
}

export function artifactIcon(icon?: string | null, size = 18): ReactNode {
  if (icon && icon.startsWith("<svg")) {
    const cacheKey = `${size}:${icon}`;
    const cached = inlineIconCache.get(cacheKey);
    if (cached) return cached;
    const clean = sanitizeModuleIcon(icon);
    const scaled = scaleInlineSvgStroke(clean, size);
    const node = scaled
      ? (
        <span
          className={iconSizeClass(size)}
          dangerouslySetInnerHTML={{ __html: scaled }}
        />
      )
      : sizedIcon(DEFAULT_MODULE_ICON, size);
    inlineIconCache.set(cacheKey, node);
    return node;
  }
  return sizedIcon((icon && MODULE_ICONS[icon]) || DEFAULT_MODULE_ICON, size);
}

export function buildModulePanelItems(artifacts: Module[]): PanelItem<`artifact:${string}`>[] {
  return mountableUiArtifacts(artifacts).map((artifact) => ({
    key: artifactPanelKey(artifact.slug),
    label: artifactLabel(artifact),
    labelZhs: artifactLabelZhs(artifact),
    icon: artifactIcon(artifact.active_version.icon),
    opensDetail: isDetailOnlyArtifact(artifact),
  }));
}

// Right drawer resolves chat, note, link, and file dynamically. Arbitrary
// other module panels stay on the left activity bar. Returns [] while the
// target module is not yet mountable (cold-loading, disabled, unpublished),
// which resolveRightPanel's cold-retention / removed-module-fallback logic
// already handles the same way it does for any other catalog item.
export function buildChatPanelItem(artifacts: Module[]): PanelItem<"artifact:chat">[] {
  const chat = mountableUiArtifacts(artifacts).find((artifact) => artifact.slug === "chat");
  if (!chat) return [];
  return [{ key: "artifact:chat", label: artifactLabel(chat), labelZhs: artifactLabelZhs(chat), icon: artifactIcon(chat.active_version.icon) }];
}

export function buildNotePanelItem(artifacts: Module[]): PanelItem<"artifact:note">[] {
  const note = mountableUiArtifacts(artifacts).find((artifact) => artifact.slug === "note");
  if (!note) return [];
  return [{ key: "artifact:note", label: artifactLabel(note), labelZhs: artifactLabelZhs(note), icon: artifactIcon(note.active_version.icon) }];
}

export function buildLinkPanelItem(artifacts: Module[]): PanelItem<"artifact:link">[] {
  const link = mountableUiArtifacts(artifacts).find((artifact) => artifact.slug === "link");
  if (!link) return [];
  return [{ key: "artifact:link", label: artifactLabel(link), labelZhs: artifactLabelZhs(link), icon: artifactIcon(link.active_version.icon) }];
}

export function buildFilePanelItem(artifacts: Module[]): PanelItem<"artifact:file">[] {
  const file = mountableUiArtifacts(artifacts).find((artifact) => artifact.slug === "file");
  if (!file) return [];
  return [{ key: "artifact:file", label: artifactLabel(file), labelZhs: artifactLabelZhs(file), icon: artifactIcon(file.active_version.icon) }];
}

export function restoreRightPanel(saved: string | null): string {
  if (saved === "git") return "diff";
  if (saved === "chats") return "artifact:chat";
  if (saved === "notes") return "artifact:note";
  if (saved === "links") return "artifact:link";
  if (saved === "files") return "artifact:file";
  return saved || "artifact:note";
}

export function resolveRightPanel(current: string, items: PanelItem[], modulesLoaded: boolean): string {
  if (!modulesLoaded) return current;
  return items.some((item) => item.key === current) ? current : "artifact:note";
}
