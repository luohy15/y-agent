import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { formatDateTime, useI18n } from "../../i18n";
import { CHAT_BADGE, ROUTINE_BADGE, TRACE_BADGE, roleLabel, topicBadgeClass } from "../badges";

async function writeClipboard(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text);
    return;
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    try {
      document.execCommand("copy");
    } finally {
      document.body.removeChild(area);
    }
  }
}

export function CopyButton({ text, className, label }: { text: string; className?: string; label?: string }) {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
  }, []);
  return (
    <button
      type="button"
      onClick={(event) => {
        event.stopPropagation();
        writeClipboard(text).then(() => {
          setCopied(true);
          if (timerRef.current !== null) window.clearTimeout(timerRef.current);
          timerRef.current = window.setTimeout(() => setCopied(false), 1200);
        });
      }}
      title={copied ? t("chat.copy.copied") : t("chat.copy.copy")}
      aria-label={copied ? t("chat.copy.copied") : (label ?? t("chat.copy.message"))}
      className={`inline-flex items-center justify-center rounded border border-sol-base02 bg-sol-base03/80 p-1 text-sol-base01 transition-colors hover:border-sol-blue hover:text-sol-blue focus:opacity-100 ${copied ? "text-sol-green border-sol-green/60" : ""} ${className ?? ""}`}
    >
      {copied ? (
        <svg className="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="20 6 9 17 4 12" /></svg>
      ) : (
        <svg className="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="9" y="9" width="13" height="13" rx="2" ry="2" /><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" /></svg>
      )}
    </button>
  );
}

function RoutePrefixChip({ token, onCopied, onOpen, flush }: { token: string; onCopied: (token: string) => void; onOpen?: (token: string) => void; flush?: boolean }) {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
  }, []);
  const copy = (event: MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    writeClipboard(token).then(() => {
      setCopied(true);
      onCopied(token);
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
      timerRef.current = window.setTimeout(() => setCopied(false), 1200);
    });
  };
  const open = (event: MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    onOpen?.(token);
  };
  return (
    <span
      data-testid="route-prefix-chip"
      data-copy={token}
      onClick={(event) => event.stopPropagation()}
      className={`group${flush ? "" : " ml-1.5"} pointer-events-auto inline-flex items-center gap-1 whitespace-nowrap rounded px-1.5 py-0.5 font-mono text-[11px] font-semibold leading-[1.2] transition-colors ${copied ? "bg-sol-green/18 text-[#a3b73c] ring-1 ring-inset ring-sol-green/45" : "bg-sol-cyan/12 text-sol-cyan hover:bg-sol-cyan/22"}`}
    >
      <button
        type="button"
        data-testid="route-prefix-open"
        title={t("chat.routePrefix.openTitle", { token })}
        aria-label={t("chat.routePrefix.openTitle", { token })}
        onClick={open}
        className="cursor-pointer bg-transparent p-0 font-mono text-[11px] font-semibold leading-[1.2] text-inherit focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-cyan"
      >
        {token}
      </button>
      <button
        type="button"
        data-testid="route-prefix-copy"
        title={copied ? t("chat.copy.copied") : t("chat.routePrefix.copyTitle", { token })}
        aria-label={t("chat.routePrefix.copyLabel", { token })}
        onClick={copy}
        className="inline-flex cursor-pointer items-center bg-transparent p-0 text-inherit focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-cyan"
      >
        {copied ? (
          <svg className="h-2.5 w-2.5 flex-none opacity-65 transition-opacity group-hover:opacity-95" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12" /></svg>
        ) : (
          <svg className="h-2.5 w-2.5 flex-none opacity-65 transition-opacity group-hover:opacity-95" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2" ry="2" /><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" /></svg>
        )}
      </button>
    </span>
  );
}

export function RoutePrefixChips({ tokens, onOpen, flush }: { tokens: readonly string[]; onOpen?: (token: string) => void; flush?: boolean }) {
  const { t } = useI18n();
  const [toastToken, setToastToken] = useState<string | null>(null);
  const toastTimerRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (toastTimerRef.current !== null) window.clearTimeout(toastTimerRef.current);
  }, []);
  const showToast = (token: string) => {
    setToastToken(token);
    if (toastTimerRef.current !== null) window.clearTimeout(toastTimerRef.current);
    toastTimerRef.current = window.setTimeout(() => setToastToken(null), 1200);
  };
  return (
    <>
      {tokens.map((token) => (
        <RoutePrefixChip key={token} token={token} onCopied={showToast} onOpen={onOpen} flush={flush} />
      ))}
      {toastToken !== null && (
        <div
          role="status"
          aria-live="polite"
          data-testid="route-prefix-toast"
          className="fixed bottom-[22px] left-1/2 z-[80] flex -translate-x-1/2 items-center rounded border border-sol-green/55 bg-sol-base02 px-3 py-1.5 text-[11px] text-sol-base2 shadow-float"
        >
          <span className="mr-1 font-bold text-[#a3b73c]">✓</span>
          {t("chat.routePrefix.copied", { token: toastToken })}
        </div>
      )}
    </>
  );
}

export function TimestampLine({
  timestamp,
  routeTokens,
  onOpenRouteToken,
  routeTitle,
  traceId,
  routine,
  fromSkill,
  toSkill,
  fromChatId,
  toChatId,
  onSelectChat,
  onSelectTrace,
}: {
  timestamp?: string;
  routeTokens?: readonly string[];
  onOpenRouteToken?: (token: string) => void;
  routeTitle?: string;
  traceId?: string;
  routine?: string;
  fromSkill?: string;
  toSkill?: string;
  fromChatId?: string;
  toChatId?: string;
  onSelectChat?: (chatId: string) => void;
  onSelectTrace?: (traceId: string) => void;
}) {
  const { language } = useI18n();
  const formatted = formatDateTime(timestamp, language, { seconds: true });
  const hasAny = formatted || routeTokens?.length || routeTitle || traceId || routine || fromSkill || toSkill || fromChatId || toChatId;
  if (!hasAny) return null;
  const hasFrom = fromSkill || fromChatId;
  const hasTo = toSkill || toChatId;
  // `from:` / `to:` carry a closed role or a free-form skill name. Roles are
  // system copy and localize; a skill name is data and stays verbatim.
  const topicText = (topic: string) => roleLabel(topic, language) || topic;
  const chatClass = (chatId: string, handler?: (chatId: string) => void) => (
    <span
      className={`ml-1 text-[0.6rem] ${CHAT_BADGE}${handler ? " hover:bg-sol-blue/30 cursor-pointer" : ""}`}
      onClick={handler ? () => handler(chatId) : undefined}
    >
      {chatId}
    </span>
  );
  return (
    <div className="y-chat-timestamp-text text-sol-base01 mb-1 flex flex-wrap items-center gap-y-1" data-testid="message-timestamp">
      {formatted && <span>{formatted}</span>}
      {routeTokens?.length ? <RoutePrefixChips tokens={routeTokens} onOpen={onOpenRouteToken} /> : null}
      {traceId && (
        <span
          className={`ml-1.5 text-[0.6rem] ${TRACE_BADGE}${onSelectTrace ? " hover:bg-sol-base01/30 cursor-pointer" : ""}`}
          onClick={onSelectTrace ? () => onSelectTrace(traceId) : undefined}
        >
          #{traceId}
        </span>
      )}
      {routine && <span className={`ml-1.5 text-[0.6rem] ${ROUTINE_BADGE}`}>{routine}</span>}
      {fromSkill && <span className={`ml-1.5 text-[0.6rem] ${topicBadgeClass(fromSkill)}`}>{topicText(fromSkill)}</span>}
      {fromChatId && chatClass(fromChatId, onSelectChat)}
      {hasFrom && hasTo && <span className="ml-1 text-sol-base01">→</span>}
      {toSkill && <span className={`ml-1 text-[0.6rem] ${topicBadgeClass(toSkill)}`}>{topicText(toSkill)}</span>}
      {toChatId && chatClass(toChatId, onSelectChat)}
      {routeTitle && (
        <span data-testid="route-prefix-title" title={routeTitle} className="basis-full min-w-0 truncate text-[0.65rem] leading-snug text-sol-base01">
          {routeTitle}
        </span>
      )}
    </div>
  );
}

export function nodeText(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(nodeText).join("");
  return "";
}
