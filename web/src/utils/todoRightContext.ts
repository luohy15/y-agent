// Host right-panel todo scope (todo 5247). All right panels are scoped to the
// host's selected todo (`chatListTraceId`): the File panel roots at that todo's
// active worktree, else its workspace `assets/<todo-id>-*` directory, and the
// Diff panel roots at the active worktree only. Pure helpers keep the URL
// shapes, root selection, and note-reveal path adaptation testable without
// mounting App.
import { API } from "../api";

export interface DevWorktreeRow {
  worktree_id?: string;
  name?: string;
  project_path?: string;
  worktree_path?: string;
  branch?: string;
  status?: string;
  todo_id?: string | null;
}

export interface TodoRightRoots {
  /** Active worktree path, null when the todo has none. */
  worktreePath: string | null;
  /** Main repository path of the active worktree (for reveal rebasing). */
  projectPath: string | null;
  /** Right Files panel root: worktree, else assets/<todo-id>-*. */
  fileRoot: string | null;
  /** Right Diff panel root: active worktree only. */
  diffRoot: string | null;
}

export const EMPTY_TODO_RIGHT_ROOTS: TodoRightRoots = {
  worktreePath: null,
  projectPath: null,
  fileRoot: null,
  diffRoot: null,
};

function trimmedString(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function normalizePath(path: string): string {
  const collapsed = path.replace(/\/{2,}/g, "/");
  if (collapsed.length > 1 && collapsed.endsWith("/")) return collapsed.replace(/\/+$/, "");
  return collapsed;
}

function joinPath(root: string | null, ...parts: string[]): string {
  const suffix = parts.filter((part) => part !== "").join("/");
  if (!root || !root.trim()) return suffix;
  return normalizePath(`${root.replace(/\/+$/, "")}/${suffix}`);
}

/** `/api/dev-worktree/list` query for the selected todo: active rows only,
 * newest-updated first server-side, one row so a multi-worktree todo picks the
 * latest updated one. */
export function buildTodoWorktreesUrl(todoId: string | null): string | null {
  if (!todoId) return null;
  const params = new URLSearchParams({
    status: "active",
    todo_id: todoId,
    limit: "1",
  });
  return `${API}/api/dev-worktree/list?${params.toString()}`;
}

/** Active worktree row (latest updated) from the list payload. */
export function pickActiveWorktree(rows: unknown): DevWorktreeRow | null {
  if (!Array.isArray(rows)) return null;
  for (const row of rows) {
    if (!row || typeof row !== "object") continue;
    const record = row as DevWorktreeRow;
    if (record.status && record.status !== "active") continue;
    if (!trimmedString(record.worktree_path)) continue;
    return record;
  }
  return null;
}

/** `/api/module/file/list` URL used only when a todo has no active worktree, to
 * discover its `assets/<todo-id>-*` directory. */
export function buildAssetsListUrl(workDir: string | null): string {
  const params = new URLSearchParams({ path: "assets" });
  if (workDir) params.set("work_dir", workDir);
  return `${API}/api/module/file/list?${params.toString()}`;
}

/** First directory under `assets/` whose name starts with `<todo-id>-`. */
export function pickTodoAssetsDir(entries: unknown, todoId: string | null): string | null {
  if (!todoId || !Array.isArray(entries)) return null;
  const prefix = `${todoId}-`;
  const matches: string[] = [];
  for (const entry of entries) {
    if (!entry || typeof entry !== "object") continue;
    const record = entry as { name?: unknown; type?: unknown };
    if (record.type !== "directory") continue;
    const name = trimmedString(record.name);
    if (name && name.startsWith(prefix)) matches.push(name);
  }
  if (matches.length === 0) return null;
  matches.sort((a, b) => a.localeCompare(b));
  return matches[0];
}

export function resolveTodoRightRoots(input: {
  todoId: string | null;
  worktree: DevWorktreeRow | null;
  assetsDir: string | null;
  workspaceDir: string | null;
}): TodoRightRoots {
  if (!input.todoId) return EMPTY_TODO_RIGHT_ROOTS;
  const worktreePath = trimmedString(input.worktree?.worktree_path);
  const projectPath = trimmedString(input.worktree?.project_path);
  const assetsRoot = input.assetsDir
    ? joinPath(trimmedString(input.workspaceDir), "assets", input.assetsDir)
    : null;
  return {
    worktreePath,
    projectPath,
    fileRoot: worktreePath ?? assetsRoot,
    diffRoot: worktreePath,
  };
}

function isUnderRoot(path: string, root: string): boolean {
  return path === root || path.startsWith(`${root}/`);
}

/** Whether an absolute path lies under `root` (normalized, root-inclusive). */
export function isPathUnderRoot(path: string, root: string): boolean {
  return isUnderRoot(normalizePath(path), normalizePath(root));
}

/** Adapt a note DIR `file.reveal` path to the todo-scoped right Files root:
 * resolve a workspace-relative content key, keep an absolute path already under
 * the root, or rebase a main-repository path onto the active worktree. */
export function adaptRightRevealPath(input: {
  path: string;
  root: string | null;
  projectPath: string | null;
  workspaceDir: string | null;
}): string {
  let path = normalizePath(input.path.trim());
  if (!path) return path;
  if (!path.startsWith("/")) {
    const base = trimmedString(input.workspaceDir);
    if (base) path = joinPath(base, path);
  }
  const root = input.root ? normalizePath(input.root) : null;
  if (!root) return path;
  if (isUnderRoot(path, root)) return path;
  const projectPath = input.projectPath ? normalizePath(input.projectPath) : null;
  if (projectPath && isUnderRoot(path, projectPath)) {
    const suffix = path.slice(projectPath.length).replace(/^\/+/, "");
    return suffix ? joinPath(root, suffix) : root;
  }
  return path;
}
