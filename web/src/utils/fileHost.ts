// Host-side file control-plane gestures for modules/file (plan sub-task H2/C1,
// pages/plan-3068-file-module.md decision 6). Pure helpers so App.tsx can wire
// host commands / retained context without bloating the shell, and so unit
// tests can exercise payload parsing without mounting App.
import { useEffect } from "react";
import { setArtifactIntent } from "../host/intents";
import { parseLinkTab } from "./linkTab";
import { isSharedItemTabKey } from "./sharedItemTabs";
import { parseTodoTab } from "./todoTab";

export interface FileLocationContext {
  vmName: string | null;
  workDir: string | null;
}

/** Host -> file artifact retained state, published under the single `"file"`
 * slug. `left` and `right` are always both present. Both use the default VM
 * (the host header has no node picker, todo 4656): right mirrors
 * `effectiveWorkDir`, left the default work dir. A panel mount picks its own
 * half via `usePanelLocation()`. Top-level `nonce` is the shell refresh signal
 * (modules/note convention): the host republishes with a fresh value when the
 * right activity rail wants a list refresh. Every publish below reads and
 * re-sends the halves it isn't updating. */
export type FileRevealLocation = "left" | "right";

/** One-shot "scroll a Files tree to this path" signal. `nonce` rises on every
 * publish so a repeated click is distinct from a retained intent. `location`
 * selects the panel that consumes it (missing means left for older hosts).
 * Not persisted; a later context or list-refresh publish keeps the same value. */
export interface FileRevealIntent {
  path: string;
  nonce: number;
  location?: FileRevealLocation;
}

export interface FileArtifactIntent {
  left: FileLocationContext;
  right: FileLocationContext;
  nonce?: number;
  reveal?: FileRevealIntent;
}

const EMPTY_LOCATION: FileLocationContext = { vmName: null, workDir: null };

// Module-scoped mirror of the single published value, so each publish call
// can merge in the half it isn't updating.
let lastLeft: FileLocationContext = EMPTY_LOCATION;
let lastRight: FileLocationContext = EMPTY_LOCATION;
let lastNonce = 0;
let lastReveal: FileRevealIntent | undefined;

function publish(): void {
  setArtifactIntent("file", {
    left: lastLeft,
    right: lastRight,
    nonce: lastNonce,
    ...(lastReveal ? { reveal: lastReveal } : {}),
  } satisfies FileArtifactIntent);
}

export function publishFileContext(
  leftVmName: string | null,
  leftWorkDir: string | null,
  rightVmName: string | null,
  rightWorkDir: string | null,
): void {
  lastLeft = { vmName: leftVmName, workDir: leftWorkDir };
  lastRight = { vmName: rightVmName, workDir: rightWorkDir };
  publish();
}

/** Publish the retained per-location file context whenever either location's
 * vmName/workDir changes (including to/from null). */
export function usePublishFileContext(
  leftVmName: string | null,
  leftWorkDir: string | null,
  rightVmName: string | null,
  rightWorkDir: string | null,
): void {
  useEffect(() => {
    publishFileContext(leftVmName, leftWorkDir, rightVmName, rightWorkDir);
  }, [leftVmName, leftWorkDir, rightVmName, rightWorkDir]);
}

/** Host -> file artifact list-refresh signal. Bumps the top-level `nonce`
 * without touching left/right, so the right activity rail refresh
 * button keeps working after the C1 cut. */
export function publishFileRefresh(): void {
  lastNonce = Date.now();
  publish();
}

/** Host -> file artifact directory reveal. Keeps the list refresh nonce. The
 * reveal nonce is strictly increasing so two clicks in the same millisecond
 * still count as two reveals. A right reveal may carry a workDir root (todo
 * 4787): retarget the right location's context before publishing so a todo
 * artifact path under the workspace resolves against its own root. */
export function publishFileReveal(
  path: string,
  location: FileRevealLocation = "left",
  workDir?: string | null,
): void {
  if (location === "right" && typeof workDir === "string" && workDir.length > 0) {
    lastRight = { ...lastRight, workDir };
  }
  const now = Date.now();
  const prev = lastReveal?.nonce ?? 0;
  lastReveal = { path, location, nonce: now > prev ? now : prev + 1 };
  publish();
}

/** Parse `{ path, location?, workDir? }` from a `file.reveal` host-command
 * payload; `undefined` means malformed (missing/non-string `path`, or an
 * unknown `location`). `location` defaults to `left`; non-string `workDir`
 * normalizes to null. */
export function fileRevealPayload(
  payload: unknown,
): { path: string; location: FileRevealLocation; workDir: string | null } | undefined {
  if (!payload || typeof payload !== "object") return undefined;
  const { path, location, workDir } = payload as {
    path?: unknown;
    location?: unknown;
    workDir?: unknown;
  };
  if (typeof path !== "string") return undefined;
  if (location !== undefined && location !== "left" && location !== "right") return undefined;
  return {
    path,
    location: location ?? "left",
    workDir: typeof workDir === "string" ? workDir : null,
  };
}

/** Parse `{ path, vmName?, workDir?, line? }` from a `file.open` host-command
 * payload; `undefined` means malformed (missing/non-string `path`). */
export function fileOpenPayload(
  payload: unknown,
): { path: string; vmName: string | null; workDir: string | null; line?: number } | undefined {
  if (!payload || typeof payload !== "object") return undefined;
  const { path, vmName, workDir, line } = payload as {
    path?: unknown;
    vmName?: unknown;
    workDir?: unknown;
    line?: unknown;
  };
  if (typeof path !== "string") return undefined;
  return {
    path,
    vmName: typeof vmName === "string" ? vmName : null,
    workDir: typeof workDir === "string" ? workDir : null,
    ...(typeof line === "number" && Number.isFinite(line) ? { line } : {}),
  };
}

/** Parse `{ vmName?, workDir? }` from a `file.search` host-command payload.
 * Both fields are optional; a missing/malformed payload just yields nulls. */
export function fileSearchPayload(payload: unknown): { vmName: string | null; workDir: string | null } {
  if (!payload || typeof payload !== "object") return { vmName: null, workDir: null };
  const { vmName, workDir } = payload as { vmName?: unknown; workDir?: unknown };
  return {
    vmName: typeof vmName === "string" ? vmName : null,
    workDir: typeof workDir === "string" ? workDir : null,
  };
}

/** Host special/module-detail tabs (not ordinary files). Ordinary file paths
 * rejoin the host strip as opaque tab ids (todo 3084); this helper still
 * classifies special identities for restore/filter. */
export function isHostWorkspaceTab(path: string): boolean {
  if (!path) return false;
  if (path.startsWith("ui:") || path.startsWith("artifact:") || path.startsWith("diff:") || isSharedItemTabKey(path)) return true;
  // A per-link record tab (`link:<link_id>`, todo 4774) is host-special, not an
  // ordinary file: its key carries a link id, never a path.
  if (parseLinkTab(path)) return true;
  // A per-todo record tab (`todo:<id>`, todo 4816) is host-special, not an
  // ordinary file: its key carries a todo id, never a path.
  if (parseTodoTab(path)) return true;
  // Ordinary host tab ids are JSON.stringify([vm, workDir, path]).
  if (path.startsWith("[")) return false;
  // Authenticated `trace.md` is retired (todo 3179 H3), and so are the
  // `link.md` / `links.md` specials (todo 3708: Links and RSS are modules);
  // public FileViewer keeps its own permanent tab and never uses this host
  // classification helper.
  return false;
}

export function isOrdinaryFilePath(path: string): boolean {
  const p = path.replace(/^\.\//, "");
  return !!p && !isHostWorkspaceTab(p) && !p.startsWith("[");
}

/** Special host tabs + ordinary descriptor keys. */
export function isHostTabKey(path: string, ordinaryIds?: ReadonlySet<string> | Record<string, unknown>): boolean {
  if (isHostWorkspaceTab(path)) return true;
  if (!ordinaryIds) return false;
  if (ordinaryIds instanceof Set) return ordinaryIds.has(path);
  return path in ordinaryIds;
}
