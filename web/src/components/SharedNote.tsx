import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeSlug from "rehype-slug";
import remarkStripComments from "../utils/remarkStripComments";
import { API } from "../api";
import DocsToc, { type TocItem } from "./DocsToc";
import MobileToc from "./MobileToc";
import { LazyHtmlPreview as HtmlPreview } from "./lazyHeavy";
import { extractHtmlTitle } from "../utils/previewHtml";

interface NoteShareResponse {
  note_id: string;
  content_key: string;
  front_matter?: { title?: string; tags?: string[]; [key: string]: unknown };
  content: string;
  created_at?: string;
  updated_at?: string;
}

function stripFrontMatter(content: string): string {
  if (!content.startsWith("---\n")) return content;
  const end = content.indexOf("\n---\n", 4);
  return end >= 0 ? content.slice(end + 5).replace(/^\n/, "") : content;
}

function titleFromContent(content: string): string | null {
  const body = stripFrontMatter(content);
  const heading = body.split("\n").find((line) => /^#\s+/.test(line));
  return heading ? heading.replace(/^#\s+/, "").trim() : null;
}

/** `.html`/`.htm`, case-insensitive, matching File's HTML extension set.
 * Extension-only: never sniff Markdown content as HTML. */
function isHtmlContentKey(contentKey: string): boolean {
  return /\.html?$/i.test(contentKey);
}

interface SharedNoteProps {
  /** Note share id (the `/n/<shareId>` segment). */
  shareId: string;
  /** When provided, renders a "← Back to chat" button and is called on click. */
  onBack?: () => void;
}

/**
 * Reusable shared-note body: fetch + password + loading/error + tags + markdown
 * article + TOC. Owns no outer sizing (no min-h-screen): the parent provides a
 * full-height scroll container (standalone wrapper or in-trace overlay), so the
 * sticky header works under either scroll context.
 */
export default function SharedNote({ shareId, onBack }: SharedNoteProps) {
  const [searchParams] = useSearchParams();
  const [data, setData] = useState<NoteShareResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [needsPassword, setNeedsPassword] = useState(false);
  const [passwordInput, setPasswordInput] = useState("");
  const [shareLabel, setShareLabel] = useState("share");
  const [tocItems, setTocItems] = useState<TocItem[]>([]);

  const articleRef = useRef<HTMLElement | null>(null);
  // Monotonic request counter (todo 3406 review): guards against an older
  // in-flight fetch applying its response after a newer one has already
  // started, e.g. a fast shareId/password transition racing the network.
  const requestIdRef = useRef(0);

  // fetchShare owns every outcome (success, expected HTTP failure, and a
  // rejected fetch/json promise) behind one requestId guard (todo 3406 review
  // round 2): a thrown/rejected promise used to skip the guard entirely and
  // let a stale request's error land on whatever share is now current, so
  // reporting is done here instead of via a caller-side .catch/try-catch.
  const fetchShare = useCallback(async (password?: string) => {
    if (!shareId) return;
    const requestId = ++requestIdRef.current;
    const isCurrent = () => requestIdRef.current === requestId;
    setLoading(true);
    setError(null);
    try {
      const url = `${API}/api/note/share?share_id=${encodeURIComponent(shareId)}${password ? `&password=${encodeURIComponent(password)}` : ""}`;
      const res = await fetch(url);
      if (!isCurrent()) return; // superseded by a newer request
      if (res.status === 401) {
        setData(null);
        setNeedsPassword(true);
        setLoading(false);
        return;
      }
      if (res.status === 403) {
        setData(null);
        setNeedsPassword(true);
        setLoading(false);
        setError("Invalid password");
        return;
      }
      if (res.status === 429) {
        setLoading(false);
        setError("Too many attempts. Try again later.");
        return;
      }
      if (!res.ok) {
        setData(null);
        setLoading(false);
        setError("Shared note not found");
        return;
      }
      const body: NoteShareResponse = await res.json();
      if (!isCurrent()) return; // superseded by a newer request
      setData(body);
      setNeedsPassword(false);
      setLoading(false);
    } catch (err) {
      if (!isCurrent()) return; // a superseded request's own rejection (e.g. network failure)
      setLoading(false);
      setError(err instanceof Error ? err.message : "Failed to load shared note");
    }
  }, [shareId]);

  // A shareId/password-query transition invalidates whatever the previous
  // share displayed (todo 3406 review): clear it up front instead of leaving
  // the prior share's content/title/OG metadata visible until (or if) the
  // new fetch ever succeeds.
  useEffect(() => {
    setData(null);
    setNeedsPassword(false);
    setError(null);
    const urlPassword = searchParams.get("p") || undefined;
    fetchShare(urlPassword);
  }, [fetchShare, searchParams]);

  const isHtml = useMemo(() => (data ? isHtmlContentKey(data.content_key) : false), [data]);

  const title = useMemo(() => {
    if (!data) return "Shared Note";
    if (isHtml) return extractHtmlTitle(data.content) || data.front_matter?.title || data.content_key;
    return data.front_matter?.title || titleFromContent(data.content) || data.content_key;
  }, [data, isHtml]);

  useEffect(() => {
    if (!data || isHtml) {
      setTocItems([]);
      return;
    }
    const article = articleRef.current;
    if (!article) return;
    const id = window.requestAnimationFrame(() => {
      const headings = Array.from(
        article.querySelectorAll<HTMLElement>("h2[id], h3[id]"),
      );
      setTocItems(
        headings.map((heading) => ({
          id: heading.id,
          text: heading.textContent || "",
          level: heading.tagName === "H2" ? 2 : 3,
        })),
      );
    });
    return () => window.cancelAnimationFrame(id);
  }, [data, isHtml]);

  // Client-side title/OG metadata (todo 3406, binding decision 6: HTML only):
  // only after a successful HTML share fetch (`data` is only set on the
  // success path), and restored/removed on cleanup so a share transition or
  // unmount never leaks stale metadata. Markdown title selection/display is
  // unaffected.
  useEffect(() => {
    if (!data || !isHtml) return;
    const previousTitle = document.title;
    document.title = title;

    let meta = document.querySelector('meta[property="og:title"]');
    const created = !meta;
    if (!meta) {
      meta = document.createElement("meta");
      meta.setAttribute("property", "og:title");
      document.head.appendChild(meta);
    }
    const previousContent = meta.getAttribute("content");
    meta.setAttribute("content", title);

    return () => {
      document.title = previousTitle;
      if (created) {
        meta?.remove();
      } else if (previousContent !== null) {
        meta?.setAttribute("content", previousContent);
      } else {
        meta?.removeAttribute("content");
      }
    };
  }, [data, isHtml, title]);

  const submitPassword = (event: React.FormEvent) => {
    event.preventDefault();
    // fetchShare reports every outcome (including a rejection) itself, under
    // its own requestId guard; no caller-side try/catch is needed or safe.
    fetchShare(passwordInput);
  };

  const copyLink = () => {
    navigator.clipboard.writeText(`${window.location.origin}/n/${shareId}`);
    setShareLabel("copied!");
    setTimeout(() => setShareLabel("share"), 1500);
  };

  if (loading) {
    return <div className="flex-1 flex items-center justify-center text-sm text-sol-base1">Loading shared note...</div>;
  }

  if (needsPassword && !data) {
    return (
      <div className="flex-1 flex items-center justify-center p-4">
        <form onSubmit={submitPassword} className="w-full max-w-sm border border-sol-base02 rounded p-4 bg-sol-base03">
          <h1 className="text-lg font-semibold mb-2">Password required</h1>
          {error && <div className="text-sol-red text-sm mb-2">{error}</div>}
          <input
            type="password"
            value={passwordInput}
            onChange={(event) => setPasswordInput(event.target.value)}
            placeholder="Password"
            className="w-full px-3 py-2 bg-sol-base02 text-sol-base1 rounded outline-none mb-3"
            autoFocus
          />
          <button type="submit" className="w-full px-3 py-2 bg-sol-blue text-sol-base03 rounded font-semibold cursor-pointer">
            Open note
          </button>
        </form>
      </div>
    );
  }

  if (error || !data) {
    return <div className="flex-1 flex items-center justify-center text-sm text-sol-red">{error || "Shared note not found"}</div>;
  }

  return (
    <>
      <header className="sticky top-0 z-10 bg-sol-base03/95 border-b border-sol-base02 px-4 py-3">
        <div className="max-w-4xl mx-auto flex items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            {onBack && (
              <button
                onClick={onBack}
                className="shrink-0 font-mono cursor-pointer px-2 py-1 rounded text-xs font-semibold bg-sol-base02 text-sol-base01 hover:text-sol-base0"
              >
                ← Back to chat
              </button>
            )}
            <div className="min-w-0">
              <div className="text-xs text-sol-base01 font-mono truncate">{data.content_key}</div>
              <h1 className="text-lg font-semibold truncate">{title}</h1>
            </div>
          </div>
          <button
            onClick={copyLink}
            className="shrink-0 font-mono cursor-pointer px-2 py-1 rounded text-xs font-semibold bg-sol-base02 text-sol-base01 hover:text-sol-base0"
          >
            {shareLabel}
          </button>
        </div>
      </header>
      {isHtml ? (
        <>
          {data.front_matter?.tags && data.front_matter.tags.length > 0 && (
            <div className="max-w-6xl mx-auto px-4 pt-4 flex flex-wrap gap-1">
              {data.front_matter.tags.map((tag) => (
                <span key={tag} className="text-[0.65rem] bg-sol-base02 text-sol-base0 px-1.5 py-0.5 rounded">{tag}</span>
              ))}
            </div>
          )}
          <HtmlPreview
            source={data.content}
            title={title}
            className="html-preview-viewport block w-full border-0 bg-white"
          />
        </>
      ) : (
        <>
          <MobileToc items={tocItems} />
          <main className="max-w-6xl mx-auto px-4 py-6 overflow-x-clip lg:flex lg:gap-8">
            <div className="min-w-0 max-w-4xl mx-auto lg:flex-1">
              {data.front_matter?.tags && data.front_matter.tags.length > 0 && (
                <div className="flex flex-wrap gap-1 mb-4">
                  {data.front_matter.tags.map((tag) => (
                    <span key={tag} className="text-[0.65rem] bg-sol-base02 text-sol-base0 px-1.5 py-0.5 rounded">{tag}</span>
                  ))}
                </div>
              )}
              <article ref={articleRef} className="prose prose-invert max-w-none break-words prose-pre:bg-sol-base02 prose-code:text-sol-cyan">
                <ReactMarkdown remarkPlugins={[remarkGfm, remarkStripComments]} rehypePlugins={[rehypeSlug]}>{stripFrontMatter(data.content)}</ReactMarkdown>
              </article>
            </div>

            <aside className="hidden lg:block w-56 shrink-0 sticky top-20 self-start max-h-[calc(100vh-6rem)] overflow-auto">
              <DocsToc items={tocItems} />
            </aside>
          </main>
        </>
      )}
    </>
  );
}
