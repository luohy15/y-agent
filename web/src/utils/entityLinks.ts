// Entity reference rules for the shared Markdown leaf and the chat bubble
// (todo 5011). Generalizes the chat-id reference rules (todo 4730) to every
// taggable entity type:
//
// - A Markdown link `[label](<entity_type>://<id>)` is the canonical wire form
//   the composer appends on send. The id is percent-encoded so any id
//   character survives the URI. `parseEntityHref` decodes it.
// - Inline code keeps the existing bare 6-hex chat id plus typed forms for all
//   entity types (`` `chat:b548cc` ``, `` `todo:5011` ``).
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
const TYPE_KEYWORDS: Record<string, readonly string[]> = {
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
  const { pattern, types } = keywordTable(extraTypes);
  if (!pattern) return null;
  const typed = new RegExp(`^(${pattern})\\s*(?::\\/\\/|[:：#])\\s*([A-Za-z0-9][A-Za-z0-9._~%/-]*)$`, "i").exec(text);
  if (typed) {
    const entityType = types.get(typed[1].toLowerCase());
    if (!entityType) return null;
    return usableReference(entityType, typed[2], true);
  }
  const spaced = new RegExp(`^(${pattern})\\s+([A-Za-z0-9][A-Za-z0-9._~%/-]*)$`, "i").exec(text);
  if (spaced) {
    const entityType = types.get(spaced[1].toLowerCase());
    if (!entityType) return null;
    return usableReference(entityType, spaced[2], false);
  }
  return null;
}

/** Prose reference splitter. Recognized references keep their complete source
 * text as `text` so the visible prose never changes; only the renderer changes
 * (chip instead of plain text). */
export function splitEntityReferences(
  value: string,
  extraTypes?: readonly string[],
): EntityReferencePart[] {
  const parts: EntityReferencePart[] = [];
  if (!value) return parts;
  const { pattern, types } = keywordTable(extraTypes);
  if (!pattern) return [{ text: value }];
  const re = new RegExp(
    `(^|[^A-Za-z0-9_])(${pattern})(\\s*#\\s*|\\s*[:：]\\s*|\\s+)([A-Za-z0-9][A-Za-z0-9._~%/-]*)`,
    "gi",
  );
  let cursor = 0;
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
    if (start > cursor) parts.push({ text: value.slice(cursor, start) });
    const end = index + lead.length + keyword.length + separator.length + rawId.length;
    parts.push({
      text: value.slice(start, end),
      entityType: reference.entityType,
      id: reference.id,
    });
    cursor = end;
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
