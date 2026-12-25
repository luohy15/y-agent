import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeSlug from "rehype-slug";
import {
  isAbsoluteHttpHref,
  isFileLikePath,
  isRelativeLocalHref,
  parseLocalFileReference,
  resolveRelativeFilePath,
} from "../../utils/localFileLinks";
import { parseFrontMatter } from "../../utils/markdown";
import { extractMarkdownHeadings } from "../../utils/markdownExport";
import { FrontMatterCard, MARKDOWN_ARTICLE_TABLE_CLASSES } from "./FrontMatterCard";
import MarkdownBodyPreview from "./MarkdownBodyPreview";
import MarkdownMermaidBlock from "./MarkdownMermaidBlock";
import { MarkdownFencedBlock, MarkdownPathAnchor, MarkdownPathCode } from "./MarkdownPathLink";

export interface MarkdownPreviewProps {
  content: string;
  currentFilePath?: string;
  onOpenFile?: (path: string, line?: number) => void;
  onExternalLinkClick?: (url: string) => void;
}

/**
 * Shared markdown renderer used by FileViewer (auth + public).
 *
 * Local paths use the same shared leaf as the chat bubble (todo 4719): inline
 * code and Markdown links resolve through one parser, and the caller's cost of
 * opening is the only difference. Code blocks (`className` present) are never
 * scanned. A relative href resolves against `currentFilePath`; the href is
 * percent-decoded first and a `..` that would climb above the base's root is
 * rejected instead of normalized. An absolute `currentFilePath` anchors at the
 * filesystem root, so workspace containment remains the verifier's job (todo
 * 4719).
 */
export default function MarkdownPreview({ content, currentFilePath, onOpenFile, onExternalLinkClick }: MarkdownPreviewProps) {
  const { data: frontMatter, body } = useMemo(() => parseFrontMatter(content ?? ""), [content]);
  const articleRef = useRef<HTMLDivElement | null>(null);
  const [headings, setHeadings] = useState<{ text: string; id: string; level: number }[]>([]);

  useEffect(() => {
    const article = articleRef.current;
    if (!article) {
      setHeadings([]);
      return;
    }
    const raf = window.requestAnimationFrame(() => {
      setHeadings(extractMarkdownHeadings(article));
    });
    return () => window.cancelAnimationFrame(raf);
  }, [body]);

  const resolveLocalReference = useCallback((raw?: string | null) => {
    const fileRef = parseLocalFileReference(raw, { allowRelative: false });
    if (fileRef) return fileRef;
    if (!raw || !currentFilePath || !isRelativeLocalHref(raw)) return null;
    if (!isFileLikePath(raw.split("#", 1)[0])) return null;
    const resolved = resolveRelativeFilePath(currentFilePath, raw.split("#", 1)[0]);
    return resolved ? { path: resolved } : null;
  }, [currentFilePath]);

  const openReference = useCallback((target: { path: string; line?: number }) => {
    onOpenFile?.(target.path, target.line);
  }, [onOpenFile]);

  return (
    <MarkdownBodyPreview
      headings={headings}
      articleRef={articleRef}
      articleClassName={`flex-1 min-w-0 overflow-auto p-4 prose prose-invert prose-sm max-w-none text-sol-base0 break-words [&_pre]:overflow-x-auto ${MARKDOWN_ARTICLE_TABLE_CLASSES} [&_img]:max-w-full relative y-markdown-inline-code`}
      metadata={<FrontMatterCard data={frontMatter} />}
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[rehypeSlug]}
        components={{
          a: ({ href, children, ...props }) => {
            if (href && onOpenFile && resolveLocalReference(href)) {
              return (
                <MarkdownPathAnchor href={href} resolver={resolveLocalReference} open={openReference} {...props}>
                  {children}
                </MarkdownPathAnchor>
              );
            }
            if (href && onExternalLinkClick && isAbsoluteHttpHref(href)) {
              return (
                <a href={href} onClick={(e) => { e.preventDefault(); onExternalLinkClick(href); }} {...props}>{children}</a>
              );
            }
            return <a href={href} {...props}>{children}</a>;
          },
          pre: ({ children }) => (
            <MarkdownMermaidBlock
              fallback={<pre><MarkdownFencedBlock>{children}</MarkdownFencedBlock></pre>}
            >
              {children}
            </MarkdownMermaidBlock>
          ),
          code: ({ children, className, ...codeProps }) => (
            <MarkdownPathCode
              raw={String(children).replace(/\n$/, "")}
              className={className}
              resolver={resolveLocalReference}
              open={onOpenFile ? openReference : undefined}
              copyable
              rest={codeProps}
            >
              {children}
            </MarkdownPathCode>
          ),
        }}
      >
        {body}
      </ReactMarkdown>
    </MarkdownBodyPreview>
  );
}
