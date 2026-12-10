// Diff viewer display preferences (todo 4696).
// Wrapping is browser-local, like the microphone choice: the key is absent by
// default (wrap on) and only the literal "false" turns it off. No API call and
// no cross-device sync.

export const DIFF_WRAP_KEY = "y.diff.wrap";
/** Tab column width. 4 cells is the mainstream editor default. */
export const DIFF_TAB_SIZE = 4;

const DIFF_THEME = "solarized-dark";

type ReadStorage = {
  getItem(key: string): string | null;
};

type WriteStorage = {
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
};

export function readDiffWrap(storage: ReadStorage): boolean {
  try {
    return storage.getItem(DIFF_WRAP_KEY) !== "false";
  } catch {
    return true;
  }
}

export function writeDiffWrap(storage: WriteStorage, wrap: boolean): void {
  try {
    // The default is wrap, so "on" clears the key instead of storing a second state.
    if (wrap) storage.removeItem(DIFF_WRAP_KEY);
    else storage.setItem(DIFF_WRAP_KEY, "false");
  } catch {
    // private mode: keep the in-memory value only
  }
}

/**
 * Split view keeps both sides on the same grid row track, so a long line wraps
 * on both sides and the pair stays aligned without measuring heights.
 */
export function diffViewerOptions(wrap: boolean) {
  return {
    theme: DIFF_THEME,
    diffStyle: "split" as const,
    overflow: wrap ? ("wrap" as const) : ("scroll" as const),
  };
}

// One in-memory value shared by every open diff and the settings toggle. The
// localStorage read is cached so the subscription snapshot stays stable.
const listeners = new Set<() => void>();
let current: boolean | null = null;

export function getDiffWrap(): boolean {
  if (current === null) current = readDiffWrap(window.localStorage);
  return current;
}

export function setDiffWrap(wrap: boolean): void {
  if (wrap === getDiffWrap()) return;
  current = wrap;
  writeDiffWrap(window.localStorage, wrap);
  for (const listener of listeners) listener();
}

export function subscribeDiffWrap(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
