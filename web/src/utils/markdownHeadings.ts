export interface MarkdownHeading {
  id: string;
  text: string;
  level: 1 | 2 | 3;
}

/**
 * Table-of-contents headings for a rendered markdown root (todo 5106).
 *
 * h2/h3 stay the normal TOC when the document has any; a document with no
 * h2/h3 at all (for example all-H1 plans) falls back to listing every h1.
 * h4-h6 are never listed. Each entry keeps its original heading level.
 */
export function extractMarkdownHeadings(root: ParentNode): MarkdownHeading[] {
  const h2h3 = Array.from(root.querySelectorAll<HTMLElement>("h2[id], h3[id]"));
  const elements = h2h3.length > 0 ? h2h3 : Array.from(root.querySelectorAll<HTMLElement>("h1[id]"));
  return elements.map((element) => ({
    id: element.id,
    text: element.textContent || "",
    level: element.tagName === "H1" ? 1 : element.tagName === "H3" ? 3 : 2,
  }));
}
