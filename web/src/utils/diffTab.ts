// Diff tab identity and its browser-local state (todo 4701).
//
// A diff tab's key is the only durable record that a tab is a diff: the key
// format `diff:<absolute path>` was already persisted in the workspace caches,
// so classification reads the prefix instead of a session-only Set. The
// worktree a tab renders lives beside the persisted workspace instead of in the
// URL: every open diff tab keeps its own worktree across a reload, and the URL
// stays free of view state (no shareable deep link, no history entry).
export const DIFF_TAB_PREFIX = "diff:";

/** Browser-local diff tab key -> worktree map (per account, cleared on switch). */
export const DIFF_WORKDIRS_KEY = "diff.workDirs.v1";

/** Where the worktree of each diff tab comes from, keyed by tab key. */
export type DiffWorkDirs = Record<string, string>;

export function isDiffTab(key: string | null | undefined): key is string {
  return !!key && key.startsWith(DIFF_TAB_PREFIX);
}

export function diffTabKey(path: string): string {
  return `${DIFF_TAB_PREFIX}${path}`;
}

/** File path a diff tab renders: prefix and any leading `./` removed. */
export function diffTabPath(key: string): string {
  return key.replace(/^diff:/, "").replace(/^\.\//, "");
}

/**
 * Read the persisted diff tab -> worktree map. Malformed JSON, a non-object
 * value, and entries that do not name a diff tab or a non-empty string worktree
 * are dropped instead of failing the restore.
 */
export function readDiffWorkDirs(storage: Storage): DiffWorkDirs {
  let raw: unknown;
  try {
    raw = JSON.parse(storage.getItem(DIFF_WORKDIRS_KEY) || "{}");
  } catch {
    return {};
  }
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const workDirs: DiffWorkDirs = {};
  for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
    if (isDiffTab(key) && typeof value === "string" && value) workDirs[key] = value;
  }
  return workDirs;
}

/**
 * Persist the map, keeping only the diff tabs still open. Pruning here keeps a
 * tab dropped by a workspace reconciliation from leaving a stale worktree
 * behind; the key itself disappears once no diff tab is open.
 */
export function writeDiffWorkDirs(
  storage: Storage,
  workDirs: DiffWorkDirs,
  openTabs: readonly string[],
): void {
  const open = new Set(openTabs);
  const kept: DiffWorkDirs = {};
  for (const [key, workDir] of Object.entries(workDirs)) {
    if (open.has(key)) kept[key] = workDir;
  }
  try {
    if (Object.keys(kept).length === 0) storage.removeItem(DIFF_WORKDIRS_KEY);
    else storage.setItem(DIFF_WORKDIRS_KEY, JSON.stringify(kept));
  } catch {
    // Quota / unavailable storage: keep the previous map, the next write retries.
  }
}
