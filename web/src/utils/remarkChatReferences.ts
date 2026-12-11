// Remark plugin: mark chat-id references for the shared Markdown leaf
// (todo 4730). Recognition rules live in `chatLinks.ts`; this file only walks
// the mdast tree.
//
// - Inline code gets `data-chat-id`, which react-markdown forwards to the
//   `code` renderer as a `data-chat-id` prop; the leaf reads it and validates
//   the id before rendering a link.
// - Prose becomes a `chat://<id>` link; `MarkdownPathAnchor` owns that branch.
// - Fenced code (`code`), link text (`link` / `linkReference`) and raw html are
//   never scanned, so `` `f74409` `` without context and `chat f74409` inside a
//   block or a link stay plain text.
import { endsWithChatKeyword, isChatId, parseChatCodeReference, splitChatReferences } from "./chatLinks";

interface MdastNode {
  type: string;
  value?: string;
  url?: string;
  children?: MdastNode[];
  data?: { hProperties?: Record<string, unknown>; [key: string]: unknown };
}

/** Subtrees that are never scanned: fenced blocks, link text, images, html and
 * inline code (inline code is matched itself, not recursed into). */
const NEVER_SCAN = new Set(["code", "link", "linkReference", "image", "imageReference", "html", "inlineCode"]);

/** Visible prose of a phrasing node. Used only for the "preceding text names a
 * chat" rule, so an unreadable node simply contributes nothing. */
function visibleText(node: MdastNode): string {
  if (typeof node.value === "string") {
    return NEVER_SCAN.has(node.type) && node.type !== "inlineCode" ? "" : node.value;
  }
  if (!node.children) return "";
  return node.children.map(visibleText).join("");
}

function inlineCodeChatId(node: MdastNode, precedingProse: string): string | null {
  if (typeof node.value !== "string") return null;
  const prefixed = parseChatCodeReference(node.value);
  if (prefixed) return prefixed;
  const trimmed = node.value.trim();
  return isChatId(trimmed) && endsWithChatKeyword(precedingProse) ? trimmed : null;
}

function chatLinkNode(id: string): MdastNode {
  return { type: "link", url: `chat://${id}`, children: [{ type: "text", value: id }] };
}

function walk(parent: MdastNode): void {
  if (!parent.children || NEVER_SCAN.has(parent.type)) return;
  const output: MdastNode[] = [];
  let proseTail = "";
  const remember = (text: string) => {
    proseTail = (proseTail + text).slice(-160);
  };
  for (const child of parent.children) {
    if (child.type === "inlineCode") {
      const id = inlineCodeChatId(child, proseTail);
      if (id) {
        child.data = { ...(child.data ?? {}), hProperties: { ...(child.data?.hProperties ?? {}), "data-chat-id": id } };
      }
      output.push(child);
      remember(visibleText(child));
      continue;
    }
    if (child.type === "text" && typeof child.value === "string") {
      for (const part of splitChatReferences(child.value)) {
        output.push(part.id ? chatLinkNode(part.id) : { type: "text", value: part.text });
      }
      remember(child.value);
      continue;
    }
    walk(child);
    output.push(child);
    remember(visibleText(child));
  }
  parent.children = output;
}

export default function remarkChatReferences() {
  return (tree: MdastNode) => {
    walk(tree);
  };
}
