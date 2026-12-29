/** Shared state of host shortcuts that depend on the current workspace layout
 * (todo 5187). The App updates it as chat/file mode and open tabs change, and
 * the in-app HTML preview forwards it to its sandboxed iframe so the keyboard
 * bridge only intercepts Ctrl+1-9 when the host actually consumes them. */
export interface PreviewShortcutState {
  numberTabs: boolean;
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
