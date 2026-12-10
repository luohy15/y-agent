// Host-internal markdown reader layout signal (todo 4635).
//
// The desktop "Maximize center" toggle hides both side panes, which used to
// hand the file/entity markdown detail the whole window ("通栏"). Expanded
// reads as a rendered document instead: a centred, bounded reading column plus
// a wider right TOC that follows the reading position. The state used to be
// host-only layout (same context pattern as `detailContext.ts`); the chat module
// now reads the same signal through the `@y/host` browser contract (v39, todo
// 4689), so its expanded footer / empty composer can bound themselves to the
// same `--y-reading-column` measure. No provider (public /t/, /n/, sidebar
// mounts) reads as `expanded: false`, which keeps the pre-existing compact view.
import { createContext, createElement, useContext, type ReactNode } from "react";

export interface ReaderLayout {
  expanded: boolean;
}

const ReaderLayoutContext = createContext<boolean>(false);

export function ReaderLayoutProvider({ expanded, children }: { expanded: boolean; children: ReactNode }) {
  return createElement(ReaderLayoutContext.Provider, { value: expanded }, children);
}

export function useReaderLayout(): ReaderLayout {
  return { expanded: useContext(ReaderLayoutContext) };
}
