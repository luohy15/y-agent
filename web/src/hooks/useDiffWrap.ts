import { useSyncExternalStore } from "react";
import { getDiffWrap, setDiffWrap, subscribeDiffWrap } from "../utils/diffPreferences";

export interface DiffWrapController {
  wrap: boolean;
  setWrap: (wrap: boolean) => void;
}

/** The `y.diff.wrap` preference: the settings toggle and every open diff share it. */
export function useDiffWrap(): DiffWrapController {
  const wrap = useSyncExternalStore(subscribeDiffWrap, getDiffWrap);
  return { wrap, setWrap: setDiffWrap };
}
