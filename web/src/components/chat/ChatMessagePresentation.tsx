import { memo, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import ReactMarkdown, { defaultUrlTransform } from "react-markdown";
import remarkGfm from "remark-gfm";
import { useI18n } from "../../i18n";
import { ChatImage, ChatImageReference, ChatMessageFiles, ChatMessageImages } from "../ChatImage";
import { citationDomain, citationHostname } from "../citationDomain";
import { normalizeLinks, type NormalizedCitationLink } from "../citationLinks";
import remarkStripComments from "../../utils/remarkStripComments";
import remarkEntityReferences from "../../utils/remarkEntityReferences";
import { isChatImagePath, isNotePathCandidate, parseEntityHref, splitEntityContent } from "../../utils/entityLinks";
import { parseChatPrefix } from "../../utils/chatPrefix";
import { openRouteToken, parseRoutePrefix } from "../../utils/routePrefix";
import { runHostCommand } from "../../host/commands";
import { splitHandoffMarkers } from "../../utils/handoffMarker";
import { splitDevCallbackMarker } from "../../utils/devCallbackMarker";
import HandoffTip from "./HandoffTip";
import DevCallbackFooter from "./DevCallbackFooter";
import { EntityReferenceChip, MarkdownFencedBlock, MarkdownImageReferenceProvider, MarkdownLinkText, MarkdownPathAnchor, MarkdownPathCode, type MarkdownImageReferenceRenderProps } from "../shell/MarkdownPathLink";
import { CopyButton, RoutePrefixChips, TimestampLine, nodeText } from "./messageChrome";
import { ToolCallView, type GetPresentedContent, type LoadPresentedContent, type PresentedContentState } from "./toolCallView";

export type ChatMessageRole = "user" | "assistant" | "tool_pending" | "tool_result" | "tool_denied" | "system";

export type PresentedCitationLink = string | {
  url: string;
  title?: string;
  snippet?: string;
  last_updated?: string;
};

export interface PresentedFileReference {
  path: string;
  line?: number;
}

/** One stored take a message produced (contract v35, todo 4489). */
export interface PresentedVoiceTake {
  take_id: string;
  duration_ms: number;
}
/** Legacy single `take_id`/`duration_ms` or the multi-take `takes` list. */
export interface PresentedVoice {
  take_id?: string;
  duration_ms?: number;
  takes?: PresentedVoiceTake[];
}

export type ResolveFileReference = (
  href?: string | null,
  options?: { allowRelative?: boolean },
) => PresentedFileReference | null;

export interface ChatMessagePresentationProps {
  role: ChatMessageRole;
  content: string;
  toolName?: string;
  arguments?: Record<string, unknown>;
  timestamp?: string;
  images?: string[];
  files?: string[];
  voice?: PresentedVoice;
  links?: PresentedCitationLink[];
  dimmed?: boolean;
  /** Entry chat left/right bubble layout (todo 5208); default timeline. */
  bubble?: boolean;
  toolCallId?: string;
  contentTruncated?: boolean;
  contentLength?: number;
  onLoadFullContent?: LoadPresentedContent;
  getFullContent?: GetPresentedContent;
  onOpenFile?: (path: string, line?: number) => void;
  onShowSources?: (links: PresentedCitationLink[]) => void;
  onSelectChat?: (chatId: string) => void;
  onSelectTrace?: (traceId: string) => void;
  resolveFileReference?: ResolveFileReference;
  /**
   * Existence check for a chat-id reference before it becomes clickable
   * (contract v41, todo 4730). Referentially stable; a rejected/errored id
   * stays plain text. Chat-id linkification requires this together with
   * `onSelectChat`: without either one the ids stay plain text.
   */
  verifyChat?: (chatId: string) => boolean | Promise<boolean>;
  /**
   * Entity-reference capability (todo 5011, contract v47): verify one
   * `(entityType, id)` and open it through the caller (the chat module calls
   * the host `tag.open` command). Absent both = inert chip with no request
   * (public share / read-only snapshot); a rejected target stays plain text.
   */
  verifyEntity?: (entityType: string, id: string) => boolean | Promise<boolean>;
  onOpenEntity?: (
    entityType: string,
    id: string,
    options?: { title?: string; newTab?: boolean },
  ) => void;
  /** Extra entity type codes (module carriers) recognized in prose/inline code. */
  entityTypes?: readonly string[];
  /**
   * Renders the play control for `voice`. Absent capability = text only, so
   * public/share/fallback views never gain voice logic (contract v35).
   */
  voiceControl?: (voice: PresentedVoice) => ReactNode;
}

export type { PresentedContentState, LoadPresentedContent, GetPresentedContent };

interface HastNode {
  type?: string;
  tagName?: string;
  value?: string;
  properties?: { className?: string | string[]; [key: string]: unknown };
  children?: HastNode[];
}

function parseCitationHref(href?: string): number[] | null {
  if (!href?.startsWith("cite://")) return null;
  const indices = href.slice("cite://".length).split(",").map((part) => Number.parseInt(part, 10)).filter((n) => Number.isFinite(n) && n > 0);
  return indices.length > 0 ? indices : null;
}

const CITATION_RUN_RE = /(\[\d+\])+/g;
const CITATION_INDEX_RE = /\[(\d+)\]/g;

export function preprocessCitationLinks(content: string, links?: PresentedCitationLink[]): string {
  if (!links?.length) return content;
  return content.replace(CITATION_RUN_RE, (match) => {
    const indices = Array.from(match.matchAll(CITATION_INDEX_RE), (item) => item[1]);
    return indices.length ? `[cite](cite://${indices.join(",")})` : match;
  });
}

function CitationChip({ citationIndices, citationLinks, fallback }: { citationIndices: number[]; citationLinks: NormalizedCitationLink[]; fallback: ReactNode }) {
  const [open, setOpen] = useState(false);
  const closeTimerRef = useRef<number | null>(null);
  const citedLinks = citationIndices.map((n) => citationLinks[n - 1]).filter((link): link is NormalizedCitationLink => Boolean(link?.url));
  const firstLink = citedLinks[0];
  useEffect(() => () => {
    if (closeTimerRef.current !== null) window.clearTimeout(closeTimerRef.current);
  }, []);
  if (!firstLink || citedLinks.length !== citationIndices.length) return <>{fallback}</>;
  const show = () => {
    if (closeTimerRef.current !== null) window.clearTimeout(closeTimerRef.current);
    setOpen(true);
  };
  const hide = () => {
    if (closeTimerRef.current !== null) window.clearTimeout(closeTimerRef.current);
    closeTimerRef.current = window.setTimeout(() => setOpen(false), 120);
  };
  const label = citationIndices.length === 1 ? citationDomain(firstLink.url) : `${citationDomain(firstLink.url)} +${citationIndices.length - 1}`;
  return (
    <span className="relative inline-flex align-baseline" onMouseEnter={show} onMouseLeave={hide} onFocus={show} onBlur={hide} data-testid="citation-chip">
      <button type="button" onClick={() => window.open(firstLink.url, "_blank", "noopener,noreferrer")} className="mx-0.5 inline-flex cursor-pointer items-center rounded-full border border-sol-base01/40 bg-sol-base02 px-1.5 py-0.5 align-baseline font-mono text-[0.65rem] font-semibold leading-none text-sol-cyan hover:border-sol-cyan hover:bg-sol-base01/20">{label}</button>
      {open && (
        <span className="absolute left-0 top-full z-30 mt-1 block max-w-xs rounded border border-sol-base01/30 bg-sol-base02 p-2 text-[0.65rem] leading-snug text-sol-base0 shadow-float" onMouseEnter={show} onMouseLeave={hide}>
          {citedLinks.map((link, index) => (
            <a key={`${link.url}-${citationIndices[index]}`} href={link.url} target="_blank" rel="noopener noreferrer" className="block min-w-0 truncate rounded px-1 py-0.5 text-sol-blue hover:bg-sol-base01/20 hover:underline" onClick={(event) => event.stopPropagation()}>
              <span className="font-mono text-sol-base01">[{citationIndices[index]}]</span> {link.title || citationHostname(link.url)}
            </a>
          ))}
        </span>
      )}
    </span>
  );
}

function hastText(node: HastNode): string {
  if (typeof node.value === "string") return node.value;
  return node.children?.map(hastText).join("") ?? "";
}

// Raw fenced-block text from the parsed tree, so the per-block copy action never
// depends on the rendered DOM or the language label. The parser appends one
// final newline before the closing fence; drop only that one.
function codeTextFromPreNode(node?: HastNode): string | null {
  const codeNode = node?.children?.find((child) => child.type === "element" && child.tagName === "code");
  if (!codeNode) return null;
  return hastText(codeNode).replace(/\n$/, "");
}

const USER_MSG_MAX_LINES = 3;

function routeTokenOpener(onSelectChat?: (chatId: string) => void) {
  return (token: string) => {
    openRouteToken(token, {
      openChat: (chatId) => {
        if (onSelectChat) onSelectChat(chatId);
        else runHostCommand("chat.open", { chatId });
      },
      openTodoChat: (todoId) => runHostCommand("todo.open", { todoId }),
      openTagChat: (tag) => runHostCommand("module.openManagerChat", { tag }),
    });
  };
}

const renderChatImageReference = (props: MarkdownImageReferenceRenderProps) => (
  <ChatImageReference raw={props.raw} noteId={props.noteId} fallback={props.fallback} />
);

function UserMessage({ content, images, files, voice, voiceControl, timestamp, onSelectChat, onSelectTrace, onOpenEntity, verifyEntity, entityTypes, resolveFileReference, onOpenFile, bubble }: Pick<ChatMessagePresentationProps, "content" | "images" | "files" | "voice" | "voiceControl" | "timestamp" | "onSelectChat" | "onSelectTrace" | "onOpenEntity" | "verifyEntity" | "entityTypes" | "resolveFileReference" | "onOpenFile" | "bubble">) {
  const { t } = useI18n();
  const contentRef = useRef<HTMLDivElement | null>(null);
  const [clamped, setClamped] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const prefixInfo = parseChatPrefix(content);
  // The handoff markers render as a tip and are removed from the bubble only
  // here: the stored message and the model-facing prompt keep them.
  const { markers, cleanContent } = splitHandoffMarkers(prefixInfo ? prefixInfo.cleanContent : content);
  const routePrefix = parseRoutePrefix(cleanContent, { allowInline: true });
  const openRouteToken = routeTokenOpener(onSelectChat);
  // The dev callback marker renders as a structured footer and is removed from
  // the bubble only here: the stored message, copy-free raw line and the
  // model-facing prompt keep it.
  const { callback, rawLine, cleanContent: displayContent } = splitDevCallbackMarker(routePrefix ? routePrefix.cleanContent : cleanContent);
  const callbackFooter = callback && rawLine !== null ? { callback, rawLine } : null;
  const contentParts = splitEntityContent(displayContent, entityTypes);
  const hasBody = displayContent.length > 0 || Boolean(images?.length) || Boolean(files?.length) || Boolean(voice) || (markers.length === 0 && callbackFooter === null);
  useLayoutEffect(() => {
    const el = contentRef.current;
    if (!el) return;
    const inlineImages = Array.from(el.querySelectorAll<HTMLElement>("[data-chat-inline-image]"));
    const previousDisplay = inlineImages.map((node) => node.style.display);
    for (const node of inlineImages) node.style.display = "none";
    let scrollHeight = 0;
    try {
      scrollHeight = el.scrollHeight;
    } finally {
      inlineImages.forEach((node, index) => {
        node.style.display = previousDisplay[index];
      });
    }
    const lineHeight = parseFloat(getComputedStyle(el).lineHeight) || 16;
    setClamped(scrollHeight > lineHeight * USER_MSG_MAX_LINES + 1);
  }, [displayContent]);
  const mediaBlock = <ChatMessageImages images={images} grid={bubble} />;
  const contentBody = (
    <>
      {bubble ? mediaBlock : null}
      <div ref={contentRef} className={`y-chat-message-text ${bubble ? "text-sol-base2" : "text-sol-base1"} whitespace-pre-wrap break-words min-w-0${!expanded && clamped ? " line-clamp-3" : ""}`}>{contentParts.map((part, index) => {
        if (part.entityType && part.id) {
          const chip = (
            <EntityReferenceChip
              key={`ref-${index}`}
              entityType={part.entityType}
              id={part.id}
              verifyEntity={verifyEntity}
              onOpenEntity={onOpenEntity}
              rejected={part.text
                ? <span>{part.text}</span>
                : part.entityType === "note" && isNotePathCandidate(part.id)
                  ? <span>{part.label ?? part.id}</span>
                  : undefined}
            >
              {part.label || part.id}
            </EntityReferenceChip>
          );
          if (part.entityType === "note" && isChatImagePath(part.id)) {
            return (
              <ChatImageReference
                key={`ref-${index}-${expanded ? "expanded" : "collapsed"}`}
                raw={part.label}
                noteId={part.id}
                fallback={chip}
              />
            );
          }
          return chip;
        }
        return <span key={`text-${index}`}>{part.text ?? ""}</span>;
      })}</div>
      {clamped && <button type="button" onClick={() => setExpanded(!expanded)} className="text-sol-blue text-xs mt-0.5 hover:underline cursor-pointer">{expanded ? t("chat.message.showLess") : t("chat.message.showMore")}</button>}
      {voice && voiceControl ? voiceControl(voice) : null}
      {bubble ? null : mediaBlock}
      <ChatMessageFiles files={files} />
      {callbackFooter && (
        <DevCallbackFooter
          callback={callbackFooter.callback}
          rawLine={callbackFooter.rawLine}
          resolveFileReference={resolveFileReference}
          onOpenFile={onOpenFile}
        />
      )}
    </>
  );
  return (
    <div data-testid="message-user" className={bubble ? "flex flex-col items-end min-w-0" : undefined}>
      <TimestampLine timestamp={timestamp} routeTokens={routePrefix?.tokens} onOpenRouteToken={openRouteToken} routeTitle={routePrefix?.title} traceId={prefixInfo?.traceId} routine={prefixInfo?.routine} fromSkill={prefixInfo?.fromSkill} toSkill={prefixInfo?.toSkill} fromChatId={prefixInfo?.fromChatId} toChatId={prefixInfo?.toChatId} onSelectChat={onSelectChat} onSelectTrace={onSelectTrace} />
      <HandoffTip markers={markers} />
      {hasBody && (bubble ? (
        <div className="group/y-bubble y-chat-bubble y-chat-bubble-user min-w-0 max-w-full">
          <CopyButton text={displayContent} className="absolute right-1 top-1 z-10 opacity-0 transition-opacity group-hover/y-bubble:opacity-100 focus:opacity-100" />
          <div className="min-w-0">{contentBody}</div>
        </div>
      ) : (
        <div className="group relative bg-sol-base02/60 rounded px-2 py-1.5 -mx-2">
          <CopyButton text={displayContent} className="absolute right-1 top-1 opacity-0 transition-opacity group-hover:opacity-100" />
          <div className="flex items-baseline">
            <span className="text-sol-base1 font-mono y-chat-prompt-text mr-2 select-none shrink-0">&gt;</span>
            <div className="min-w-0 flex-1">{contentBody}</div>
          </div>
        </div>
      ))}
      {!hasBody && callbackFooter && (
        <DevCallbackFooter
          callback={callbackFooter.callback}
          rawLine={callbackFooter.rawLine}
          standalone
          resolveFileReference={resolveFileReference}
          onOpenFile={onOpenFile}
        />
      )}
    </div>
  );
}

function SourceDisclosure({ links, onShowSources, rawLinks }: { links: NormalizedCitationLink[]; onShowSources?: (links: PresentedCitationLink[]) => void; rawLinks?: PresentedCitationLink[] }) {
  const { t } = useI18n();
  if (!links.length) return null;
  const sourceLabel = t(links.length === 1 ? "chat.message.sourceOne" : "chat.message.sourceMany", { count: links.length });
  if (onShowSources) {
    return (
      <button type="button" data-testid="sources-button" onClick={() => onShowSources(rawLinks || links)} className="mt-2 inline-flex items-center rounded-full border border-sol-base02 px-2 py-1 font-mono text-xs font-semibold text-sol-base1 hover:border-sol-blue hover:text-sol-blue">
        {sourceLabel}
      </button>
    );
  }
  return (
    <details className="mt-2" data-testid="source-disclosure">
      <summary className="inline-flex cursor-pointer items-center rounded-full border border-sol-base02 px-2 py-1 font-mono text-xs font-semibold text-sol-base1">{sourceLabel}</summary>
      <ul className="mt-1 flex flex-col gap-0.5">
        {links.map((link) => (
          <li key={link.url}><a href={link.url} target="_blank" rel="noopener noreferrer" className="text-xs text-sol-blue hover:underline">{link.title || citationHostname(link.url)}</a></li>
        ))}
      </ul>
    </details>
  );
}

function ChatMessagePresentation(props: ChatMessagePresentationProps) {
  const {
    role, content, images, files, voice, links, toolName, arguments: args, timestamp, dimmed, toolCallId,
    bubble, contentTruncated, contentLength, onLoadFullContent, getFullContent, onOpenFile, onShowSources,
    onSelectChat, onSelectTrace, resolveFileReference, verifyChat, verifyEntity, onOpenEntity,
    entityTypes, voiceControl,
  } = props;
  const { t } = useI18n();
  if (role === "system") return <div data-testid="message-system" className="self-center text-sol-base1 y-chat-system-text py-1">{content}</div>;
  if (role === "tool_pending" || role === "tool_result" || role === "tool_denied") {
    const status = role === "tool_pending" ? "pending" : role === "tool_denied" ? "denied" : "done";
    return (
      <ToolCallView
        toolName={toolName || "tool"}
        args={args}
        content={role === "tool_pending" ? "" : content}
        status={status}
        toolCallId={toolCallId}
        contentTruncated={contentTruncated}
        contentLength={contentLength}
        onLoadFullContent={onLoadFullContent}
        getFullContent={getFullContent}
        onOpenFile={onOpenFile}
      />
    );
  }
  if (role === "user") return <UserMessage content={content} images={images} files={files} voice={voice} voiceControl={voiceControl} timestamp={timestamp} onSelectChat={onSelectChat} onSelectTrace={onSelectTrace} onOpenEntity={onOpenEntity} verifyEntity={verifyEntity} entityTypes={entityTypes} resolveFileReference={resolveFileReference} onOpenFile={onOpenFile} bubble={bubble} />;

  const routePrefix = dimmed ? null : parseRoutePrefix(content);
  const openRouteToken = routeTokenOpener(onSelectChat);
  const markdownContent = preprocessCitationLinks(routePrefix ? routePrefix.cleanContent : content, links);
  const citationLinks = normalizeLinks(links);
  // Legacy chat-only callers (a pre-v47 chat module) still get chat links: map
  // their pair into the generic entity capability for the chat type, while a
  // public/read-only view has neither capability and renders inert chips with
  // no existence requests (todo 5011).
  const legacyChat = Boolean(onSelectChat && verifyChat);
  const entityOpen = onOpenEntity ?? (legacyChat
    ? (entityType: string, id: string) => { if (entityType === "chat") onSelectChat?.(id); }
    : undefined);
  const entityVerify = verifyEntity ?? (legacyChat
    ? (entityType: string, id: string) => (entityType === "chat" ? verifyChat?.(id) ?? false : false)
    : undefined);
  const remarkPlugins = entityTypes?.length
    ? [remarkGfm, remarkStripComments, [remarkEntityReferences, { extraTypes: entityTypes }]] as any
    : [remarkGfm, remarkStripComments, remarkEntityReferences];
  const markdownBody = (
    <>
      {bubble ? <ChatMessageImages images={images} grid /> : null}
      <MarkdownImageReferenceProvider render={renderChatImageReference}>
        <ReactMarkdown
          remarkPlugins={remarkPlugins}
          urlTransform={(url: string) => url.startsWith("cite://") || parseEntityHref(url) ? url : defaultUrlTransform(url)}
          components={{
            img({ src, alt, title, ...imgProps }: { src?: string; alt?: string; title?: string; [key: string]: unknown }) {
              const raw = typeof src === "string" ? src : "";
              const fallback = (
                <ChatImage
                  src={raw}
                  alt={alt}
                  title={title}
                  width={typeof imgProps.width === "string" || typeof imgProps.width === "number" ? imgProps.width : undefined}
                  height={typeof imgProps.height === "string" || typeof imgProps.height === "number" ? imgProps.height : undefined}
                  className={typeof imgProps.className === "string" ? imgProps.className : undefined}
                />
              );
              if (!raw || !isChatImagePath(raw)) return fallback;
              return <ChatImageReference raw={raw} fallback={fallback} />;
            },
            pre({ children, node }: { children?: ReactNode; node?: HastNode }) {
              const code = codeTextFromPreNode(node) ?? nodeText(children).replace(/\n$/, "");
              if (!code) return <pre><MarkdownFencedBlock>{children}</MarkdownFencedBlock></pre>;
              return (
                <div className="group/code relative">
                  <CopyButton text={code} label={t("chat.copy.code")} className="absolute right-1 top-1 z-10 opacity-0 transition-opacity group-hover/code:opacity-100 pointer-coarse:opacity-100" />
                  <pre><MarkdownFencedBlock>{children}</MarkdownFencedBlock></pre>
                </div>
              );
            },
            a({ href, children, node, ...anchorProps }: { href?: string; children?: ReactNode; node?: { url?: string }; [key: string]: unknown }) {
              const rawHref = href || node?.url;
              const citationIndices = parseCitationHref(rawHref);
              if (citationIndices) return <CitationChip citationIndices={citationIndices} citationLinks={citationLinks} fallback={typeof children === "string" ? children : ""} />;
              const entityRef = parseEntityHref(rawHref);
              if (entityRef) {
                const anchor = <MarkdownPathAnchor href={rawHref} onOpenEntity={entityOpen} verifyEntity={entityVerify} onOpenChat={onSelectChat} verifyChat={verifyChat}>{children}</MarkdownPathAnchor>;
                if (entityRef.entityType === "note" && isChatImagePath(entityRef.id)) {
                  return <ChatImageReference raw={typeof children === "string" ? children : undefined} noteId={entityRef.id} fallback={anchor} />;
                }
                return anchor;
              }
              const fileRef = resolveFileReference?.(rawHref);
              const linkFallback = fileRef && onOpenFile
                ? <a href={rawHref} onClick={(event) => { event.preventDefault(); onOpenFile(fileRef.path, fileRef.line); }} {...anchorProps}><MarkdownLinkText>{children}</MarkdownLinkText></a>
                : <a href={href} {...anchorProps}><MarkdownLinkText>{children}</MarkdownLinkText></a>;
              const imageRaw = isChatImagePath(fileRef?.path) ? fileRef?.path : isChatImagePath(rawHref) ? rawHref : undefined;
              if (imageRaw) return <ChatImageReference raw={imageRaw} fallback={linkFallback} />;
              return linkFallback;
            },
            code({ children, className, ...codeProps }: { children?: ReactNode; className?: string; [key: string]: unknown }) {
              // The remark plugin marks a recognised inline-code chat id with
              // `data-chat-id`; fenced blocks never carry it (todo 4730).
              const chatId = typeof codeProps["data-chat-id"] === "string" ? codeProps["data-chat-id"] : undefined;
              const entityType = typeof codeProps["data-entity-type"] === "string" ? codeProps["data-entity-type"] : undefined;
              const entityId = typeof codeProps["data-entity-id"] === "string" ? codeProps["data-entity-id"] : undefined;
              return (
                <MarkdownPathCode
                  raw={String(children).replace(/\n$/, "")}
                  className={className}
                  chatId={chatId}
                  onOpenChat={onSelectChat}
                  verifyChat={verifyChat}
                  entityType={entityType}
                  entityId={entityId}
                  onOpenEntity={entityOpen}
                  verifyEntity={entityVerify}
                  resolver={resolveFileReference}
                  open={onOpenFile ? (target) => onOpenFile(target.path, target.line) : undefined}
                  copyable
                  rest={codeProps}
                >
                  {children}
                </MarkdownPathCode>
              );
            },
          } as any}
        >{markdownContent}</ReactMarkdown>
      </MarkdownImageReferenceProvider>
      <SourceDisclosure links={citationLinks} onShowSources={onShowSources} rawLinks={links} />
      {voice && voiceControl ? voiceControl(voice) : null}
      {bubble ? null : <ChatMessageImages images={images} />}
      <ChatMessageFiles files={files} />
    </>
  );
  if (bubble) {
    return (
      <div className="group relative flex flex-col items-start min-w-0" data-testid="message-assistant">
        {!dimmed && <TimestampLine timestamp={timestamp} />}
        <div className="group/y-bubble relative y-chat-bubble y-chat-bubble-recv min-w-0 max-w-full">
          <CopyButton text={content} className="absolute right-1 top-1 z-10 opacity-0 transition-opacity group-hover/y-bubble:opacity-100 focus:opacity-100" />
          {routePrefix?.tokens?.length ? (
            <div className="flex flex-wrap items-center gap-1 mb-1.5" data-testid="route-prefix-line">
              <RoutePrefixChips tokens={routePrefix.tokens} onOpen={openRouteToken} flush />
            </div>
          ) : null}
          {routePrefix?.title ? (
            <div data-testid="route-prefix-title" title={routePrefix.title} className="mb-1.5 max-w-full truncate text-[0.65rem] leading-snug text-sol-base01">
              {routePrefix.title}
            </div>
          ) : null}
          <div className="y-chat-message-text prose prose-sm max-w-none text-sol-base2">
            {markdownBody}
          </div>
        </div>
      </div>
    );
  }
  return (
    <div className="group relative" data-testid="message-assistant">
      <CopyButton text={content} className="absolute right-0 top-0 z-10 opacity-0 transition-opacity group-hover:opacity-100" />
      {!dimmed && <TimestampLine timestamp={timestamp} routeTokens={routePrefix?.tokens} onOpenRouteToken={openRouteToken} routeTitle={routePrefix?.title} />}
      <div className="y-chat-message-text prose prose-sm max-w-none text-sol-base1">
        {markdownBody}
      </div>
    </div>
  );
}

export default memo(ChatMessagePresentation);
