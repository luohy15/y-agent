import { useMemo, useRef } from "react";
import { formatDate, formatTime, useI18n } from "../i18n";
import { getTopicChartColors } from "./badges";

export interface Segment {
  start_unix: number;
  end_unix: number;
}

export interface TraceChat {
  chat_id: string;
  title: string;
  topic: string;
  role?: string;
  skill?: string;
  backend?: string;
  bot_name?: string;
  origin?: string;
  read_only?: boolean;
  linked?: boolean;
  segments: Segment[];
  // Populated by GET /api/trace/share only. Authenticated GET /api/trace/chats
  // omits bodies; the chat module fetches them on click.
  messages?: unknown[];
}

export function lastSegmentEnd(segments: Segment[]): number | null {
  return segments.reduce<number | null>((latest, segment) => latest === null ? segment.end_unix : Math.max(latest, segment.end_unix), null);
}

export function getTopicColors(topic: string) {
  return getTopicChartColors(topic);
}

// Check if two timestamps fall on different calendar days
function spansMultipleDays(minTs: number, maxTs: number): boolean {
  const a = new Date(minTs);
  const b = new Date(maxTs);
  return a.getFullYear() !== b.getFullYear() || a.getMonth() !== b.getMonth() || a.getDate() !== b.getDate();
}

// Generate time axis ticks between min and max
function generateTicks(minTs: number, maxTs: number, maxTicks: number): number[] {
  const range = maxTs - minTs;
  if (range <= 0) return [minTs];

  // Pick interval: 5m, 10m, 15m, 30m, 1h, 2h, 4h
  const intervals = [5 * 60000, 10 * 60000, 15 * 60000, 30 * 60000, 60 * 60000, 2 * 60 * 60000, 4 * 60 * 60000];
  let interval = intervals[0];
  for (const iv of intervals) {
    if (range / iv <= maxTicks) { interval = iv; break; }
    interval = iv;
  }

  const first = Math.ceil(minTs / interval) * interval;
  const ticks: number[] = [];
  for (let t = first; t <= maxTs; t += interval) {
    ticks.push(t);
  }
  return ticks;
}

function skillKey(c: TraceChat): string {
  return (c.skill && c.skill.trim()) || (c.role && c.role.trim()) || "unknown";
}

interface SkillGroup {
  key: string;
  chats: TraceChat[];
  earliestStart: number;
  backend: string;
}

export default function WaterfallChart({ chats, onClickChat, modernStyle = false }: { chats: TraceChat[]; onClickChat?: (chatId: string) => void; modernStyle?: boolean }) {
  const { language } = useI18n();
  const st = (legacy: string, current: string) => (modernStyle ? current : legacy);
  const timelineRef = useRef<HTMLDivElement>(null);

  // Compute timeline bounds from all segments
  const { minTs, maxTs } = useMemo(() => {
    let min = Infinity, max = -Infinity;
    for (const c of chats) {
      for (const seg of c.segments) {
        if (seg.start_unix) min = Math.min(min, seg.start_unix);
        if (seg.end_unix) max = Math.max(max, seg.end_unix);
      }
    }
    if (!isFinite(min) || !isFinite(max)) return { minTs: 0, maxTs: 1 };
    const pad = Math.max((max - min) * 0.05, 60000); // 5% padding or at least 1 min
    return { minTs: min - pad, maxTs: max + pad };
  }, [chats]);

  // Group chats by skill (fallback topic → "unknown"), sorted by earliest segment start
  const groups: SkillGroup[] = useMemo(() => {
    const map = new Map<string, SkillGroup>();
    for (const c of chats) {
      const key = skillKey(c);
      let g = map.get(key);
      if (!g) {
        g = { key, chats: [], earliestStart: Infinity, backend: c.backend || "" };
        map.set(key, g);
      }
      g.chats.push(c);
      for (const seg of c.segments) {
        if (seg.start_unix && seg.start_unix < g.earliestStart) g.earliestStart = seg.start_unix;
      }
      if (c.backend && g.backend && c.backend !== g.backend) g.backend = "mixed";
      else if (c.backend && !g.backend) g.backend = c.backend;
    }
    const arr = Array.from(map.values());
    arr.sort((a, b) => a.earliestStart - b.earliestStart);
    return arr;
  }, [chats]);

  const ticks = useMemo(() => generateTicks(minTs, maxTs, modernStyle ? 5 : 10), [minTs, maxTs, modernStyle]);
  const range = maxTs - minTs || 1;
  const multiDay = useMemo(() => spansMultipleDays(minTs, maxTs), [minTs, maxTs]);
  // Axis labels: time only, plus the short date when the window spans days.
  const axisLabel = (ts: number, showDate: boolean) =>
    showDate ? `${formatDate(ts, language, { style: "short" })} ${formatTime(ts, language)}` : formatTime(ts, language);

  const LABEL_W = modernStyle ? 112 : 96; // px for skill label column
  const ROW_H = modernStyle ? "2.5rem" : "2.25rem";

  return (
    <div className="mt-2 relative">
      {/* Date label row (single day) or integrated date+time axis */}
      <div className="flex">
        <div style={{ width: LABEL_W }} className="shrink-0" />
        {!multiDay && (
          <div className="flex-1 relative h-4">
            <span className={st("text-[0.55rem] text-sol-base01 font-mono", "text-xs text-sol-base1 font-mono")}>
              {formatDate(minTs, language)}
            </span>
          </div>
        )}
      </div>
      {/* Time axis */}
      <div className="flex">
        <div style={{ width: LABEL_W }} className="shrink-0" />
        <div className={`flex-1 relative ${multiDay ? "h-7" : "h-5"} border-b border-sol-base02`}>
          {/* Full ticks — hidden on small screens */}
          {ticks.map((t) => {
            const pct = ((t - minTs) / range) * 100;
            return (
              <div
                key={t}
                className={st("absolute text-[0.55rem] text-sol-base01 font-mono -translate-x-1/2 hidden sm:block", "absolute text-xs text-sol-base1 font-mono -translate-x-1/2 hidden sm:block")}
                style={{ left: `${pct}%` }}
              >
                {axisLabel(t, multiDay)}
              </div>
            );
          })}
          {/* Mobile: start & end only */}
          <div className={st("sm:hidden absolute left-0 text-[0.55rem] text-sol-base01 font-mono", "sm:hidden absolute left-0 text-xs text-sol-base1 font-mono")}>
            {axisLabel(minTs, multiDay)}
          </div>
          <div className={st("sm:hidden absolute right-0 text-[0.55rem] text-sol-base01 font-mono", "sm:hidden absolute right-0 text-xs text-sol-base1 font-mono")}>
            {axisLabel(maxTs, multiDay)}
          </div>
        </div>
      </div>

      {/* Skill rows — one row per skill, all member sessions' bars share the row */}
      <div className="flex">
        {/* Labels column */}
        <div style={{ width: LABEL_W }} className="shrink-0">
          {groups.map((g) => {
            const colors = getTopicColors(g.key);
            const firstChatId = g.chats[0].chat_id;
            return (
              <div
                key={g.key}
                className="flex flex-col justify-center px-2 cursor-pointer hover:bg-sol-base02/50 rounded"
                style={{ height: ROW_H }}
                onClick={() => onClickChat?.(firstChatId)}
                title={g.chats.map((c) => `${c.title || c.chat_id} (#${c.chat_id.slice(-6)})`).join("\n")}
              >
                <div className="flex items-center gap-1">
                  <div className={`w-1.5 h-1.5 rounded-full shrink-0 ${colors.dot}`} />
                  <span className={modernStyle ? "text-xs font-semibold truncate text-sol-base1" : `text-[0.65rem] font-semibold truncate ${colors.text}`}>{g.key}</span>
                  {g.chats.length > 1 && (
                    <span className={st("text-[0.55rem] text-sol-base01 font-mono", "text-xs text-sol-base1 font-mono")}>({g.chats.length})</span>
                  )}
                </div>
                {g.backend && (
                  <span className={st("text-[0.55rem] text-sol-base01 font-mono truncate pl-2.5", "text-xs text-sol-base1 font-mono truncate pl-2.5")}>
                    {g.backend}
                  </span>
                )}
              </div>
            );
          })}
        </div>

        {/* Timeline area */}
        <div
          ref={timelineRef}
          className="flex-1 relative"
        >
          {/* Per-skill rows */}
          {groups.map((g) => {
            const colors = getTopicColors(g.key);
            return (
              <div key={g.key} className="relative" style={{ height: ROW_H }}>
                {/* Grid lines */}
                {ticks.map((t) => {
                  const pct = ((t - minTs) / range) * 100;
                  return (
                    <div
                      key={`${g.key}-tick-${t}`}
                      className="absolute top-0 bottom-0 border-l border-sol-base02/30"
                      style={{ left: `${pct}%` }}
                    />
                  );
                })}
                {/* Bars from each member session, retaining source chat_id for click + tooltip */}
                {g.chats.flatMap((c) =>
                  c.segments.map((seg, i) => {
                    const left = ((seg.start_unix - minTs) / range) * 100;
                    const width = Math.max(((seg.end_unix - seg.start_unix) / range) * 100, 0.5);
                    return (
                      <div
                        key={`${c.chat_id}-${i}`}
                        className={`absolute top-1/2 -translate-y-1/2 h-4 rounded cursor-pointer ${colors.bar}`}
                        style={{ left: `${left}%`, width: `${width}%` }}
                        title={`${c.title || c.chat_id} (#${c.chat_id.slice(-6)})\n${axisLabel(seg.start_unix, multiDay)} → ${axisLabel(seg.end_unix, multiDay)}`}
                        onClick={() => onClickChat?.(c.chat_id)}
                      />
                    );
                  })
                )}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
