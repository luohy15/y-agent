// Recognition rules for chat-id references in assistant Markdown (todo 4730).
//
// A chat id is a six-character lowercase hex string (chat ids such as
// `f74409`). The reference must be either
//
// - an inline-code span whose whole text is exactly such an id
//   (`` `f74409` ``) or carries a `chat:` / `chat id:` / `chat_id:` / `#`
//   prefix, with or without the colon (`` `chat:f74409` ``, `` `chat f74409` ``),
//   or
// - prose of the form `chat f74409` / `chat_id: f74409` / `会话 f74409`.
//
// Wrapping the id in inline code is the author's explicit reference marker, so
// the span itself needs no adjacent keyword (todo 4730 round 3: a real message
// wrote "plan child (`5eccb6`)" and never linked). Prose still needs the
// keyword, because a bare hex token there is indistinguishable from any other
// hex string.
//
// This module is pure string logic: the remark plugin (`remarkChatReferences`)
// turns a recognised reference into a `chat://<id>` link or a `data-chat-id`
// marker, and the shared Markdown leaf validates the id against the chat
// module before it becomes clickable. Fenced blocks and link text are never
// scanned, and the leaf's existence check decides link versus plain text.

const CHAT_ID_RE = /^[0-9a-f]{6}$/;

/** Six lowercase hex characters, exactly. */
export function isChatId(value: string): boolean {
  return CHAT_ID_RE.test(value);
}

/** The one internal URL shape a prose chat reference becomes. */
export function chatHref(id: string): string {
  return `chat://${id}`;
}

/** `chat://f74409` → `f74409`; anything else (uppercase, wrong length, another
 * scheme) is not a chat reference. */
export function parseChatHref(href?: string | null): string | null {
  if (!href || !href.startsWith("chat://")) return null;
  const id = href.slice("chat://".length);
  return isChatId(id) ? id : null;
}

/** Zero-width padding a copied id can carry (space, ZWNJ, ZWJ, BOM). Stripped
 * before matching so a span that picked one up still resolves (todo 4730). */
const ZERO_WIDTH_RE = /[\u200b-\u200d\ufeff]/g;

/** Prefix carried by the inline-code span itself. Uppercase hex is rejected by
 * `isChatId`, so `chat:F74409` stays plain text; the separator is optional so
 * the span keeps the same keyword forms as prose (`chat f74409`). */
const CHAT_CODE_PREFIX_RE = /^(?:chat(?:\s+id)?|chat_id|会话)\s*[:：]?\s*([0-9a-f]{6})$|^#([0-9a-f]{6})$/i;

/** `chat:f74409` / `chat id: f74409` / `#f74409` → `f74409`. A bare id is not
 * this form; the caller accepts it directly as an exact inline-code id. */
export function parseChatCodeReference(raw: string): string | null {
  const text = raw.trim();
  if (!text) return null;
  const match = CHAT_CODE_PREFIX_RE.exec(text);
  if (!match) return null;
  const id = match[1] ?? match[2] ?? "";
  return isChatId(id) ? id : null;
}

/** The one inline-code rule (todo 4730): the whole span is a chat id, either
 * bare (`` `f74409` ``) or with the same keyword prefix prose accepts
 * (`` `chat f74409` ``). Zero-width padding is removed first. The remark plugin
 * and the shared leaf both call this, so the rule exists once: the plugin marks
 * a span, and a leaf whose marker went missing re-derives the same answer from
 * the raw text. Fenced blocks and link text are the caller's gate, not this
 * function's. */
export function chatIdFromInlineCode(raw: string | null | undefined): string | null {
  if (typeof raw !== "string") return null;
  const text = raw.replace(ZERO_WIDTH_RE, "").trim();
  if (!text) return null;
  return parseChatCodeReference(text) ?? (isChatId(text) ? text : null);
}

/** Prose form. The leading `(^|[^A-Za-z0-9_])` guard and the trailing
 * `(?![0-9A-Za-z_])` guard keep `chatty f74409` and a seven-character hex run
 * from matching; the case-insensitive keyword still rejects uppercase ids. */
const CHAT_TEXT_RE = /(^|[^A-Za-z0-9_])(chat(?:\s+id)?|chat_id|会话)(\s*[:：]?\s*)([0-9a-f]{6})(?![0-9A-Za-z_])/gi;

export interface ChatTextPart {
  /** Plain text, or the id of a recognised chat reference. */
  text: string;
  id?: string;
}

/** Split one text node into plain text and chat references. The keyword and
 * separator stay plain text; only the id becomes the reference, so the visible
 * prose is unchanged. */
export function splitChatReferences(value: string): ChatTextPart[] {
  const parts: ChatTextPart[] = [];
  let cursor = 0;
  CHAT_TEXT_RE.lastIndex = 0;
  for (let match = CHAT_TEXT_RE.exec(value); match; match = CHAT_TEXT_RE.exec(value)) {
    const [full, lead, keyword, separator, id] = match;
    if (id !== id.toLowerCase()) continue;
    const referenceStart = match.index + lead.length + keyword.length + separator.length;
    if (referenceStart > cursor) parts.push({ text: value.slice(cursor, referenceStart) });
    parts.push({ text: id, id });
    cursor = match.index + full.length;
  }
  if (cursor < value.length) parts.push({ text: value.slice(cursor) });
  return parts;
}
