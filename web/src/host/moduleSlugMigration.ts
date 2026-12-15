import { modulesFromPayload } from "./artifacts";

export function hasEnabledFood(modules: unknown): boolean {
  return modulesFromPayload(modules).some((module) => module.slug === "food" && module.enabled);
}

export function migrateFoodTabs<T extends { openTabs: string[]; active: string | null; preview: string | null }>(
  snapshot: T,
  modules: unknown,
): T {
  if (!hasEnabledFood(modules)) return snapshot;
  const rename = (path: string | null) => path === "ui:eat" ? "ui:food" : path;
  if (!snapshot.openTabs.includes("ui:eat") && snapshot.active !== "ui:eat" && snapshot.preview !== "ui:eat") return snapshot;
  return {
    ...snapshot,
    openTabs: [...new Set(snapshot.openTabs.map((path) => path === "ui:eat" ? "ui:food" : path))],
    active: rename(snapshot.active),
    preview: rename(snapshot.preview),
  };
}

/**
 * Todo 4797: the standalone RSS detail tab retired into the unified link list.
 * Rename any restored `ui:rss` tab (open, active or preview) to `ui:link` and
 * report whether one was found, so App can latch the RSS filter + notice.
 */
export function migrateRssTabs<T extends { openTabs: string[]; active: string | null; preview: string | null }>(
  snapshot: T,
): { snapshot: T; migrated: boolean } {
  const rss = (path: string | null) => path === "ui:rss";
  if (!snapshot.openTabs.includes("ui:rss") && !rss(snapshot.active) && !rss(snapshot.preview)) {
    return { snapshot, migrated: false };
  }
  const rename = (path: string | null) => path === "ui:rss" ? "ui:link" : path;
  return {
    snapshot: {
      ...snapshot,
      openTabs: [...new Set(snapshot.openTabs.map((path) => rename(path) ?? path))],
      active: rename(snapshot.active),
      preview: rename(snapshot.preview),
    },
    migrated: true,
  };
}
