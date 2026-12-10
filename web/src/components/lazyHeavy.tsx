import { lazy, Suspense, type ComponentProps, type ComponentType } from "react";
import type { PatchDiffProps } from "@pierre/diffs/react";
import type ArtifactView from "./ArtifactView";
import type CodeEditor from "./CodeEditor";
import type DiffViewer from "./DiffViewer";
import type HtmlPreview from "./HtmlPreview";
import type ImageLightbox from "./ImageLightbox";
import type TraceView from "./TraceView";

const LazyArtifactViewInner = lazy(() => import("./ArtifactView"));
const LazyCodeEditorInner = lazy(() => import("./CodeEditor"));
const LazyDiffViewerInner = lazy(() => import("./DiffViewer"));
const LazyHtmlPreviewInner = lazy(() => import("./HtmlPreview"));
const LazyImageLightboxInner = lazy(() => import("./ImageLightbox"));
const LazyPatchDiffInner = lazy(() =>
  import("@pierre/diffs/react").then((m) => ({
    default: m.PatchDiff as ComponentType<PatchDiffProps<any>>,
  })),
);
const LazyTraceViewInner = lazy(() => import("./TraceView"));

const paneFallback = <div className="p-3 text-xs text-sol-base01 italic">Loading…</div>;

export const ARTIFACT_VIEW_PENDING_ATTR = "data-artifact-view-pending";

export function LazyArtifactView(props: ComponentProps<typeof ArtifactView>) {
  return (
    <Suspense fallback={<div {...{ [ARTIFACT_VIEW_PENDING_ATTR]: "" }} />}>
      <LazyArtifactViewInner {...props} />
    </Suspense>
  );
}

export function LazyCodeEditor(props: ComponentProps<typeof CodeEditor>) {
  return (
    <Suspense fallback={paneFallback}>
      <LazyCodeEditorInner {...props} />
    </Suspense>
  );
}

export function LazyDiffViewer(props: ComponentProps<typeof DiffViewer>) {
  return (
    <Suspense fallback={paneFallback}>
      <LazyDiffViewerInner {...props} />
    </Suspense>
  );
}

export function LazyHtmlPreview(props: ComponentProps<typeof HtmlPreview>) {
  return (
    <Suspense fallback={paneFallback}>
      <LazyHtmlPreviewInner {...props} />
    </Suspense>
  );
}

export function LazyImageLightbox(props: ComponentProps<typeof ImageLightbox>) {
  // Short-circuit while closed so the lightbox + zoom library chunk never
  // fetches until the user opens an image.
  if (props.index < 0) return null;
  return (
    <Suspense fallback={null}>
      <LazyImageLightboxInner {...props} />
    </Suspense>
  );
}

export function LazyPatchDiff<LAnnotation = undefined>(props: PatchDiffProps<LAnnotation>) {
  return (
    <Suspense fallback={null}>
      <LazyPatchDiffInner {...(props as PatchDiffProps<any>)} />
    </Suspense>
  );
}

export function LazyTraceView(props: ComponentProps<typeof TraceView>) {
  return (
    <Suspense fallback={paneFallback}>
      <LazyTraceViewInner {...props} />
    </Suspense>
  );
}
