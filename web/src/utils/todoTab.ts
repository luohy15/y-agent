// Per-todo record tabs in the host workspace (todo 4816).
// One tab per todo, keyed `todo:<id>`: the id is the stable row identity the
// Todo module detail fetches, and the label/tooltip is `#<id>` (no title
// metadata table this round). The prefix keeps these tabs out of the ordinary
// file-path namespace (the same reason `ui:`, `link:` and `diff:` carry one);
// a numeric per-user id or a globally unique hex id both fit the id pattern.
export const TODO_TAB_PREFIX = "todo:";

const TODO_ID_RE = /^[A-Za-z0-9_-]{1,64}$/;

export function todoTabKey(todoId: string): string {
  return `${TODO_TAB_PREFIX}${todoId.trim()}`;
}

/** The todo id behind a `todo:<id>` tab key, or null for any other key. */
export function parseTodoTab(key: string): string | null {
  if (!key.startsWith(TODO_TAB_PREFIX)) return null;
  const id = key.slice(TODO_TAB_PREFIX.length).trim();
  return TODO_ID_RE.test(id) ? id : null;
}

/** Tab label: the todo id with its `#` marker. */
export function todoTabLabel(todoId: string): string {
  return `#${todoId}`;
}

/** Full tab tooltip; identical to the label because no title is persisted. */
export function todoTabTitle(todoId: string): string {
  return todoTabLabel(todoId);
}
