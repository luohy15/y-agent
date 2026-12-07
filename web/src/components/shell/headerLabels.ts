/**
 * Labels for the node and bot slots of the host desktop header meta line.
 *
 * Both slots are controls (the node picker and the bot switch), not passive
 * badges, so a default value must not simply disappear: the caller keeps the
 * control and renders it caret-only. These helpers only decide whether a value
 * is the default; `null` means "default".
 */

/** Wire/storage names that mean the default execution node. */
const DEFAULT_NODE_NAMES = new Set(["default", "ec2"]);

function trimmed(value: string | null | undefined): string {
  return typeof value === "string" ? value.trim() : "";
}

/**
 * Node / VM: unset, blank, the literal `default` and the legacy `ec2` value all
 * mean the default node (the same judgement the chat module's node badge uses).
 */
export function headerNodeLabel(value: string | null | undefined): string | null {
  const name = trimmed(value);
  if (!name || DEFAULT_NODE_NAMES.has(name)) return null;
  return name;
}

/**
 * Bot: unset, blank and the literal `default` mean "no explicit pick". Never
 * compare against the worker default bot (`deepseek`): an explicit pick of it
 * is a real choice and must stay visible.
 */
export function headerBotLabel(value: string | null | undefined): string | null {
  const name = trimmed(value);
  if (!name || name === "default") return null;
  return value ?? name;
}
