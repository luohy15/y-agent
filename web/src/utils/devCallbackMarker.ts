// Display-only detection for the trailing dev callback marker the API appends
// to a dispatch message (`storage.dto.chat.append_callback_marker`). Detection
// reads the stored string and never rewrites it: the stored message and the
// model-facing prompt keep the marker line verbatim, presentation only renders
// it as a structured footer with the raw line expandable.
//
// Only a single marker line at the very end of the message counts:
//   `[dev-callback] {"phase":"...","verdict":"...",...}`.
// Trailing whitespace/newlines are tolerated. Anything else (no marker, marker
// not at the end, invalid JSON, non-object, missing/invalid phase or verdict)
// returns the content unchanged so wording drift degrades to the raw text
// instead of hiding or rewriting a character.

export const DEV_CALLBACK_MARKER = "[dev-callback]";

const CALLBACK_LINE_RE = /^\[dev-callback\][ \t]+(\{.*\})$/;

export interface DevCallback {
  phase: string;
  verdict: string;
  candidate?: string;
  worktree?: string;
  evidence?: string;
}

export interface DevCallbackSplit {
  callback: DevCallback | null;
  rawLine: string | null;
  cleanContent: string;
}

function nonEmptyString(value: unknown): string | undefined {
  return typeof value === "string" && value.trim().length > 0 ? value : undefined;
}

export function splitDevCallbackMarker(content: string): DevCallbackSplit {
  const unchanged: DevCallbackSplit = { callback: null, rawLine: null, cleanContent: content };
  const trimmed = content.replace(/\s+$/, "");
  if (!trimmed) return unchanged;
  const lineStart = trimmed.lastIndexOf("\n") + 1;
  const line = trimmed.slice(lineStart);
  const match = line.match(CALLBACK_LINE_RE);
  if (!match) return unchanged;
  let parsed: unknown;
  try {
    parsed = JSON.parse(match[1]);
  } catch {
    return unchanged;
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return unchanged;
  const record = parsed as Record<string, unknown>;
  const phase = nonEmptyString(record.phase);
  const verdict = nonEmptyString(record.verdict);
  if (phase === undefined || verdict === undefined) return unchanged;
  const callback: DevCallback = { phase, verdict };
  const candidate = nonEmptyString(record.candidate);
  if (candidate !== undefined) callback.candidate = candidate;
  const worktree = nonEmptyString(record.worktree);
  if (worktree !== undefined) callback.worktree = worktree;
  const evidence = nonEmptyString(record.evidence);
  if (evidence !== undefined) callback.evidence = evidence;
  let cleanContent = lineStart > 0 ? content.slice(0, lineStart - 1) : "";
  if (lineStart > 0 && cleanContent.endsWith("\r")) cleanContent = cleanContent.slice(0, -1);
  return { callback, rawLine: line, cleanContent };
}

export type VerdictTone = "success" | "warning" | "danger" | "pending" | "other";

const VERDICT_TONES: Record<string, VerdictTone> = {
  done: "success",
  approved: "success",
  succeeded: "success",
  "request-changes": "warning",
  "checks-failed": "danger",
  failed: "danger",
  pending: "pending",
};

export function verdictTone(verdict: string): VerdictTone {
  return VERDICT_TONES[verdict] ?? "other";
}

const CALLBACK_VALUE_LIMIT = 7;

export function truncateCallbackValue(value: string): string {
  return value.length > CALLBACK_VALUE_LIMIT ? value.slice(0, CALLBACK_VALUE_LIMIT) : value;
}

/** Visible label for an evidence path: the message-body note/path chip rule
 * shows only the file name (basename). The full path stays in the tooltip. */
export function callbackEvidenceLabel(evidence: string): string {
  const slash = evidence.lastIndexOf("/");
  return slash >= 0 && slash < evidence.length - 1 ? evidence.slice(slash + 1) : evidence;
}
