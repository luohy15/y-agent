import { artifactSlugFromTab, artifactTabKey } from "../host/artifacts";
import type { RecentOpenedEntry } from "./fileWorkspace";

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

export type PaletteGroup = "entry" | "open-tabs" | "recent" | "modules";

export interface PaletteEntryInput {
  label: string;
  keywords?: readonly string[];
}

export type PaletteEntry =
  | {
      kind: "entry";
      label: string;
      keywords: readonly string[];
      group: "entry";
      open: boolean;
      closable: boolean;
    }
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
      group: "recent" | "modules";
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

function moduleEntry(
  module: PaletteModule,
  group: "recent" | "modules",
): Extract<PaletteEntry, { kind: "module" }> {
  return {
    kind: "module",
    slug: module.slug,
    label: module.label,
    group,
    open: false,
    closable: false,
  };
}

function recentOpenedKey(entry: RecentOpenedEntry): string {
  return entry.kind === "file" ? entry.path : artifactTabKey(entry.slug);
}

function sortedModules(catalog: Map<string, PaletteModule>): PaletteModule[] {
  return [...catalog.values()]
    .sort((a, b) => a.label.localeCompare(b.label) || a.slug.localeCompare(b.slug));
}

function moduleMatchesQuery(module: PaletteModule, needle: string): boolean {
  return matchesQuery(module.label, module.slug, needle);
}

function entryMatchesQuery(entry: PaletteEntry, needle: string): boolean {
  if (entry.kind === "entry") return matchesQuery(entry.label, "entry", needle, entry.keywords);
  if (entry.kind === "tab") return matchesQuery(entry.label, entry.path, needle, entry.keywords);
  return moduleMatchesQuery(entry, needle);
}

function pinnedEntry(input: PaletteEntryInput): Extract<PaletteEntry, { kind: "entry" }> {
  return {
    kind: "entry",
    label: input.label,
    keywords: input.keywords ?? [],
    group: "entry",
    open: false,
    closable: false,
  };
}

export function buildPaletteEntries(
  openFiles: readonly string[],
  modules: readonly PaletteModule[],
  query: string,
  tabMeta: Record<string, PaletteTabMeta> = {},
  recentOpened: readonly RecentOpenedEntry[] = [],
  entry: PaletteEntryInput | null = null,
): PaletteEntry[] {
  const catalog = new Map(modules.map((module) => [module.slug, module]));
  const openTabSet = new Set(openFiles);
  const needle = query.trim().toLowerCase();
  const pinned = entry ? pinnedEntry(entry) : null;
  const pinnedMatches = pinned !== null && entryMatchesQuery(pinned, needle);

  if (!needle) {
    const openEntries = openFiles.map((path) =>
      tabEntry(path, catalog, tabMeta, "open-tabs", true, true));
    const seen = new Set<string>(openFiles);
    const recentEntries: PaletteEntry[] = [];
    for (const item of recentOpened) {
      const key = recentOpenedKey(item);
      if (seen.has(key)) continue;
      if (item.kind === "file") {
        seen.add(key);
        recentEntries.push(tabEntry(item.path, catalog, tabMeta, "recent", false, false));
        continue;
      }
      const module = catalog.get(item.slug);
      // Stale module slugs unknown to the catalog are dropped at build time.
      if (!module) continue;
      seen.add(key);
      recentEntries.push(moduleEntry(module, "recent"));
    }
    const moduleEntries = sortedModules(catalog)
      .filter((module) => !seen.has(artifactTabKey(module.slug)))
      .map((module) => moduleEntry(module, "modules"));
    return [...(pinned ? [pinned] : []), ...openEntries, ...recentEntries, ...moduleEntries];
  }

  // Query state: open tabs and unified recent entries merge in most recent
  // order (open tabs absent from the recent list follow), deduplicated.
  const seen = new Set<string>();
  const ordered: PaletteEntry[] = [];
  const pushModule = (slug: string, group: "recent" | "modules") => {
    const key = artifactTabKey(slug);
    if (seen.has(key)) return;
    const module = catalog.get(slug);
    // Stale module slugs unknown to the catalog are dropped at build time.
    if (!module) return;
    seen.add(key);
    if (openTabSet.has(key)) {
      ordered.push(tabEntry(key, catalog, tabMeta, "open-tabs", true, false));
    } else {
      ordered.push(moduleEntry(module, group));
    }
  };
  for (const item of recentOpened) {
    if (item.kind === "file") {
      if (seen.has(item.path)) continue;
      seen.add(item.path);
      ordered.push(tabEntry(
        item.path,
        catalog,
        tabMeta,
        openTabSet.has(item.path) ? "open-tabs" : "recent",
        openTabSet.has(item.path),
        false,
      ));
    } else {
      pushModule(item.slug, "recent");
    }
  }
  for (const path of openFiles) {
    if (seen.has(path)) continue;
    seen.add(path);
    ordered.push(tabEntry(path, catalog, tabMeta, "open-tabs", true, false));
  }
  const matching = ordered.filter((entry) => entryMatchesQuery(entry, needle));
  const remainingModules = sortedModules(catalog)
    .filter((module) => !seen.has(artifactTabKey(module.slug)))
    .filter((module) => moduleMatchesQuery(module, needle))
    .map((module) => moduleEntry(module, "modules"));
  return [...(pinnedMatches && pinned ? [pinned] : []), ...matching, ...remainingModules];
}

/** Merge backend file-search results into the flat query list (todo 5176):
 * known recently opened files first in recent order, remaining results in API
 * order, then matching recent modules (in recent order), then remaining
 * matching modules sorted by label and slug, deduplicated in the same list. */
export function buildBackendResultEntries(
  files: readonly string[],
  recentOpened: readonly RecentOpenedEntry[],
  modules: readonly PaletteModule[],
  query: string,
  tabMeta: Record<string, PaletteTabMeta> = {},
  openFiles: readonly string[] = [],
  entry: PaletteEntryInput | null = null,
): PaletteEntry[] {
  const catalog = new Map(modules.map((module) => [module.slug, module]));
  const openTabSet = new Set(openFiles);
  const fileSet = new Set(files);
  const needle = query.trim().toLowerCase();
  const pinned = entry ? pinnedEntry(entry) : null;
  const pinnedMatches = pinned !== null && entryMatchesQuery(pinned, needle);
  const seen = new Set<string>();
  const orderedFiles: string[] = [];
  for (const item of recentOpened) {
    if (item.kind !== "file" || !fileSet.has(item.path) || seen.has(item.path)) continue;
    seen.add(item.path);
    orderedFiles.push(item.path);
  }
  for (const path of files) {
    if (seen.has(path)) continue;
    seen.add(path);
    orderedFiles.push(path);
  }
  const entries: PaletteEntry[] = orderedFiles.map((path) => tabEntry(
    path,
    catalog,
    tabMeta,
    openTabSet.has(path) ? "open-tabs" : "recent",
    openTabSet.has(path),
    false,
  ));
  for (const item of recentOpened) {
    if (item.kind !== "module") continue;
    const key = artifactTabKey(item.slug);
    if (seen.has(key)) continue;
    const module = catalog.get(item.slug);
    if (!module) continue;
    seen.add(key);
    if (!moduleMatchesQuery(module, needle)) continue;
    entries.push(openTabSet.has(key)
      ? tabEntry(key, catalog, tabMeta, "open-tabs", true, false)
      : moduleEntry(module, "recent"));
  }
  for (const module of sortedModules(catalog)) {
    const key = artifactTabKey(module.slug);
    if (seen.has(key)) continue;
    if (!moduleMatchesQuery(module, needle)) continue;
    seen.add(key);
    entries.push(openTabSet.has(key)
      ? tabEntry(key, catalog, tabMeta, "open-tabs", true, false)
      : moduleEntry(module, "modules"));
  }
  return [...(pinnedMatches && pinned ? [pinned] : []), ...entries];
}
