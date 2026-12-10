// Diff tab identity and its URL representation (todo 4701).
//
// A diff tab's key is the only durable record that a tab is a diff: the key
// format `diff:<absolute path>` was already persisted in the workspace caches,
// so classification reads the prefix instead of a session-only Set. The URL
// `?diff=&dir=` carries the active diff so a reload, a back/forward step or a
// shared link resolves to the same file in the same worktree.
export const DIFF_TAB_PREFIX = "diff:";

/** Where the worktree of each diff tab comes from, keyed by tab key. */
export type DiffWorkDirs = Record<string, string>;

export interface DiffSearch {
  path: string;
  workDir: string | null;
}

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

/** Read `?diff=&dir=`; null when the URL names no diff tab. */
export function readDiffSearch(search: string): DiffSearch | null {
  const params = new URLSearchParams(search);
  const path = params.get("diff");
  if (!path) return null;
  return { path, workDir: params.get("dir") || null };
}

/** Query params for one diff tab; `dir` is omitted when the worktree is unknown. */
export function diffSearchParams(path: string, workDir?: string | null): URLSearchParams {
  const params = new URLSearchParams();
  params.set("diff", path);
  if (workDir) params.set("dir", workDir);
  return params;
}
