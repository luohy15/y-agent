// Host-internal markdown reader layout signal (todo 4635).
//
// The desktop "Maximize center" toggle hides both side panes, which used to
// hand the file/entity markdown detail the whole window ("通栏"). Expanded
// reads as a rendered document instead: a centred, bounded reading column plus
// a wider right TOC that follows the reading position. The state is host-only
// layout, so it travels through a host-internal context (same pattern as
// `detailContext.ts`); a module's `MarkdownBodyPreview` is the host instance
// resolved through `globalThis.__Y_HOST__`, so no browser-contract bump and no
// module change is needed. No provider (public /t/, /n/, sidebar mounts) reads
// as `expanded: false`, which keeps the pre-existing compact view.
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
