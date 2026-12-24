// Remark plugin: mark entity references for the shared Markdown leaf (todo
// 5011). Recognition rules live in `entityLinks.ts`; this file only walks the
// mdast tree.
//
// - Inline code gets `data-entity-type` / `data-entity-id`, which
//   react-markdown forwards to the `code` renderer as props; the leaf reads
//   them and validates the target before rendering a link.
// - Prose becomes an `<entity_type>://<id>` link whose label is the complete
//   matched phrase, so the visible text stays untouched while the leaf owns
//   click/verify/inert rendering. Markdown links already written as
//   `[label](<type>://<id>)` are left to the anchor renderer.
// - Fenced code (`code`), link text (`link` / `linkReference`) and raw html are
//   never scanned, so ids inside a block or a link stay plain text.
import { entityHref, entityReferenceFromInlineCode, splitEntityReferences } from "./entityLinks";

interface MdastNode {
  type: string;
  value?: string;
  url?: string;
  children?: MdastNode[];
  data?: { hProperties?: Record<string, unknown>; [key: string]: unknown };
}

export interface RemarkEntityReferencesOptions {
  /** Additional entity types (module carriers) recognized in prose/inline code. */
  extraTypes?: readonly string[];
}

/** Subtrees that are never scanned: fenced blocks, link text, images, html and
 * inline code (inline code is matched itself, not recursed into). */
const NEVER_SCAN = new Set(["code", "link", "linkReference", "image", "imageReference", "html", "inlineCode"]);

function entityLinkNode(entityType: string, id: string, label: string): MdastNode {
  return { type: "link", url: entityHref(entityType, id), children: [{ type: "text", value: label }] };
}

function walk(parent: MdastNode, extraTypes?: readonly string[]): void {
  if (!parent.children || NEVER_SCAN.has(parent.type)) return;
  const output: MdastNode[] = [];
  for (const child of parent.children) {
    if (child.type === "inlineCode") {
      const reference = entityReferenceFromInlineCode(child.value, extraTypes);
      if (reference) {
        child.data = {
          ...(child.data ?? {}),
          hProperties: {
            ...(child.data?.hProperties ?? {}),
            "data-entity-type": reference.entityType,
            "data-entity-id": reference.id,
          },
        };
      }
      output.push(child);
      continue;
    }
    if (child.type === "text" && typeof child.value === "string") {
      for (const part of splitEntityReferences(child.value, extraTypes)) {
        if (part.entityType && part.id) {
          output.push(entityLinkNode(part.entityType, part.id, part.text));
        } else if (part.text) {
          output.push({ type: "text", value: part.text });
        }
      }
      continue;
    }
    walk(child, extraTypes);
    output.push(child);
  }
  parent.children = output;
}

export default function remarkEntityReferences(options: RemarkEntityReferencesOptions = {}) {
  const extraTypes = options.extraTypes;
  return (tree: MdastNode) => {
    walk(tree, extraTypes);
  };
}
