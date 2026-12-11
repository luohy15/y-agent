const URL_SCHEME_RE = /^[a-z][a-z0-9+.-]*:/i;
const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/;

function decodePath(path: string): string | null {
  try {
    return decodeURI(path);
  } catch {
    return null;
  }
}

/**
 * A link target must be fully decoded before any boundary check: `decodeURI`
 * leaves `%2F`, `%3F` and similar reserved escapes encoded, so an encoded
 * absolute path or query would slip through as a literal filename.
 */
function decodeComponentPath(path: string): string | null {
  try {
    return decodeURIComponent(path);
  } catch {
    return null;
  }
}

export function isFileLikePath(path: string): boolean {
  const segments = path.split("/").filter(Boolean);
  const name = segments[segments.length - 1] || "";
  return name.includes(".");
}

export function isRelativeLocalHref(href: string): boolean {
  return !/^(https?:\/\/|mailto:|#|\/)/.test(href);
}

export function isAbsoluteHttpHref(href: string): boolean {
  return /^https?:\/\//i.test(href);
}

/**
 * Resolve a relative link against the document that contains it.
 *
 * The href is percent-decoded first; a malformed escape, a URL scheme, a query
 * string, a control character, a protocol-relative `//` or a path that decodes
 * to an absolute one is rejected. Segments are then joined without adding a
 * leading slash, so the result can never become a filesystem absolute path on
 * its own; a `..` that would climb above the base's root is rejected rather
 * than normalized (path traversal, todo 4719).
 *
 * An absolute `baseFilePath` anchors at the filesystem root, so a result may
 * still leave the document's directory. Workspace containment is the caller's
 * policy and belongs to the optional `MarkdownPathVerifier` (or resolver), not
 * to this string helper.
 */
export function resolveRelativeFilePath(baseFilePath: string, href: string): string | null {
  if (!href || CONTROL_CHAR_RE.test(href)) return null;
  if (href.startsWith("#") || href.startsWith("//") || URL_SCHEME_RE.test(href)) return null;

  // Drop a `#fragment` the way Markdown links use it; the file is the target.
  const pathWithoutFragment = href.split("#", 1)[0];
  if (!pathWithoutFragment) return null;

  const decoded = decodeComponentPath(pathWithoutFragment);
  if (!decoded) return null;
  if (decoded.startsWith("/")) return null;
  if (CONTROL_CHAR_RE.test(decoded) || decoded.includes("?") || URL_SCHEME_RE.test(decoded)) return null;

  const dir = baseFilePath.includes("/") ? baseFilePath.substring(0, baseFilePath.lastIndexOf("/") + 1) : "";
  const parts = (dir + decoded).split("/");
  const resolved: string[] = [];
  for (const part of parts) {
    if (part === "..") {
      // Only the leading empty segment of a filesystem-absolute base can be
      // popped by a `..`; going above it is traversal, not normalization.
      if (resolved.length === 0 || (resolved.length === 1 && resolved[0] === "")) return null;
      resolved.pop();
    } else if (part !== ".") {
      resolved.push(part);
    }
  }
  // `..` can consume the entire relative result (`('pages/a.md', '..')`); an
  // empty string is not a path, so callers that test `!== null` get null.
  if (resolved.length === 0) return null;
  return resolved.join("/");
}

export interface LocalFileLinkOptions {
  allowRelative?: boolean;
}

export interface LocalFileReference {
  path: string;
  line?: number;
  column?: number;
}

function splitLineSuffix(path: string): LocalFileReference | null {
  const match = path.match(/^(.*?):(\d+)(?::(\d+))?$/);
  if (!match) return { path };

  const [, strippedPath, lineRaw, columnRaw] = match;
  const line = Number(lineRaw);
  if (!Number.isSafeInteger(line) || line < 1) return null;

  const result: LocalFileReference = { path: strippedPath, line };
  if (columnRaw !== undefined) {
    const column = Number(columnRaw);
    if (!Number.isSafeInteger(column) || column < 1) return null;
    result.column = column;
  }
  return result;
}

export function parseLocalFileReference(href?: string | null, options: LocalFileLinkOptions = {}): LocalFileReference | null {
  if (!href) return null;
  const allowRelative = options.allowRelative ?? true;
  if (CONTROL_CHAR_RE.test(href)) return null;
  if (href.startsWith("#") || URL_SCHEME_RE.test(href) || href.startsWith("//")) return null;

  const pathWithoutFragment = href.split("#", 1)[0];
  const decoded = decodePath(pathWithoutFragment);
  if (!decoded) return null;
  if (decoded.includes("?")) return null;

  const parts = decoded.split("/");
  if (parts.includes("..")) return null;

  const isAbsolutePath = decoded.startsWith("/");
  const isRelativePath = decoded.startsWith("./") || decoded.includes("/");
  if (!isAbsolutePath && (!allowRelative || !isRelativePath)) return null;

  const reference = splitLineSuffix(decoded);
  if (!reference) return null;
  if (!isFileLikePath(reference.path)) return null;

  return reference;
}

export function localFilePathFromMarkdownHref(href?: string | null, options: LocalFileLinkOptions = {}): string | null {
  return parseLocalFileReference(href, options)?.path ?? null;
}

/** A known work-dir root, normalized for boundary comparison; null when unset. */
function knownWorkDirRoot(value: string | null | undefined): string | null {
  if (!value || !value.startsWith("/")) return null;
  return value.length > 1 ? value.replace(/\/+$/, "") : value;
}

/**
 * Work-directory root for a file tab, derived from the path being opened.
 *
 * The chat bubble builds an absolute path from its own work dir, while the
 * trace note list sends `workDir: null` (todo 4719). Both then reached
 * `makeFileTab` with a work dir that does not contain the file, so the viewer
 * resolved `pages/*.md` against the wrong root and every existence check 404'd.
 * The one tab entry point therefore picks the most specific known root that
 * actually contains an absolute path. Roots match on a segment boundary, so
 * `/ws/pref` never claims `/ws/prefix/a.md`. A relative path keeps the caller's
 * value untouched, and when no root contains the path that value is preserved
 * instead of being invented.
 */
export function fileTabWorkDir(
  path: string,
  callerWorkDir: string | null,
  chatWorkDir: string | null,
  defaultWorkDir: string | null,
): string | null {
  if (!path.startsWith("/")) return callerWorkDir;
  let best: string | null = null;
  for (const candidate of [callerWorkDir, chatWorkDir, defaultWorkDir]) {
    const root = knownWorkDirRoot(candidate);
    if (!root) continue;
    if (path !== root && !path.startsWith(`${root}/`)) continue;
    if (best === null || root.length > best.length) best = root;
  }
  return best ?? callerWorkDir;
}
