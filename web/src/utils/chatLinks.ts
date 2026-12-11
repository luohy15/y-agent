// Recognition rules for chat-id references in assistant Markdown (todo 4730).
//
// A chat id is a six-character lowercase hex string (chat ids such as
// `f74409`). Bare hex is never a link: the reference must be either
//
// - an inline-code span whose preceding visible prose ends with a chat keyword
//   (`design chat `f74409``), or whose own text carries a `chat:` / `chat id:` /
//   `chat_id:` / `#` prefix (`` `chat:f74409` ``), or
// - prose of the form `chat f74409` / `chat_id: f74409` / `会话 f74409`.
//
// This module is pure string logic: the remark plugin (`remarkChatReferences`)
// turns a recognised reference into a `chat://<id>` link or a `data-chat-id`
// marker, and the shared Markdown leaf validates the id against the chat
// module before it becomes clickable. Fenced blocks, link text and bare hex
// are never scanned (requirement 5 of todo 4730).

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

/** Prefix carried by the inline-code span itself. Uppercase hex is rejected by
 * `isChatId`, so `chat:F74409` stays plain text. */
const CHAT_CODE_PREFIX_RE = /^(?:chat(?:\s+id)?|chat_id|会话)\s*[:：]\s*([0-9a-f]{6})$|^#([0-9a-f]{6})$/i;

/** `chat:f74409` / `chat id: f74409` / `#f74409` → `f74409`; a bare id or an
 * unprefixed `chat f74409` is not this form (that one needs prose context). */
export function parseChatCodeReference(raw: string): string | null {
  const text = raw.trim();
  if (!text) return null;
  const match = CHAT_CODE_PREFIX_RE.exec(text);
  if (!match) return null;
  const id = match[1] ?? match[2] ?? "";
  return isChatId(id) ? id : null;
}

/** The visible prose immediately before an inline-code span ends with a chat
 * keyword, optionally followed by a colon. Word characters before `chat` are
 * rejected, so `chatty` never qualifies. */
const CHAT_KEYWORD_TAIL_RE = /(?:^|[^A-Za-z0-9_])(?:chat(?:\s+id)?|会话)[\s:：]*$/i;

export function endsWithChatKeyword(text: string): boolean {
  return CHAT_KEYWORD_TAIL_RE.test(text);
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
