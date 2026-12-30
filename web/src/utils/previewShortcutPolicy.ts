/** Shared state of host shortcuts that depend on the current workspace layout
 * (todo 5187). The App updates it as chat/file mode and open tabs change, and
 * the in-app HTML preview forwards it to its sandboxed iframe so the keyboard
 * bridge only intercepts Ctrl+1-9 when the host actually consumes them. */
export interface PreviewShortcutState {
  numberTabs: boolean;
}

/** Keyboard event fields consumed by the File preview/edit toggle shortcut
 * policy (todo 5219). */
export type PreviewShortcutEvent = Pick<
  KeyboardEvent,
  "code" | "metaKey" | "ctrlKey" | "shiftKey" | "altKey" | "repeat" | "isComposing" | "defaultPrevented"
>;

/** Apple platforms use Cmd+Shift+V, others Ctrl+Shift+V; modifiers must not be
 * mixed and key repeat, IME composition and already-handled events are ignored
 * (todo 5219). */
export function isFilePreviewToggleShortcut(event: PreviewShortcutEvent, apple: boolean): boolean {
  if (event.code !== "KeyV" || !event.shiftKey || event.altKey) return false;
  if (event.repeat || event.isComposing || event.defaultPrevented) return false;
  return apple
    ? event.metaKey && !event.ctrlKey
    : event.ctrlKey && !event.metaKey;
}

/** Extensions the File preview/edit toggle applies to (todo 5219); shared with
 * the File module so the host never swallows the shortcut for other files. */
export function isFilePreviewToggleablePath(path: string): boolean {
  return /\.(md|csv|html|htm)$/i.test(path);
}

let state: PreviewShortcutState = { numberTabs: false };
const listeners = new Set<(state: PreviewShortcutState) => void>();

export function getPreviewShortcutState(): PreviewShortcutState {
  return state;
}

export function setPreviewShortcutState(next: PreviewShortcutState): void {
  if (next.numberTabs === state.numberTabs) return;
  state = { numberTabs: next.numberTabs };
  listeners.forEach((listener) => listener(state));
}

export function subscribePreviewShortcutState(listener: (state: PreviewShortcutState) => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
