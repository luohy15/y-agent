import { artifactSlugFromTab, artifactTabKey } from "../host/artifacts";

export interface PaletteModule {
  slug: string;
  label: string;
}

/** Optional per-tab display/search metadata the host owns for a special tab.
 * A link record tab (todo 4774) supplies its title as the label and its URL as
 * a keyword, so ctrl+P finds the tab by title, URL or link id. */
export interface PaletteTabMeta {
  label?: string;
  keywords?: readonly string[];
}

export type PaletteEntry =
  | { kind: "tab"; path: string; label: string; keywords?: readonly string[]; moduleSlug?: string }
  | { kind: "module"; slug: string; label: string };

export function buildPaletteEntries(
  openFiles: readonly string[],
  modules: readonly PaletteModule[],
  query: string,
  tabMeta: Record<string, PaletteTabMeta> = {},
): PaletteEntry[] {
  const catalog = new Map(modules.map((module) => [module.slug, module]));
  const openTabs = new Set(openFiles);
  const needle = query.trim().toLowerCase();
  const matches = (label: string, key: string, keywords: readonly string[] = []) =>
    label.toLowerCase().includes(needle)
    || key.toLowerCase().includes(needle)
    || keywords.some((keyword) => keyword.toLowerCase().includes(needle));
  const tabs: PaletteEntry[] = openFiles.map((path) => {
    const slug = artifactSlugFromTab(path);
    const meta = tabMeta[path];
    return {
      kind: "tab" as const,
      path,
      label: meta?.label?.trim() || (slug ? catalog.get(slug)?.label || slug : path),
      keywords: meta?.keywords ?? [],
      ...(slug ? { moduleSlug: slug } : {}),
    };
  }).filter((entry) => matches(entry.label, entry.path, entry.keywords));
  const available: PaletteEntry[] = [...catalog.values()]
    .filter((module) => !openTabs.has(artifactTabKey(module.slug)) && matches(module.label, module.slug))
    .sort((a, b) => a.label.localeCompare(b.label) || a.slug.localeCompare(b.slug))
    .map((module) => ({ kind: "module", slug: module.slug, label: module.label }));
  return [...tabs, ...available];
}
