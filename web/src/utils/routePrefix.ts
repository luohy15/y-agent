// Parsing for the canonical outbound route prefix line the gateway puts at the
// start of a user-visible message (`storage.service.reply_route.format_outbound_route`):
// `/<tag> /<todo_id> /<chat_id>`, fixed order, missing tokens omitted. Only a
// complete leading line counts; slash text in the body stays untouched.

export interface RoutePrefixInfo {
  tokens: string[];
  title?: string;
  cleanContent: string;
}

const TODO_TOKEN_RE = /^\/\d+$/;
const CHAT_TOKEN_RE = /^\/[0-9a-f]{6}$/;
const TAG_TOKEN_RE = /^\/[a-z0-9][a-z0-9-]*$/;
const RESERVED_TAGS = new Set(["chat", "todo"]);

function isTagToken(token: string): boolean {
  if (!TAG_TOKEN_RE.test(token)) return false;
  if (TODO_TOKEN_RE.test(token) || CHAT_TOKEN_RE.test(token)) return false;
  return !RESERVED_TAGS.has(token.slice(1));
}

export function parseRoutePrefix(content: string): RoutePrefixInfo | null {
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
