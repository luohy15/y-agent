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

export type PaletteGroup = "open-tabs" | "recent" | "modules";

export type PaletteEntry =
  | {
      kind: "tab";
      path: string;
      label: string;
      keywords?: readonly string[];
      moduleSlug?: string;
      group: PaletteGroup;
      open: boolean;
      closable: boolean;
    }
  | {
      kind: "module";
      slug: string;
      label: string;
      group: "modules";
      open: boolean;
      closable: boolean;
    };

export interface HighlightSegment {
  text: string;
  match: boolean;
}

export interface FilePathParts {
  name: string;
  dir: string;
}

/** Split an ordinary file path into its file name and directory portion. */
export function splitFilePath(path: string): FilePathParts {
  const normalized = path.replace(/^\.\//, "");
  const slash = normalized.lastIndexOf("/");
  if (slash < 0) return { name: normalized, dir: "" };
  return { name: normalized.slice(slash + 1), dir: normalized.slice(0, slash) };
}

/** Case-insensitive substring highlight segments (todo 5176). */
export function highlightSegments(text: string, query: string): HighlightSegment[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return text ? [{ text, match: false }] : [];
  const haystack = text.toLowerCase();
  const segments: HighlightSegment[] = [];
  let cursor = 0;
  let index = haystack.indexOf(needle);
  while (index !== -1) {
    if (index > cursor) segments.push({ text: text.slice(cursor, index), match: false });
    segments.push({ text: text.slice(index, index + needle.length), match: true });
    cursor = index + needle.length;
    index = haystack.indexOf(needle, cursor);
  }
  if (cursor < text.length) segments.push({ text: text.slice(cursor), match: false });
  return segments;
}

function matchesQuery(
  label: string,
  key: string,
  needle: string,
  keywords: readonly string[] = [],
): boolean {
  if (!needle) return true;
  return label.toLowerCase().includes(needle)
    || key.toLowerCase().includes(needle)
    || keywords.some((keyword) => keyword.toLowerCase().includes(needle));
}

function tabEntry(
  path: string,
  catalog: Map<string, PaletteModule>,
  tabMeta: Record<string, PaletteTabMeta>,
  group: PaletteGroup,
  open: boolean,
  closable: boolean,
): Extract<PaletteEntry, { kind: "tab" }> {
  const slug = artifactSlugFromTab(path);
  const meta = tabMeta[path];
  return {
    kind: "tab",
    path,
    label: meta?.label?.trim() || (slug ? catalog.get(slug)?.label || slug : path),
    keywords: meta?.keywords ?? [],
    ...(slug ? { moduleSlug: slug } : {}),
    group,
    open,
    closable,
  };
}

function moduleEntry(module: PaletteModule): Extract<PaletteEntry, { kind: "module" }> {
  return {
    kind: "module",
    slug: module.slug,
    label: module.label,
    group: "modules",
    open: false,
    closable: false,
  };
}

function unopenedModules(
  catalog: Map<string, PaletteModule>,
  openTabs: ReadonlySet<string>,
  needle: string,
): PaletteEntry[] {
  return [...catalog.values()]
    .filter((module) => !openTabs.has(artifactTabKey(module.slug)))
    .filter((module) => matchesQuery(module.label, module.slug, needle))
    .sort((a, b) => a.label.localeCompare(b.label) || a.slug.localeCompare(b.slug))
    .map(moduleEntry);
}

export function buildPaletteEntries(
  openFiles: readonly string[],
  modules: readonly PaletteModule[],
  query: string,
  tabMeta: Record<string, PaletteTabMeta> = {},
  recentFiles: readonly string[] = [],
): PaletteEntry[] {
  const catalog = new Map(modules.map((module) => [module.slug, module]));
  const openTabSet = new Set(openFiles);
  const needle = query.trim().toLowerCase();

  if (!needle) {
    const openEntries = openFiles.map((path) =>
      tabEntry(path, catalog, tabMeta, "open-tabs", true, true));
    const recentEntries = recentFiles
      .filter((path) => !openTabSet.has(path))
      .map((path) => tabEntry(path, catalog, tabMeta, "recent", false, false));
    return [...openEntries, ...recentEntries, ...unopenedModules(catalog, openTabSet, "")];
  }

  // Query state: current open files plus recently opened files, deduplicated
  // and ordered by most recent open; matching modules share the flat list.
  const ordered: string[] = [];
  const seen = new Set<string>();
  for (const path of [...recentFiles, ...openFiles]) {
    if (seen.has(path)) continue;
    seen.add(path);
    ordered.push(path);
  }
  const fileEntries = ordered
    .map((path) => tabEntry(
      path,
      catalog,
      tabMeta,
      openTabSet.has(path) ? "open-tabs" : "recent",
      openTabSet.has(path),
      false,
    ))
    .filter((entry) => matchesQuery(entry.label, entry.path, needle, entry.keywords));
  return [...fileEntries, ...unopenedModules(catalog, openTabSet, needle)];
}

/** Merge backend file-search results into the flat query list (todo 5176):
 * known recently opened files first in recent order, remaining results in API
 * order, then matching unopened modules in the same column. */
export function buildBackendResultEntries(
  files: readonly string[],
  recentFiles: readonly string[],
  modules: readonly PaletteModule[],
  query: string,
  tabMeta: Record<string, PaletteTabMeta> = {},
  openFiles: readonly string[] = [],
): PaletteEntry[] {
  const catalog = new Map(modules.map((module) => [module.slug, module]));
  const openTabSet = new Set(openFiles);
  const fileSet = new Set(files);
  const needle = query.trim().toLowerCase();
  const ordered: string[] = [];
  const seen = new Set<string>();
  for (const path of [...recentFiles.filter((path) => fileSet.has(path)), ...files]) {
    if (seen.has(path)) continue;
    seen.add(path);
    ordered.push(path);
  }
  const fileEntries = ordered.map((path) => tabEntry(
    path,
    catalog,
    tabMeta,
    openTabSet.has(path) ? "open-tabs" : "recent",
    openTabSet.has(path),
    false,
  ));
  return [...fileEntries, ...unopenedModules(catalog, openTabSet, needle)];
}
