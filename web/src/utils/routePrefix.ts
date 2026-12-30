// Parsing for the canonical outbound route prefix line the gateway puts at the
// start of a user-visible message (`storage.service.reply_route.format_outbound_route`):
// `/<tag> /<todo_id> /<chat_id>`, fixed order, missing tokens omitted.
//
// Assistant messages keep the strict leading-line rule: only a complete first
// line of tokens counts, so slash text in Markdown prose stays untouched. User
// messages may instead start with the inbound route form, where the token run
// is followed by body text on the same line (`/5202 fix this`, `/dev hi`); those
// callers opt in with `allowInline` and keep the same token grammar as
// `storage.service.reply_route.split_inbound_route` (token must end at
// whitespace or end of text, so `/Users/...` and `/api/...` stay body text).

export interface RoutePrefixInfo {
  tokens: string[];
  title?: string;
  cleanContent: string;
}

const TODO_TOKEN_RE = /^\/\d+$/;
const CHAT_TOKEN_RE = /^\/[0-9a-f]{6}$/;
const TAG_TOKEN_RE = /^\/[a-z0-9][a-z0-9-]*$/;

export interface RouteTokenTarget {
  kind: "chat" | "todo" | "tag";
  id: string;
}

/** Classify one parsed route token for click navigation. Mirrors the backend
 * inbound priority `/<chat_id>` > `/<todo_id>` > `/<tag>`; returns null for
 * anything the route prefix parser would not emit. */
export function routeTokenTarget(token: string): RouteTokenTarget | null {
  if (!token.startsWith("/")) return null;
  const id = token.slice(1);
  if (!id) return null;
  if (CHAT_TOKEN_RE.test(token)) return { kind: "chat", id };
  if (TODO_TOKEN_RE.test(token)) return { kind: "todo", id };
  if (isTagToken(token)) return { kind: "tag", id };
  return null;
}

export interface RouteTokenOpenHandlers {
  openChat: (chatId: string) => void;
  openTodoChat: (todoId: string) => void;
  openTagChat: (tag: string) => void;
}

/** Dispatch one parsed route token to its matching chat opener. */
export function openRouteToken(token: string, handlers: RouteTokenOpenHandlers): void {
  const target = routeTokenTarget(token);
  if (!target) return;
  if (target.kind === "chat") handlers.openChat(target.id);
  else if (target.kind === "todo") handlers.openTodoChat(target.id);
  else handlers.openTagChat(target.id);
}

const INLINE_SLASH_TOKEN_RE = /\/([^\s/]+)(?=\s|$)/y;
const INLINE_TODO_TOKEN_RE = /\/\d+(?=\s|$)/y;
const INLINE_CHAT_TOKEN_RE = /\/[0-9a-f]{6}(?=\s|$)/y;
const INLINE_SEPARATOR_RE = /(?:[ \t]*\r?\n)+|[ \t]+/y;

function isTagToken(token: string): boolean {
  if (!TAG_TOKEN_RE.test(token)) return false;
  return !TODO_TOKEN_RE.test(token) && !CHAT_TOKEN_RE.test(token);
}

function matchSticky(re: RegExp, content: string, pos: number): RegExpExecArray | null {
  re.lastIndex = pos;
  return re.exec(content);
}

function matchEnd(match: RegExpExecArray): number {
  return match.index + match[0].length;
}

function consumeInlineSeparator(content: string, pos: number): number {
  const match = matchSticky(INLINE_SEPARATOR_RE, content, pos);
  return match ? matchEnd(match) : pos;
}

function parseInlineRoutePrefix(content: string): RoutePrefixInfo | null {
  const tokens: string[] = [];
  let pos = 0;
  // Fixed order `/<tag> /<todo_id> /<chat_id>`; stage gates which token kinds
  // may still appear (0 tag/todo/chat, 1 todo/chat, 2 chat, 3 done).
  let stage = 0;
  while (pos < content.length && tokens.length < 3) {
    let token: string | null = null;
    if (stage === 0) {
      const match = matchSticky(INLINE_SLASH_TOKEN_RE, content, pos);
      if (match) {
        const candidate = `/${match[1]}`;
        if (isTagToken(candidate)) {
          token = candidate;
          stage = 1;
          pos = matchEnd(match);
        }
      }
    }
    if (token === null && stage <= 1) {
      const match = matchSticky(INLINE_TODO_TOKEN_RE, content, pos);
      if (match) {
        token = match[0];
        stage = 2;
        pos = matchEnd(match);
      }
    }
    if (token === null && stage <= 2) {
      const match = matchSticky(INLINE_CHAT_TOKEN_RE, content, pos);
      if (match) {
        token = match[0];
        stage = 3;
        pos = matchEnd(match);
      }
    }
    if (token === null) break;
    tokens.push(token);
    pos = consumeInlineSeparator(content, pos);
  }
  if (tokens.length === 0) return null;
  return { tokens, cleanContent: content.slice(pos) };
}

export function parseRoutePrefix(
  content: string,
  options?: { allowInline?: boolean },
): RoutePrefixInfo | null {
  if (options?.allowInline) return parseInlineRoutePrefix(content);
  const lineMatch = content.match(/^([^\r\n]*)(?:\r?\n|$)/);
  if (!lineMatch) return null;
  const line = lineMatch[1];
  const parts = line.split(" ");
  if (parts.length === 0 || parts.length > 3 || parts.some((part) => !part)) return null;
  let index = 0;
  if (isTagToken(parts[index] ?? "")) index += 1;
  if (index < parts.length && TODO_TOKEN_RE.test(parts[index])) index += 1;
  if (index < parts.length && CHAT_TOKEN_RE.test(parts[index])) index += 1;
  if (index === 0 || index !== parts.length) return null;
  const hasTodo = parts.some((part) => TODO_TOKEN_RE.test(part));
  let rest = content.slice(lineMatch[0].length);
  let title: string | undefined;
  if (hasTodo && rest && !/^[\r\n]/.test(rest)) {
    const titleMatch = rest.match(/^([^\r\n]*)(?:\r?\n|$)/);
    if (titleMatch && titleMatch[1].trim() !== "") {
      title = titleMatch[1].trim();
      rest = rest.slice(titleMatch[0].length);
    }
  }
  return { tokens: parts, title, cleanContent: rest.replace(/^(?:\r?\n)+/, "") };
}
