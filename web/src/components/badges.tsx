// Shared badge styles for trace_id, chat_id, and topic across the app
import { parseChatPrefix } from "../utils/chatPrefix";
import { DEFAULT_LANGUAGE, translate, type Language } from "../i18n";

// --- Topic → solarized color token ---
const TOPIC_SOL_COLOR: Record<string, string> = {
  manager:         "blue",
  leader:          "green",
  entry:           "cyan",
  dev:             "green",
  todo:            "yellow",
  hr:              "magenta",
  finance:         "orange",
  calendar:        "violet",
  git:             "yellow",
};
const DEFAULT_SOL_COLOR = "violet";

export function getTopicSolColor(topic: string): string {
  return TOPIC_SOL_COLOR[topic] || DEFAULT_SOL_COLOR;
}

// Static color maps — TailwindCSS needs complete class strings in source
const TOPIC_COLOR_MAP: Record<string, { bg: string; text: string }> = {
  blue:    { bg: "bg-sol-blue/20",    text: "text-sol-blue" },
  green:   { bg: "bg-sol-green/20",   text: "text-sol-green" },
  cyan:    { bg: "bg-sol-cyan/20",    text: "text-sol-cyan" },
  yellow:  { bg: "bg-sol-yellow/20",  text: "text-sol-yellow" },
  magenta: { bg: "bg-sol-magenta/20", text: "text-sol-magenta" },
  orange:  { bg: "bg-sol-orange/20",  text: "text-sol-orange" },
  violet:  { bg: "bg-sol-violet/20",  text: "text-sol-violet" },
  red:     { bg: "bg-sol-red/20",     text: "text-sol-red" },
};

const TOPIC_CHART_COLOR_MAP: Record<string, { bg: string; border: string; text: string; dot: string; bar: string }> = {
  blue:    { bg: "bg-sol-blue/10",    border: "border-sol-blue/30",    text: "text-sol-blue",    dot: "bg-sol-blue",    bar: "bg-sol-blue/60" },
  green:   { bg: "bg-sol-green/10",   border: "border-sol-green/30",   text: "text-sol-green",   dot: "bg-sol-green",   bar: "bg-sol-green/60" },
  cyan:    { bg: "bg-sol-cyan/10",    border: "border-sol-cyan/30",    text: "text-sol-cyan",    dot: "bg-sol-cyan",    bar: "bg-sol-cyan/60" },
  yellow:  { bg: "bg-sol-yellow/10",  border: "border-sol-yellow/30",  text: "text-sol-yellow",  dot: "bg-sol-yellow",  bar: "bg-sol-yellow/60" },
  magenta: { bg: "bg-sol-magenta/10", border: "border-sol-magenta/30", text: "text-sol-magenta", dot: "bg-sol-magenta", bar: "bg-sol-magenta/60" },
  orange:  { bg: "bg-sol-orange/10",  border: "border-sol-orange/30",  text: "text-sol-orange",  dot: "bg-sol-orange",  bar: "bg-sol-orange/60" },
  violet:  { bg: "bg-sol-violet/10",  border: "border-sol-violet/30",  text: "text-sol-violet",  dot: "bg-sol-violet",  bar: "bg-sol-violet/60" },
  red:     { bg: "bg-sol-red/10",     border: "border-sol-red/30",     text: "text-sol-red",     dot: "bg-sol-red",     bar: "bg-sol-red/60" },
};

const DEFAULT_TOPIC_COLOR = TOPIC_COLOR_MAP["violet"];
const DEFAULT_CHART_COLOR = TOPIC_CHART_COLOR_MAP["violet"];

export function getTopicColor(topic: string) {
  return TOPIC_COLOR_MAP[getTopicSolColor(topic)] || DEFAULT_TOPIC_COLOR;
}

// Extended color set for waterfall chart / trace views
export function getTopicChartColors(topic: string) {
  return TOPIC_CHART_COLOR_MAP[getTopicSolColor(topic)] || DEFAULT_CHART_COLOR;
}

// --- Badge base classes ---
const BADGE_BASE = "inline-flex items-center px-1.5 py-0.5 rounded font-mono font-medium shrink-0";

// trace_id: gray
export const TRACE_BADGE = `${BADGE_BASE} bg-sol-base02/50 text-sol-base1`;

// chat_id: blue
export const CHAT_BADGE = `${BADGE_BASE} bg-sol-blue/20 text-sol-blue`;

// routine: cyan (matches the chat list routine badge)
export const ROUTINE_BADGE = `${BADGE_BASE} bg-sol-cyan/20 text-sol-cyan`;

// topic: dynamic color from map
export function topicBadgeClass(topic: string) {
  const c = getTopicColor(topic);
  return `${BADGE_BASE} ${c.bg} ${c.text}`;
}

export function chatDisplayTitle(title?: string): string {
  return (title || "").replace(/^\[.*?\]\s*/, "");
}

/** Display only closed system roles, localized (contract v36). */
export function roleLabel(role: string, language: Language = DEFAULT_LANGUAGE): string {
  return role === "manager" || role === "leader" || role === "entry"
    ? translate(language, `role.${role}`, undefined, role)
    : "";
}

// --- Status badge (todo status) ---
const STATUS_COLOR: Record<string, string> = {
  active: "bg-sol-blue/20 text-sol-blue",
  awaiting: "bg-sol-cyan/20 text-sol-cyan",
  pending: "bg-sol-base02 text-sol-base01",
  completed: "bg-sol-green/20 text-sol-green",
};

export function statusBadgeClass(status: string): string {
  return STATUS_COLOR[status] || "bg-sol-base02 text-sol-base01";
}

/** Localized todo status label; an unknown token stays as-is (data, not copy). */
export function statusLabel(status: string, language: Language = DEFAULT_LANGUAGE): string {
  return translate(language, `status.${status}`, undefined, status);
}

// --- Priority color ---
const PRIORITY_COLOR: Record<string, string> = {
  high: "text-sol-red",
  medium: "text-sol-yellow",
  low: "text-sol-green",
};

export function priorityColorClass(priority: string): string {
  return PRIORITY_COLOR[priority] || "text-sol-base0";
}

/** Localized todo priority label; an unknown token stays as-is. */
export function priorityLabel(priority: string, language: Language = DEFAULT_LANGUAGE): string {
  return translate(language, `priority.${priority}`, undefined, priority);
}

// --- History action badge ---
const ACTION_COLOR: Record<string, string> = {
  created: "bg-sol-cyan/20 text-sol-cyan",
  completed: "bg-sol-green/20 text-sol-green",
  updated: "bg-sol-yellow/20 text-sol-yellow",
  awaiting: "bg-sol-cyan/20 text-sol-cyan",
  activated: "bg-sol-blue/20 text-sol-blue",
  resumed: "bg-sol-blue/20 text-sol-blue",
  deleted: "bg-sol-red/20 text-sol-red",
};

export function actionBadgeClass(action: string): string {
  return ACTION_COLOR[action] || "bg-sol-base02 text-sol-base0";
}

/** Localized history action label; an unknown token stays as-is. */
export function actionLabel(action: string, language: Language = DEFAULT_LANGUAGE): string {
  return translate(language, `action.${action}`, undefined, action);
}

// Strip a leading dispatch / trace / routine prefix from message content.
// Shares the message-chrome parsing rules: only a well-formed known-key prefix
// is removed, anything else stays as-is.
export function stripTracePrefix(content: string): string {
  return parseChatPrefix(content)?.cleanContent ?? content;
}
