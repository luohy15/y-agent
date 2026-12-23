import { useState } from "react";
import WaterfallChart, { lastSegmentEnd, type TraceChat } from "./WaterfallChart";
import { CHAT_BADGE, chatDisplayTitle, roleLabel, topicBadgeClass } from "./badges";
import { formatDate, formatTime, useI18n } from "../i18n";

interface TraceSectionProps {
  chats: TraceChat[];
  /** Todo context carried by chat entries, so the host opens the chat filtered
   * to this todo (todo 4996). */
  todoId?: string;
  onSelectChat?: (chatId: string, todoId?: string) => void;
  onOpenContext?: (chatId: string) => void;
  showChatRows?: boolean;
}

export default function TraceSection({ chats, todoId, onSelectChat, onOpenContext, showChatRows = true }: TraceSectionProps) {
  const { t, language } = useI18n();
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
        className="w-full flex items-center gap-2 px-2 py-1 text-xs text-sol-base1 hover:text-sol-base0 cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-sol-blue"
      >
        <span className="text-[11px]" aria-hidden="true">{traceOpen ? "▼" : "▶"}</span>
        <svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
          <path d="M2 2a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2.586l1.707 1.707a1 1 0 0 0 1.414 0L9.414 14H14a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H2zm2 3h8v1H4V5zm0 3h6v1H4V8z" />
        </svg>
        <span className="font-medium text-sol-base0">{t("trace.chatCount", { count: chats.length })}</span>
      </button>
      {traceOpen && (
        <div className="px-2 pb-2">
          {chats.length > 0 ? (
            <>
              <WaterfallChart chats={waterfallChats} onClickChat={selectChat} />
              {showChatRows && (
                <div className="mt-2 pt-2 border-t border-sol-base02/60 space-y-0.5" data-testid="trace-context-links">
                  {orderedChats.map(({ chat, end }) => {
                    const title = chatDisplayTitle(chat.title) || chat.chat_id;
                    const timestamp = end === null ? null : { date: formatDate(new Date(end), language), time: formatTime(new Date(end), language, { seconds: true }) };
                    return (
                      <div
                        key={chat.chat_id}
                        onClick={() => selectChat(chat.chat_id)}
                        className="px-2 py-1.5 rounded hover:bg-sol-base02 transition-colors cursor-pointer"
                        title={[title, todoId ? `#${todoId}` : ""].filter(Boolean).join(" · ")}
                      >
                        <div className="flex flex-wrap items-center gap-1 mb-0.5">
                          <button
                            type="button"
                            onClick={(e) => { e.stopPropagation(); navigator.clipboard.writeText(chat.chat_id); }}
                            className={`gap-0.5 text-[11px] cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue ${CHAT_BADGE}`}
                            title={`${t("chat.copyChatId")}: ${chat.chat_id}`}
                            aria-label={`${t("chat.copyChatId")}: ${chat.chat_id}`}
                          >
                            <svg className="w-2.5 h-2.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
                            {chat.chat_id.slice(0, 8)}
                          </button>
                          {chat.role && <span className={`text-[11px] truncate ${topicBadgeClass(chat.role)}`}>{roleLabel(chat.role, language)}</span>}
                          {chat.skill && chat.skill !== chat.role && <span className="inline-flex items-center px-1 py-0.5 rounded font-mono font-medium shrink-0 text-[11px] bg-sol-base01/20 text-sol-base0">{chat.skill}</span>}
                          {chat.origin === "codex_desktop" && <span className="inline-flex items-center px-1 py-0.5 rounded font-mono font-medium shrink-0 text-[11px] bg-sol-cyan/20 text-sol-cyan">{t("trace.codexDesktop")}</span>}
                          {chat.read_only && <span className="inline-flex items-center px-1 py-0.5 rounded font-mono font-medium shrink-0 text-[11px] bg-sol-base01/20 text-sol-base0">{t("trace.readOnly")}</span>}
                          {onSelectChat && (
                            <button
                              type="button"
                              onClick={(e) => { e.stopPropagation(); selectChat(chat.chat_id); }}
                              className="ml-auto shrink-0 text-[11px] font-medium px-1.5 py-0.5 rounded cursor-pointer bg-sol-blue/20 text-sol-blue hover:bg-sol-blue/30 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue"
                              title={chatTitleFor(chat.chat_id)}
                              aria-label={chatTitleFor(chat.chat_id)}
                            >
                              {t("trace.openChat")}
                            </button>
                          )}
                          <button
                            type="button"
                            className={`${onSelectChat ? "" : "ml-auto "}shrink-0 text-[11px] font-mono px-1.5 py-0.5 rounded cursor-pointer bg-sol-base02 text-sol-base1 hover:text-sol-base0 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-blue`}
                            data-testid={`trace-context-${chat.chat_id}`}
                            data-chat-id={chat.chat_id}
                            title={t("trace.openContext")}
                            aria-label={`${t("trace.openContext")} ${chat.chat_id.slice(0, 8)}`}
                            onClick={(e) => { e.stopPropagation(); onOpenContext?.(chat.chat_id); }}
                          >
                            {t("trace.context")}
                          </button>
                        </div>
                        <div className="flex items-center gap-1.5">
                          <span className="flex-1 min-w-0 truncate text-xs text-sol-base0" title={title}>{title}</span>
                          {timestamp && <span className="text-[11px] text-sol-base1 shrink-0 text-right">{timestamp.date}<br/>{timestamp.time}</span>}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </>
          ) : (
            <p className="text-sol-base1 italic text-xs mt-1">{t("trace.noChats")}</p>
          )}
        </div>
      )}
    </div>
  );
}
