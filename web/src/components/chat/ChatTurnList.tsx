import { createElement, memo, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useI18n } from "../../i18n";
import { useIsEntryChat } from "../../host/entryChat";
import { useReaderLayout } from "../../host/readerLayout";
import { ChatImageScope } from "../ChatImage";
import { isChatImagePath } from "../../utils/entityLinks";
import ChatMessagePresentation, {
  type ChatMessagePresentationProps,
  type GetPresentedContent,
  type LoadPresentedContent,
  type PresentedCitationLink,
  type PresentedVoice,
  type ResolveFileReference,
} from "./ChatMessagePresentation";
import { defaultToolIcon, expandProcess, groupTurns, toolIconMap, type GroupableMessage } from "./turnGrouping";

// Inline markdown images and inline-code image paths render as images inside
// the bubble (todo 5208 width fix), so they count as media for the width cap.
function contentHasInlineMedia(content: string | undefined): boolean {
  if (!content) return false;
  if (/!\[[^\]]*\]\([^)]+\)|<img\b/i.test(content)) return true;
  for (const match of content.matchAll(/\[[^\]]*\]\(([^)\s]+)\)|`([^`\n]+)`/g)) {
    const raw = match[1] ?? match[2] ?? "";
    if (!raw) continue;
    const entityMatch = /^([a-z][a-z0-9_]{0,31}):\/\/(.+)$/.exec(raw);
    const candidate = entityMatch ? entityMatch[2] : raw;
    let decoded = candidate;
    try {
      decoded = decodeURIComponent(candidate);
    } catch {
      decoded = candidate;
    }
    if (isChatImagePath(raw) || isChatImagePath(candidate) || isChatImagePath(decoded)) return true;
  }
  return false;
}

// Shared turn list (todo 3892 round 2): grouping, process summary row and
// expanded process are identical on share, fallback and authenticated chat.
// Pure presentation: no fetch/auth/commands; every control is a capability prop.
export interface ChatTurnMessage extends GroupableMessage {
  content: string;
  arguments?: Record<string, unknown>;
  toolCallId?: string;
  timestamp?: string;
  images?: string[];
  files?: string[];
  voice?: PresentedVoice;
  links?: PresentedCitationLink[];
  contentTruncated?: boolean;
  contentLength?: number;
}

export interface ChatTurnListProps {
  messages: ChatTurnMessage[];
  scopeId: string;
  running?: boolean;
  centered?: boolean;
  inline?: boolean;
  allowLocalAttachments?: boolean;
  showProgress?: boolean;
  scrollContainerRef?: { current: HTMLDivElement | null };
  selectMode?: boolean;
  selectedIndices?: Set<number>;
  onToggleSelect?: (index: number) => void;
  resolveFileReference?: ResolveFileReference;
  onOpenFile?: (path: string, line?: number) => void;
  onShowSources?: (links: PresentedCitationLink[], messageIndex?: number) => void;
  onSelectChat?: (chatId: string) => void;
  onSelectTrace?: (traceId: string) => void;
  /** Chat-id existence check; forwarded to every bubble (contract v41). */
  verifyChat?: ChatMessagePresentationProps["verifyChat"];
  /** Entity-reference capability (contract v47, todo 5011). */
  verifyEntity?: ChatMessagePresentationProps["verifyEntity"];
  onOpenEntity?: ChatMessagePresentationProps["onOpenEntity"];
  entityTypes?: ChatMessagePresentationProps["entityTypes"];
  onLoadFullContent?: LoadPresentedContent;
  getFullContent?: GetPresentedContent;
  /** Play-control capability for `message.voice`; absent = text only. */
  voiceControl?: (voice: PresentedVoice) => ReactNode;
}

type Capabilities = Pick<ChatTurnListProps, "resolveFileReference" | "onOpenFile" | "onSelectChat" | "onSelectTrace" | "verifyChat" | "verifyEntity" | "onOpenEntity" | "entityTypes" | "onLoadFullContent" | "getFullContent" | "voiceControl">;

const Bubble = memo(function Bubble({ message, caps, dimmed, messageIndex, onShowSources, bubble }: { message: ChatTurnMessage; caps: Capabilities; dimmed?: boolean; messageIndex?: number; onShowSources?: ChatTurnListProps["onShowSources"]; bubble?: boolean }) {
  const handleShowSources = useMemo(
    () => (onShowSources && messageIndex !== undefined ? (links: PresentedCitationLink[]) => onShowSources(links, messageIndex) : undefined),
    [onShowSources, messageIndex],
  );
  return <ChatMessagePresentation role={message.role} content={message.content} images={message.images} files={message.files} voice={message.voice} links={message.links} toolName={message.toolName} arguments={message.arguments} timestamp={message.timestamp} dimmed={dimmed} toolCallId={message.toolCallId} contentTruncated={message.contentTruncated} contentLength={message.contentLength} onShowSources={handleShowSources} bubble={bubble} {...caps} />;
});

function FileToolGroup({ kind, messages, startIndex, caps }: { kind: string; messages: ChatTurnMessage[]; startIndex: number; caps: Capabilities }) {
  const [expanded, setExpanded] = useState(false);
  const shortPath = (p: string) => { const parts = p.split("/"); return parts.length <= 2 ? p : parts.slice(-2).join("/"); };
  const paths = messages.map((m) => shortPath(String(m.arguments?.path || m.arguments?.file_path || ""))).filter(Boolean);
  const meta = toolIconMap[kind] || defaultToolIcon;

  return (
    <div>
      <div
        className="font-mono y-chat-turn-text cursor-pointer flex items-center gap-1.5 select-none"
        onClick={() => setExpanded((v) => !v)}
      >
        <span className={`inline-flex items-center justify-center w-5 h-5 rounded text-[0.65rem] font-bold shrink-0 ${meta.bg} ${meta.color}`}>
          {meta.icon}
        </span>
        <span className={`${meta.color} font-semibold shrink-0`}>{kind}</span>
        <span className="inline-flex items-center px-1.5 py-0.5 rounded text-[0.65rem] bg-sol-base02 text-sol-base0">
          {messages.length} files
        </span>
        <span className="text-sol-base01 text-[0.6rem] ml-auto">{expanded ? "▲" : "▼"}</span>
      </div>
      {!expanded && paths.length > 0 && (
        <div className="text-[0.65rem] text-sol-base01 font-mono truncate ml-6.5">{paths.join(", ")}</div>
      )}
      {expanded && (
        <div className="flex flex-col gap-1.5 mt-1 ml-6.5">
          {messages.map((m, j) => (
            <Bubble key={startIndex + j} message={{ ...m, links: undefined }} caps={caps} />
          ))}
        </div>
      )}
    </div>
  );
}

function ProcessSummary({ toolCounts, roundMessages, roundStartIndex, defaultExpanded, caps, onShowSources }: { toolCounts: Record<string, number>; roundMessages: ChatTurnMessage[]; roundStartIndex: number; defaultExpanded?: boolean; caps: Capabilities; onShowSources?: ChatTurnListProps["onShowSources"] }) {
  const { t } = useI18n();
  const [expanded, setExpanded] = useState(defaultExpanded ?? false);
  useEffect(() => { setExpanded(defaultExpanded ?? false); }, [defaultExpanded]);
  const totalTools = Object.values(toolCounts).reduce((a, b) => a + b, 0);
  const entries = Object.entries(toolCounts).sort((a, b) => b[1] - a[1]);
  const expandedItems = expanded ? expandProcess(roundMessages, roundStartIndex) : [];

  return (
    <div>
      <div
        data-testid="process-summary"
        className="flex items-center gap-2 font-mono y-chat-turn-text cursor-pointer select-none py-0.5 group"
        onClick={() => setExpanded((v) => !v)}
      >
        <span className="inline-flex items-center px-1.5 py-0.5 rounded text-[0.65rem] bg-sol-base02 text-sol-base01">
          {t(totalTools > 1 ? "chat.process.toolMany" : "chat.process.toolOne", { count: totalTools })}
        </span>
        <span className="flex items-center gap-1.5 flex-wrap">
          {entries.map(([label, count]) => {
            const meta = toolIconMap[label] || defaultToolIcon;
            return (
              <span key={label} className="inline-flex items-center gap-0.5">
                <span className={`inline-flex items-center justify-center w-4 h-4 rounded text-[0.55rem] font-bold ${meta.bg} ${meta.color}`}>
                  {meta.icon}
                </span>
                <span className="text-sol-base01 text-[0.6rem]">{count}</span>
              </span>
            );
          })}
        </span>
        <span className="text-sol-base01 text-[0.6rem] ml-auto group-hover:text-sol-base0">{expanded ? "▲" : "▼"}</span>
      </div>
      {expanded && (
        <div className="flex flex-col gap-1.5 mt-1 ml-6.5">
          {expandedItems.map((ei) => {
            if (ei.type === "file_group") {
              return <FileToolGroup key={`fg-${ei.startIdx}`} kind={ei.kind} messages={ei.messages} startIndex={ei.startIdx} caps={caps} />;
            }
            return (
              <div key={ei.idx}>
                <Bubble message={ei.message} caps={caps} dimmed={ei.dimmed} messageIndex={ei.idx} onShowSources={onShowSources} />
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function ChatTurnList({ messages, scopeId, running, centered, inline, allowLocalAttachments, showProgress, scrollContainerRef, selectMode, selectedIndices, onToggleSelect, onShowSources, resolveFileReference, onOpenFile, onSelectChat, onSelectTrace, verifyChat, verifyEntity, onOpenEntity, entityTypes, onLoadFullContent, getFullContent, voiceControl }: ChatTurnListProps) {
  const caps = useMemo<Capabilities>(() => ({
    resolveFileReference,
    onOpenFile,
    onSelectChat,
    onSelectTrace,
    verifyChat,
    verifyEntity,
    onOpenEntity,
    entityTypes,
    onLoadFullContent,
    getFullContent,
    voiceControl,
  }), [resolveFileReference, onOpenFile, onSelectChat, onSelectTrace, verifyChat, verifyEntity, onOpenEntity, entityTypes, onLoadFullContent, getFullContent, voiceControl]);
  const internalRef = useRef<HTMLDivElement | null>(null);
  const containerRef = scrollContainerRef || internalRef;
  const [rootEl, setRootEl] = useState<HTMLDivElement | null>(null);
  const setScroller = (el: HTMLDivElement | null) => {
    containerRef.current = el;
    setRootEl((prev) => (prev === el ? prev : el));
  };
  // Only auto-scroll while pinned to the bottom so a manual scroll-up is never yanked back.
  const atBottomRef = useRef(true);
  const lastTopRef = useRef(0);
  const scopeRef = useRef(scopeId);

  useLayoutEffect(() => {
    if (scopeRef.current !== scopeId) {
      scopeRef.current = scopeId;
      atBottomRef.current = true;
    }
    if (inline) return;
    const el = containerRef.current;
    if (!el) return;
    const stick = () => { if (atBottomRef.current) el.scrollTop = el.scrollHeight; };
    let raf = 0;
    const stopSettle = () => {
      if (!raf) return;
      cancelAnimationFrame(raf);
      raf = 0;
    };
    const onScroll = () => {
      const top = el.scrollTop;
      if (el.scrollHeight - top - el.clientHeight < 80) {
        atBottomRef.current = true;
      } else if (top < lastTopRef.current) {
        atBottomRef.current = false;
        stopSettle();
      }
      lastTopRef.current = top;
    };
    el.addEventListener("scroll", onScroll, { passive: true });
    // Re-stick when the scroll container or its inner content resizes: while
    // pinned, late async growth inside the list (references, fonts, reflow)
    // re-pins to the bottom; after a manual scroll-up atBottomRef is false so
    // the viewport is never pulled back. Re-observe the inner node because a
    // scope switch replaces it (todo 5214).
    const ro = typeof ResizeObserver === "function" ? new ResizeObserver(stick) : null;
    ro?.observe(el);
    if (el.firstElementChild) ro?.observe(el.firstElementChild);
    lastTopRef.current = el.scrollTop;
    stick();
    // Bounded settle window after mount/switch covers late layout/font reflow
    // that may not produce a ResizeObserver callback on iOS Safari (todo 5214).
    const startedAt = performance.now();
    let frames = 0;
    const settleFrame = () => {
      raf = 0;
      if (!atBottomRef.current) return;
      stick();
      frames += 1;
      if (frames < 60 && performance.now() - startedAt < 800) {
        raf = requestAnimationFrame(settleFrame);
      }
    };
    raf = requestAnimationFrame(settleFrame);
    window.addEventListener("resize", stick);
    window.addEventListener("orientationchange", stick);
    const viewport = window.visualViewport;
    viewport?.addEventListener("resize", stick);
    let cancelled = false;
    const fontsReady = document.fonts?.ready;
    if (fontsReady) {
      void fontsReady.then(() => {
        if (!cancelled) stick();
      });
    }
    return () => {
      cancelled = true;
      el.removeEventListener("scroll", onScroll);
      ro?.disconnect();
      stopSettle();
      window.removeEventListener("resize", stick);
      window.removeEventListener("orientationchange", stick);
      viewport?.removeEventListener("resize", stick);
    };
  }, [messages, containerRef, inline, scopeId]);

  // Only the live entry chat switches to the left/right bubble layout (todo
  // 5208); every other chat and public/share view keeps the timeline.
  const entryChat = useIsEntryChat(scopeId);
  // Entry chat is a gateway input/output log: every message is a distinct
  // user-visible turn (multiple assistant outputs per user input), so keep the
  // flat message order instead of collapsing a round to its last assistant.
  const items = useMemo(
    () => (entryChat ? messages.map((message, index) => ({ type: "message" as const, message, index })) : groupTurns(messages)),
    [messages, entryChat],
  );
  // The desktop "Maximize center" reading column (todo 4689) bounds the turn
  // list only while expanded; the scroller stays full width so its scrollbar
  // sits beside the ChatToc rail. `centered` keeps its own public/share measure.
  const { expanded: readerExpanded } = useReaderLayout();
  const innerClass = entryChat
    ? "y-entry-chat-column"
    : centered
      ? "max-w-3xl mx-auto w-full flex flex-col gap-3"
      : readerExpanded
        ? "y-reading-column flex flex-col gap-3"
        : "flex flex-col gap-3";

  const content: ReactNode = (
    <>
      {items.map((item) => {
        if (item.type === "process_summary") {
          return <div key={`ps-${item.index}`} className={selectMode ? "opacity-40 pointer-events-none" : undefined}><ProcessSummary toolCounts={item.toolCounts} roundMessages={item.roundMessages} roundStartIndex={item.roundStartIndex} defaultExpanded={showProgress} caps={caps} onShowSources={onShowSources} /></div>;
        }
        const isUser = item.message.role === "user";
        const bubbleMessage = entryChat && (isUser || item.message.role === "assistant");
        // Pure-text entry bubbles use a narrower cap; media attachments keep the
        // default 78% row measure and fill it uniformly (todo 5208 width fix).
        const bubbleHasMedia = Boolean(item.message.images?.length || item.message.files?.length || item.message.voice || contentHasInlineMedia(item.message.content));
        const bubbleRowClass = bubbleMessage ? `y-chat-bubble-row ${isUser ? "y-chat-bubble-row-user" : "y-chat-bubble-row-recv"} ${bubbleHasMedia ? "y-chat-bubble-row-media" : "y-chat-bubble-row-text"}` : "";
        const bubble = <Bubble message={item.message} caps={caps} messageIndex={item.index} onShowSources={onShowSources} bubble={bubbleMessage} />;
        if (selectMode) {
          const selected = selectedIndices?.has(item.index) ?? false;
          return (
            <div
              key={item.index}
              id={isUser ? `user-msg-${item.index}` : undefined}
              onClick={() => onToggleSelect?.(item.index)}
              className={`relative cursor-pointer rounded -mx-2 px-2 py-1 transition-colors ${bubbleRowClass} ${selected ? "bg-sol-cyan/10 ring-1 ring-sol-cyan/50" : "hover:bg-sol-base02/40"}`}
            >
              <span className={`absolute right-1 top-1 z-10 inline-flex h-4 w-4 items-center justify-center rounded-full border text-[0.6rem] font-bold ${selected ? "bg-sol-cyan border-sol-cyan text-sol-base03" : "border-sol-base01 text-transparent"}`}>{"✓"}</span>
              <div className="pointer-events-none">{bubble}</div>
            </div>
          );
        }
        return (
          <div key={item.index} id={isUser ? `user-msg-${item.index}` : undefined} className={bubbleRowClass || undefined}>
            {bubble}
          </div>
        );
      })}
      {running && (
        <div className="flex">
          <span className="inline-block w-2.5 h-5 bg-sol-base1" />
        </div>
      )}
    </>
  );

  if (inline) {
    return <div className={`text-xs ${innerClass}`}>{content}</div>;
  }

  const imageScope = createElement(
    ChatImageScope,
    { key: scopeId, scopeId, root: rootEl, allowLocalAttachments },
    <div className={innerClass}>{content}</div>,
  );

  return (
    <div ref={setScroller} className={`flex-1 overflow-y-auto overflow-x-hidden [scrollbar-gutter:stable] px-6 py-4 text-xs${entryChat ? " y-entry-chat-scroller" : ""}`}>
      {imageScope}
    </div>
  );
}

export default memo(ChatTurnList);
