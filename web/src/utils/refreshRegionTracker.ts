/**
 * Deterministic Ctrl+R refresh region tracking (todo 5158).
 *
 * The target region follows explicit pointer presses and keyboard-driven focus
 * changes only. A pointer press records the pressed region; focus changes are
 * recorded only while a focus-navigation keydown (Tab, arrows, Home/End,
 * PageUp/PageDown) is being processed, so asynchronous focus such as a centre
 * composer autofocus after a sidebar click can never steal the target. Other
 * keys (including Ctrl+R itself) do not alter the state.
 */
export const REFRESH_REGIONS = ["left-sidebar", "right-sidebar", "chat", "center-tab"] as const;
export type RefreshRegion = typeof REFRESH_REGIONS[number];

export function isRefreshRegion(value: string | undefined): value is RefreshRegion {
  return value === "left-sidebar" || value === "right-sidebar" || value === "chat" || value === "center-tab";
}

export interface RefreshRegionState {
  region: RefreshRegion | null;
  keyboardFocusPending: boolean;
}

export type RefreshRegionEvent =
  | { type: "initial"; targetRegion: RefreshRegion | null }
  | { type: "pointerdown"; targetRegion: RefreshRegion | null }
  | { type: "focusin"; targetRegion: RefreshRegion | null }
  | { type: "keydown"; key: string }
  | { type: "keyboard-window-end" };

const FOCUS_NAVIGATION_KEYS = new Set([
  "Tab",
  "ArrowUp",
  "ArrowDown",
  "ArrowLeft",
  "ArrowRight",
  "Home",
  "End",
  "PageUp",
  "PageDown",
]);

export function isRefreshFocusNavigationKey(key: string): boolean {
  return FOCUS_NAVIGATION_KEYS.has(key);
}

export function initialRefreshRegionState(): RefreshRegionState {
  return { region: null, keyboardFocusPending: false };
}

export function reduceRefreshRegion(state: RefreshRegionState, event: RefreshRegionEvent): RefreshRegionState {
  switch (event.type) {
    case "initial":
      return { region: event.targetRegion, keyboardFocusPending: false };
    case "pointerdown":
      return { region: event.targetRegion, keyboardFocusPending: false };
    case "keydown":
      return isRefreshFocusNavigationKey(event.key)
        ? { region: state.region, keyboardFocusPending: true }
        : state;
    case "focusin":
      return state.keyboardFocusPending
        ? { region: event.targetRegion, keyboardFocusPending: false }
        : state;
    case "keyboard-window-end":
      return state.keyboardFocusPending
        ? { region: state.region, keyboardFocusPending: false }
        : state;
  }
}
