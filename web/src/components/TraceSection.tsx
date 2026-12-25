import { useState } from "react";
import WaterfallChart, { lastSegmentEnd, type TraceChat } from "./WaterfallChart";
import { chatDisplayTitle, getTopicColor, getTopicSolColor, roleLabel } from "./badges";
import { formatDate, formatTime, useI18n } from "../i18n";

const COMPACT_BADGE = "inline-flex items-center px-[5px] py-px rounded-[3px] font-mono font-medium shrink-0 whitespace-nowrap text-[11px]";

function compactTopicBadgeClass(topic: string): string {
  const c = getTopicColor(topic);
  return `${COMPACT_BADGE} truncate ${c.bg} ${c.text}`;
}

function compactDateTime(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

const ROLE_BORDER: Record<string, string> = {
  blue: "border-sol-blue",
  green: "border-sol-green",
  cyan: "border-sol-cyan",
  yellow: "border-sol-yellow",
  magenta: "border-sol-magenta",
  orange: "border-sol-orange",
  violet: "border-sol-violet",
  red: "border-sol-red",
};

/** Colored border + base1 text keeps the role hue while meeting 4.5:1 in both
 * Solarized themes (todo 4996 r2 repair). */
function roleBorderClass(role: string): string {
  return ROLE_BORDER[getTopicSolColor(role)] || "border-sol-base02";
}

interface TraceSectionProps {
  chats: TraceChat[];
  /** Todo context carried by chat entries, so the host opens the chat filtered
   * to this todo (todo 4996). */
  todoId?: string;
  onSelectChat?: (chatId: string, todoId?: string) => void;
  showChatRows?: boolean;
  /** Public share pages keep the current (post-4996) styling. */
  modernStyle?: boolean;
}

export default function TraceSection({ chats, todoId, onSelectChat, showChatRows = true, modernStyle = false }: TraceSectionProps) {
  const { t, language } = useI18n();
  const st = (legacy: string, current: string) => (modernStyle ? current : legacy);
  const [traceOpen, setTraceOpen] = useState(true);
  const waterfallChats = chats.filter((chat) => !chat.linked);
  const orderedChats = chats.map((chat) => ({ chat, end: lastSegmentEnd(chat.segments) }))
    .sort((a, b) => (b.end ?? -Infinity) - (a.end ?? -Infinity));
  const leaderIndex = orderedChats.findIndex(({ chat }) => chat.role === "leader");
  if (leaderIndex > 0) orderedChats.unshift(...orderedChats.splice(leaderIndex, 1));
  const selectChat = (chatId: string) => onSelectChat?.(chatId, todoId);
  const chatTitleFor = (chatId: string) => todoId
    ? t("todoDetail.openChatForTodo", { chatId, todoId })
    : t("trace.openChat");

  return (
    <div className="mt-3 border border-sol-base02 rounded">
      <button
        type="button"
        onClick={() => setTraceOpen((v) => !v)}
        aria-expanded={traceOpen}
        className={st("w-full flex items-center gap-2 px-2 py-1 text-xs text-sol-base01 hover:text-sol-base0 cursor-pointer", "w-full flex items-center gap-2 px-2 py-1 text-xs text-sol-base1 hover:text-sol-base2 cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-sol-blue")}
      >
        <span className={st("text-[0.6rem]", "text-xs")} aria-hidden="true">{traceOpen ? "▼" : "▶"}</span>
        <svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
          <path d="M2 2a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2.586l1.707 1.707a1 1 0 0 0 1.414 0L9.414 14H14a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H2zm2 3h8v1H4V5zm0 3h6v1H4V8z" />
        </svg>
        <span className={st("font-medium text-sol-base0", "font-medium text-sol-base1")}>{t("trace.chatCount", { count: chats.length })}</span>
      </button>
      {traceOpen && (
        <div className="px-2 pb-2">
          {chats.length > 0 ? (
            <>
              <WaterfallChart chats={waterfallChats} onClickChat={selectChat} modernStyle={modernStyle} />
              {showChatRows && (
                <div className={st("mt-2 pt-2 border-t border-sol-base02/60 flex flex-col", "mt-2 pt-2 border-t border-sol-base02/60 space-y-0.5")} data-testid="trace-context-links">
                  {orderedChats.map(({ chat, end }) => {
                    const title = chatDisplayTitle(chat.title) || chat.chat_id;
                    const endDate = end === null ? null : new Date(end);
                    const timestamp = endDate && {
                      date: formatDate(endDate, language),
                      time: formatTime(endDate, language, { seconds: true }),
                      compact: compactDateTime(endDate),
                    };
                    return (
                      <div
                        key={chat.chat_id}
                        onClick={() => selectChat(chat.chat_id)}
                        className={st("px-2 py-[3px] rounded hover:bg-sol-base02 transition-colors cursor-pointer", "px-2 py-1.5 rounded hover:bg-sol-base02/70 transition-colors cursor-pointer")}
                        title={[title, todoId ? `#${todoId}` : ""].filter(Boolean).join(" · ")}
                      >
                        <div className={st("flex flex-wrap items-center gap-[3px] mb-px", "flex flex-wrap items-center gap-1 mb-0.5")}>
                          <button
                            type="button"
                            onClick={(e) => { e.stopPropagation(); navigator.clipboard.writeText(chat.chat_id); }}
                            className={modernStyle ? "inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded border border-sol-blue bg-sol-base02/50 text-sol-base1 font-mono font-medium shrink-0 text-xs cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue" : `${COMPACT_BADGE} gap-[3px] bg-sol-blue/20 text-sol-blue cursor-pointer`}
                            title={`${t("chat.copyChatId")}: ${chat.chat_id}`}
                            aria-label={`${t("chat.copyChatId")}: ${chat.chat_id}`}
                          >
                            <svg className="w-2.5 h-2.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
                            {chat.chat_id.slice(0, 8)}
                          </button>
                          {chat.role && (
                            modernStyle ? (
                              <span className={`inline-flex items-center px-1 py-0.5 rounded border bg-sol-base02/50 text-sol-base1 text-xs truncate ${roleBorderClass(chat.role)}`}>
                                {roleLabel(chat.role, language)}
                              </span>
                            ) : (
                              <span className={compactTopicBadgeClass(chat.role)}>{roleLabel(chat.role, language)}</span>
                            )
                          )}
                          {chat.skill && chat.skill !== chat.role && <span className={st(`${COMPACT_BADGE} bg-sol-base01/20 text-sol-base01`, "inline-flex items-center px-1 py-0.5 rounded font-mono font-medium shrink-0 text-xs bg-sol-base02/50 text-sol-base1")}>{chat.skill}</span>}
                          {!modernStyle && chat.bot_name && <span className={`${COMPACT_BADGE} bg-sol-violet/20 text-sol-violet`}>{chat.bot_name}</span>}
                          {chat.origin === "codex_desktop" && <span className={st(`${COMPACT_BADGE} bg-sol-cyan/20 text-sol-cyan`, "inline-flex items-center px-1 py-0.5 rounded border border-sol-cyan bg-sol-base02/50 text-sol-base1 font-mono font-medium shrink-0 text-xs")}>{t("trace.codexDesktop")}</span>}
                          {chat.read_only && <span className={st(`${COMPACT_BADGE} bg-sol-base01/20 text-sol-base01`, "inline-flex items-center px-1 py-0.5 rounded font-mono font-medium shrink-0 text-xs bg-sol-base02/50 text-sol-base1")}>{t("trace.readOnly")}</span>}
                          {onSelectChat && modernStyle && (
                            <button
                              type="button"
                              onClick={(e) => { e.stopPropagation(); selectChat(chat.chat_id); }}
                              className="ml-auto shrink-0 text-xs font-medium px-1.5 py-0.5 rounded cursor-pointer bg-sol-base02/50 text-sol-base1 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue"
                              title={chatTitleFor(chat.chat_id)}
                              aria-label={chatTitleFor(chat.chat_id)}
                            >
                              {t("trace.openChat")}
                            </button>
                          )}
                        </div>
                        <div className={st("flex items-baseline gap-2", "flex items-center gap-1.5")}>
                          <span className={st("flex-1 min-w-0 truncate text-[0.75rem] leading-[1.35] text-sol-base0", "flex-1 min-w-0 truncate text-sm text-sol-base1")} title={title}>{title}</span>
                          {timestamp && (modernStyle
                            ? <span className="text-xs text-sol-base1 shrink-0 text-right">{timestamp.date}<br/>{timestamp.time}</span>
                            : <span className="text-[11px] leading-[1.35] text-sol-base01 shrink-0 text-right whitespace-nowrap" title={`${timestamp.date} ${timestamp.time}`}>{timestamp.compact}</span>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </>
          ) : (
            <p className={st("text-sol-base01 italic text-xs mt-1", "text-sol-base1 italic text-xs mt-1")}>{t("trace.noChats")}</p>
          )}
        </div>
      )}
    </div>
  );
}
