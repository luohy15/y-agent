// Entity reference rules for the shared Markdown leaf and the chat bubble
// (todo 5011). Generalizes the chat-id reference rules (todo 4730) to every
// taggable entity type:
//
// - A Markdown link `[label](<entity_type>://<id>)` is the canonical wire form
//   the composer appends on send. The id is percent-encoded so any id
//   character survives the URI. `parseEntityHref` decodes it.
// - Inline code keeps the existing bare 6-hex chat id plus typed forms for all
//   entity types (`` `chat:b548cc` ``, `` `todo:5011` ``), and recognizes
//   note `content_key` paths (`` `journals/2026-12-24.md` ``) and file-shaped
//   workspace `assets/` paths (`` `assets/5027-email-layout/design-5027.html` ``)
//   as note refs (todo 5028).
// - Prose needs a type keyword (`todo #5011`, `待办 #5011`, `chat b548cc`,
//   `会话 b548cc`); a bare `#5011` is never recognized, and a space-separated
//   form requires an id-shaped token (6-hex or containing a digit) so ordinary
//   words like `link to` stay plain text. Fenced code and link text are the
//   caller's gate, not this module's.
//
// Pure string logic: the remark plugin (`remarkEntityReferences`) turns these
// matches into link nodes and inline-code markers, and the shared
// `MarkdownPathLink` leaf validates existence before rendering a clickable
// reference, falling back to an inert chip when no capability is supplied.

const ENTITY_TYPE_RE = /^[a-z][a-z0-9_]{0,31}$/;
const CHAT_ID_RE = /^[0-9a-f]{6}$/;
const HOST_ID_OR_HEX_RE = /^(?:[0-9]+|[0-9a-f]{6})$/;
const ZERO_WIDTH_RE = /[\u200b-\u200d\ufeff]/g;
const ID_TOKEN_RE = /^[A-Za-z0-9](?:[A-Za-z0-9._~%/-]*[A-Za-z0-9_~%])?$/;
const TRAILING_PUNCT_RE = /[.,;:!?]+$/;
const NOTE_FILE_ROOTS = ["pages", "journals", "finance/tickers"] as const;
const ASSET_FILE_ROOT = "assets";
const NOTE_PATH_MAX_LENGTH = 256;
const NOTE_PATH_FORBIDDEN_RE = /[\u0000-\u001f\u007f\s\\?#:*"<>|]/;
const WORKSPACE_HOME = "/Users/roy/luohy15";
const NOTE_PROSE_SEGMENT_SOURCE = String.raw`[\p{L}\p{N}._~%\-]+`;
const NOTE_PROSE_FIRST_SEGMENT_SOURCE = String.raw`[A-Za-z0-9._~%\-]+`;
const NOTE_PROSE_PATH_RE = new RegExp(
  String.raw`\/Users\/roy\/luohy15\/${NOTE_PROSE_SEGMENT_SOURCE}(?:\/${NOTE_PROSE_SEGMENT_SOURCE})*|(?:${NOTE_PROSE_FIRST_SEGMENT_SOURCE}\/)+${NOTE_PROSE_SEGMENT_SOURCE}`,
  "gu",
);
const PROSE_TRAILING_PUNCT_RE = /[.,;:!?)\]}>'"]+$/;
const PROSE_PATH_BOUNDARY_RE = /[A-Za-z0-9._~%/\-:@=&?#]/;
const DOMAIN_LIKE_SEGMENT_RE = /^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/;
const NON_ENTITY_SCHEMES = new Set([
  "http", "https", "mailto", "tel", "file", "cite", "data", "ftp", "ftps",
  "javascript", "blob", "about", "ws", "wss", "ssh",
]);

/** Host taggable entity types, in picker order. */
export const HOST_ENTITY_TYPES = [
  "todo",
  "chat",
  "note",
  "calendar_event",
  "link",
  "entity",
  "reminder",
  "routine",
  "email",
  "rss_feed",
] as const;

export type HostEntityType = (typeof HOST_ENTITY_TYPES)[number];

export interface EntityReference {
  entityType: string;
  id: string;
}

export interface EntityReferencePart {
  text: string;
  entityType?: string;
  id?: string;
}

export interface EntityContentPart {
  text?: string;
  entityType?: string;
  id?: string;
  label?: string;
}

/** Type keywords accepted in prose and inline code. Order inside each list
 * does not matter; alternation is built longest-first. */
export const TYPE_KEYWORDS: Record<string, readonly string[]> = {
  todo: ["todo", "待办"],
  chat: ["chat id", "chat_id", "chat", "会话"],
  note: ["note", "笔记"],
  entity: ["entity", "知识库实体", "实体"],
  calendar_event: ["calendar_event", "calendar", "日历事件", "日历"],
  link: ["link", "链接"],
  reminder: ["reminder", "提醒"],
  routine: ["routine", "例行任务", "例行"],
  email: ["email", "邮件"],
  rss_feed: ["rss_feed", "rss", "订阅源"],
};

export function isEntityType(value: string): boolean {
  return ENTITY_TYPE_RE.test(value);
}

export function isHostEntityType(value: string): boolean {
  return (HOST_ENTITY_TYPES as readonly string[]).includes(value);
}

function notePathText(value: string | null | undefined): string {
  return typeof value === "string" ? value.replace(ZERO_WIDTH_RE, "").trim() : "";
}

function validNotePathText(text: string): boolean {
  if (!text || text.length > NOTE_PATH_MAX_LENGTH || !text.includes("/")) return false;
  if (text.startsWith("/") || text.endsWith("/") || text.includes("//")) return false;
  if (NOTE_PATH_FORBIDDEN_RE.test(text)) return false;
  return !text.split("/").some((segment) => !segment || segment === "." || segment === "..");
}

/** True when the text is an immediate regular-file path under one of the
 * filesystem-backed note roots (`pages`, `journals`, `finance/tickers`). */
export function isNoteRootFilePath(value: string | null | undefined): boolean {
  const text = notePathText(value);
  if (!validNotePathText(text)) return false;
  for (const root of NOTE_FILE_ROOTS) {
    const prefix = `${root}/`;
    if (text.startsWith(prefix)) return !text.slice(prefix.length).includes("/");
  }
  return false;
}

/** True when the text is a file-shaped path under the workspace `assets/`
 * root: the final segment carries a `.` so `assets/.../<name>` files match while
 * directory paths like `assets/5027-email-layout` stay directories (todo 5028). */
export function isAssetFilePath(value: string | null | undefined): boolean {
  const text = notePathText(value);
  if (!validNotePathText(text)) return false;
  const prefix = `${ASSET_FILE_ROOT}/`;
  if (!text.startsWith(prefix)) return false;
  const lastSegment = text.slice(prefix.length).split("/").pop() ?? "";
  return lastSegment.includes(".");
}

const CHAT_IMAGE_EXT_RE = /\.(?:jpe?g|png|gif|webp)$/i;

function chatImageRelativePath(text: string): string | null {
  if (!text || NOTE_PATH_FORBIDDEN_RE.test(text)) return null;
  let relative: string;
  if (text.startsWith(`${WORKSPACE_HOME}/`)) {
    relative = text.slice(WORKSPACE_HOME.length + 1);
  } else if (text.startsWith("/")) {
    return null;
  } else {
    relative = text;
  }
  if (!relative || relative.endsWith("/") || relative.includes("//")) return null;
  if (relative.split("/").some((segment) => !segment || segment === "." || segment === "..")) return null;
  return CHAT_IMAGE_EXT_RE.test(relative) ? relative : null;
}

/** Absolute workspace path for a supported local chat image file: a
 * workspace-home absolute path or a workspace-relative `assets/...` path with
 * the server's image extensions (case-insensitive). Other relative paths,
 * directories, non-image paths and empty values return null (todo 5057). */
export function chatImageLoadPath(
  value: string | null | undefined,
  noteId?: string | null,
): string | null {
  for (const candidate of [value, noteId]) {
    const text = notePathText(candidate);
    if (!text) continue;
    const isAbsolute = text.startsWith(`${WORKSPACE_HOME}/`);
    const relative = chatImageRelativePath(text);
    if (!relative) continue;
    if (!isAbsolute && !relative.startsWith(`${ASSET_FILE_ROOT}/`)) continue;
    return `${WORKSPACE_HOME}/${relative}`;
  }
  return null;
}

/** True when the value is a local chat image path recognized by
 * `chatImageLoadPath` (todo 5057). */
export function isChatImagePath(
  value: string | null | undefined,
  noteId?: string | null,
): boolean {
  return chatImageLoadPath(value, noteId) !== null;
}

/** Normalize a note path to its home-relative `content_key` candidate. A
 * workspace absolute path (`/Users/roy/luohy15/...`) is mapped to its relative
 * key; other absolute paths, schemes and URLs are rejected. */
export function noteContentKeyFromPath(value: string | null | undefined): string | null {
  const text = notePathText(value);
  if (!text) return null;
  let relative = text;
  if (text.startsWith(`${WORKSPACE_HOME}/`)) {
    relative = text.slice(WORKSPACE_HOME.length + 1);
  } else if (text.startsWith("/")) {
    return null;
  }
  if (!validNotePathText(relative)) return null;
  const firstSegment = relative.split("/")[0] ?? "";
  if (DOMAIN_LIKE_SEGMENT_RE.test(firstSegment)) return null;
  return relative.toLowerCase().endsWith(".md")
    || isNoteRootFilePath(relative)
    || isAssetFilePath(relative)
    ? relative
    : null;
}

/** Note `content_key` path candidate: a home-relative `.md` path, a workspace
 * absolute path inside the home, or an immediate file under a filesystem-backed
 * note root, or a file-shaped path under the workspace assets root. The
 * owner-scoped existence check decides whether it is an actual
 * note; rejected candidates keep their ordinary inline-code / file-link
 * rendering and prose stays original text. */
export function isNotePathCandidate(value: string | null | undefined): boolean {
  return noteContentKeyFromPath(value) !== null;
}

/** Canonical Markdown href for one reference. The caller escapes the label;
 * this only percent-encodes the id so `/`, spaces and punctuation survive. */
export function entityHref(entityType: string, id: string): string {
  return `${entityType}://${encodeURIComponent(id)}`;
}

function validEntityId(id: string): string | null {
  if (!id || id.length > 256) return null;
  if (/[\u0000-\u001f\u007f]/.test(id)) return null;
  return id;
}

/** `todo://5011` / `photo://<uuid>` -> `{ entityType, id }`. Any valid entity
 * type token is accepted here so module-declared carriers work without a host
 * type list; non-entity schemes (http, cite, file) parse as null. */
export function parseEntityHref(href?: string | null): EntityReference | null {
  if (typeof href !== "string" || !href) return null;
  const match = /^([a-z][a-z0-9_]{0,31}):\/\/(.+)$/.exec(href);
  if (!match || NON_ENTITY_SCHEMES.has(match[1])) return null;
  let id: string;
  try {
    id = decodeURIComponent(match[2]);
  } catch {
    return null;
  }
  const valid = validEntityId(id);
  return valid ? { entityType: match[1], id: valid } : null;
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function keywordTable(extraTypes?: readonly string[]): { pattern: string; types: Map<string, string> } {
  const types = new Map<string, string>();
  for (const [entityType, keywords] of Object.entries(TYPE_KEYWORDS)) {
    for (const keyword of keywords) types.set(keyword.toLowerCase(), entityType);
  }
  for (const entityType of extraTypes ?? []) {
    if (!isEntityType(entityType)) continue;
    if (!types.has(entityType)) types.set(entityType, entityType);
  }
  const keywords = [...types.keys()].sort((a, b) => b.length - a.length).map(escapeRegExp);
  return { pattern: keywords.join("|"), types };
}

function isIdShaped(token: string, entityType: string): boolean {
  if (!ID_TOKEN_RE.test(token)) return false;
  if (entityType === "chat") return CHAT_ID_RE.test(token);
  if (entityType === "todo") return HOST_ID_OR_HEX_RE.test(token);
  if (isHostEntityType(entityType)) return CHAT_ID_RE.test(token);
  return CHAT_ID_RE.test(token) || (/\d/.test(token) && token.length >= 4);
}

function usableReference(entityType: string, token: string, explicit: boolean): EntityReference | null {
  const id = validEntityId(token);
  if (!id) return null;
  if (entityType === "chat") return CHAT_ID_RE.test(id) ? { entityType, id } : null;
  if (isHostEntityType(entityType)) {
    if (entityType === "todo") {
      return HOST_ID_OR_HEX_RE.test(id) ? { entityType, id } : null;
    }
    return CHAT_ID_RE.test(id) ? { entityType, id } : null;
  }
  if (!ID_TOKEN_RE.test(id)) return null;
  return explicit || isIdShaped(id, entityType) ? { entityType, id } : null;
}

/** Inline-code reference: existing chat forms (`b548cc`, `chat:b548cc`,
 * `chat f74409`, `#f74409`) plus typed forms for every entity type
 * (`todo:5011`, `note:abc123`, `photo:<uuid>`). A bare non-chat token stays
 * plain code. */
export function entityReferenceFromInlineCode(
  raw: string | null | undefined,
  extraTypes?: readonly string[],
): EntityReference | null {
  if (typeof raw !== "string") return null;
  const text = raw.replace(ZERO_WIDTH_RE, "").trim();
  if (!text) return null;
  if (text.startsWith("#") && CHAT_ID_RE.test(text.slice(1))) {
    return { entityType: "chat", id: text.slice(1) };
  }
  if (CHAT_ID_RE.test(text)) return { entityType: "chat", id: text };
  const noteContentKey = noteContentKeyFromPath(text);
  if (noteContentKey) return { entityType: "note", id: noteContentKey };
  const { pattern, types } = keywordTable(extraTypes);
  if (!pattern) return null;
  const typed = new RegExp(`^(${pattern})\\s*(?::\\/\\/|[:：#])\\s*([A-Za-z0-9][A-Za-z0-9._~%/-]*)$`, "i").exec(text);
  if (typed) {
    const entityType = types.get(typed[1].toLowerCase());
    if (!entityType) return null;
    const reference = usableReference(entityType, typed[2], true);
    if (reference) return reference;
    if (entityType === "note") {
      const typedContentKey = noteContentKeyFromPath(typed[2]);
      if (typedContentKey) return { entityType, id: typedContentKey };
    }
    return null;
  }
  const spaced = new RegExp(`^(${pattern})\\s+([A-Za-z0-9][A-Za-z0-9._~%/-]*)$`, "i").exec(text);
  if (spaced) {
    const entityType = types.get(spaced[1].toLowerCase());
    if (!entityType) return null;
    const reference = usableReference(entityType, spaced[2], false);
    if (reference) return reference;
    if (entityType === "note") {
      const spacedContentKey = noteContentKeyFromPath(spaced[2]);
      if (spacedContentKey) return { entityType, id: spacedContentKey };
    }
    return null;
  }
  return null;
}

interface ProseEntityMatch {
  start: number;
  end: number;
  entityType: string;
  id: string;
  text: string;
}

function findProseNotePathMatches(value: string): ProseEntityMatch[] {
  const matches: ProseEntityMatch[] = [];
  NOTE_PROSE_PATH_RE.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = NOTE_PROSE_PATH_RE.exec(value)) !== null) {
    const raw = match[0];
    const start = match.index;
    const prev = start > 0 ? value[start - 1] : "";
    if (prev && PROSE_PATH_BOUNDARY_RE.test(prev)) {
      NOTE_PROSE_PATH_RE.lastIndex = start + 1;
      continue;
    }
    const trimmed = raw.replace(PROSE_TRAILING_PUNCT_RE, "");
    if (!trimmed) {
      NOTE_PROSE_PATH_RE.lastIndex = start + 1;
      continue;
    }
    const end = start + trimmed.length;
    if (value[end] === "/") {
      NOTE_PROSE_PATH_RE.lastIndex = start + 1;
      continue;
    }
    let tokenStart = start;
    while (tokenStart > 0 && !/\s/.test(value[tokenStart - 1])) tokenStart -= 1;
    const prefix = value.slice(tokenStart, start);
    if (prefix.includes("://") || /^[A-Za-z][A-Za-z0-9+.-]*:$/.test(prefix)) {
      NOTE_PROSE_PATH_RE.lastIndex = start + 1;
      continue;
    }
    const contentKey = noteContentKeyFromPath(trimmed);
    if (!contentKey) {
      NOTE_PROSE_PATH_RE.lastIndex = start + 1;
      continue;
    }
    matches.push({ start, end, entityType: "note", id: contentKey, text: trimmed });
  }
  return matches;
}

/** Prose reference splitter. Recognized references keep their complete source
 * text as `text` so the visible prose never changes; only the renderer changes
 * (chip instead of plain text). Note path strings (`journals/2026-12-24.md`
 * and `/Users/roy/luohy15/...`) are recognized alongside typed references. */
export function splitEntityReferences(
  value: string,
  extraTypes?: readonly string[],
): EntityReferencePart[] {
  const parts: EntityReferencePart[] = [];
  if (!value) return parts;
  const matches: ProseEntityMatch[] = [];
  const { pattern, types } = keywordTable(extraTypes);
  if (pattern) {
    const re = new RegExp(
      `(^|[^A-Za-z0-9_])(${pattern})(\\s*#\\s*|\\s*[:：]\\s*|\\s+)([A-Za-z0-9][A-Za-z0-9._~%/-]*)`,
      "gi",
    );
    for (const match of value.matchAll(re)) {
      const index = match.index ?? 0;
      const lead = match[1] ?? "";
      const keyword = match[2] ?? "";
      const separator = match[3] ?? "";
      const rawId = (match[4] ?? "").replace(TRAILING_PUNCT_RE, "");
      const entityType = types.get(keyword.toLowerCase());
      if (!entityType) continue;
      const explicit = /[#:：]/.test(separator);
      const reference = usableReference(entityType, rawId, explicit);
      if (!reference) continue;
      const start = index + lead.length;
      const end = start + keyword.length + separator.length + rawId.length;
      matches.push({
        start,
        end,
        entityType: reference.entityType,
        id: reference.id,
        text: value.slice(start, end),
      });
    }
  }
  matches.push(...findProseNotePathMatches(value));
  matches.sort((a, b) => a.start - b.start || b.end - a.end);
  let cursor = 0;
  for (const match of matches) {
    if (match.start < cursor) continue;
    if (match.start > cursor) parts.push({ text: value.slice(cursor, match.start) });
    parts.push({ text: match.text, entityType: match.entityType, id: match.id });
    cursor = match.end;
  }
  if (cursor < value.length) parts.push({ text: value.slice(cursor) });
  return parts;
}

function unescapeLinkLabel(label: string): string {
  return label.replace(/\\([\\\]])/g, "$1");
}

/** User-message tokenizer: appended `[label](<type>://<id>)` Markdown links,
 * inline-code references and typed prose references become entity parts while
 * everything else stays literal text. Used by `ChatMessagePresentation`'s user
 * bubble, which renders plain pre-wrapped text rather than full Markdown. */
export function splitEntityContent(
  value: string,
  extraTypes?: readonly string[],
): EntityContentPart[] {
  const parts: EntityContentPart[] = [];
  if (!value) return parts;
  const tokenRe = /\[((?:\\.|[^\]\\])*)\]\(([a-z][a-z0-9_]{0,31}):\/\/([^)\s]+)\)|`([^`\n]+)`/g;
  let cursor = 0;
  const pushText = (text: string) => {
    if (!text) return;
    for (const part of splitEntityReferences(text, extraTypes)) {
      if (part.entityType && part.id) {
        parts.push({ entityType: part.entityType, id: part.id, label: part.text });
      } else {
        parts.push({ text: part.text });
      }
    }
  };
  for (const match of value.matchAll(tokenRe)) {
    const index = match.index ?? 0;
    if (index > cursor) pushText(value.slice(cursor, index));
    if (match[2]) {
      let decoded: string;
      try {
        decoded = decodeURIComponent(match[3]);
      } catch {
        decoded = "";
      }
      const id = validEntityId(decoded);
      if (match[2] && id && !NON_ENTITY_SCHEMES.has(match[2])) {
        parts.push({
          entityType: match[2],
          id,
          label: unescapeLinkLabel(match[1] ?? ""),
        });
      } else {
        parts.push({ text: match[0] });
      }
    } else if (match[4] !== undefined) {
      const reference = entityReferenceFromInlineCode(match[4], extraTypes);
      if (reference) {
        parts.push({
          entityType: reference.entityType,
          id: reference.id,
          label: match[4].trim(),
          // Original inline-code span for the rejected note-path fallback.
          ...(reference.entityType === "note" && isNotePathCandidate(reference.id) ? { text: match[0] } : {}),
        });
      } else {
        parts.push({ text: match[0] });
      }
    }
    cursor = index + match[0].length;
  }
  if (cursor < value.length) pushText(value.slice(cursor));
  return parts;
}
