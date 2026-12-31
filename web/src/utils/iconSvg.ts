function scaleStrokeWidth(value: string, factor: number): string | null {
  const trimmed = value.trim();
  if (!/^(?:\d+(?:\.\d+)?|\.\d+)$/.test(trimmed)) return null;
  return String(Math.round(Number(trimmed) * factor * 100) / 100);
}

/**
 * Keep an inline module SVG's rendered stroke weight equal to its 18px
 * activity-bar rendering when displayed at another size (e.g. 14px).
 * The sanitized markup is plain SVG text with no DOM dependency.
 */
export function scaleInlineSvgStroke(svg: string, size: number): string {
  if (!svg || size === 18) return svg;
  const factor = 18 / size;
  const rootStrokeWidth = String(Math.round(factor * 100) / 100);
  let isRoot = true;

  return svg.replace(/<[a-zA-Z][^>]*>/g, (tag) => {
    const isRootTag = isRoot && /^<svg(?:\s|>)/i.test(tag);
    if (isRootTag) isRoot = false;

    let hasStrokeWidth = false;
    let next = tag.replace(
      /(\s)stroke-width\s*=\s*(?:"([^"]*)"|'([^']*)')/g,
      (match, space: string, doubleValue?: string, singleValue?: string) => {
        hasStrokeWidth = true;
        const raw = doubleValue ?? singleValue ?? "";
        const scaled = scaleStrokeWidth(raw, factor);
        if (scaled === null) return match;
        const quote = doubleValue !== undefined ? '"' : "'";
        return `${space}stroke-width=${quote}${scaled}${quote}`;
      },
    );

    if (isRootTag && !hasStrokeWidth) {
      const stroke = next.match(/\sstroke\s*=\s*(?:"([^"]*)"|'([^']*)')/);
      const strokeValue = (stroke?.[1] ?? stroke?.[2] ?? "").trim();
      if (stroke && strokeValue && strokeValue.toLowerCase() !== "none") {
        next = next.replace(/^<svg/i, `<svg stroke-width="${rootStrokeWidth}"`);
      }
    }
    return next;
  });
}
