import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useLayoutEffect,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { API, authFetch, getToken } from "../api";
import { runHostCommand } from "../host/commands";
import { chatImageLoadPath } from "../utils/entityLinks";
import { LazyImageLightbox as ImageLightbox } from "./lazyHeavy";

export const CHAT_IMAGE_PENDING_ATTR = "data-chat-image-pending";
const CHAT_INLINE_IMAGE_ATTR = "data-chat-inline-image";

export type ChatImageScopeMode = "visible" | "export";

export interface ChatImageProps {
  src?: string;
  alt?: string;
  width?: string | number;
  height?: string | number;
  className?: string;
  title?: string;
}

type Source =
  | { kind: "remote"; url: string }
  | { kind: "local"; path: string }
  | { kind: "unsupported"; path: string };

type EntryStatus = "idle" | "loading" | "ready" | "failed" | "unavailable";

interface Entry {
  key: string;
  source: Source;
  status: EntryStatus;
  displayUrl?: string;
  ownedBlob?: string;
  abort?: AbortController;
  rawQueued?: boolean;
  rawStarted?: boolean;
  size?: ImageSize | null;
  sizeKnown?: boolean;
  sizeRequested?: boolean;
}

interface Controller {
  mode: ChatImageScopeMode;
  allowLocal: () => boolean;
  get: (key: string) => Entry | undefined;
  ensure: (raw: string, kind: "attachment" | "markdown") => Entry | null;
  admit: (key: string) => void;
  registerSlot: (el: Element | null, key: string | null) => void;
  onImageError: (key: string) => void;
}

const RAW_CONCURRENCY = 4;
const IMAGE_SIZE_BATCH_LIMIT = 100;
const IMAGE_SIZE_TIMEOUT_MS = 3000;

type ImageSize = [number, number];

const imageSizeCache = new Map<string, ImageSize | null>();

const ChatImageContext = createContext<Controller | null>(null);
const ChatImageVersionContext = createContext(0);

export function parseChatImageSource(path: string, kind: "attachment" | "markdown"): Source | null {
  if (!path) return null;
  if (kind === "markdown") {
    const loadPath = chatImageLoadPath(path);
    if (loadPath) return { kind: "local", path: loadPath };
    return { kind: "remote", url: path };
  }
  if (/^https?:\/\//i.test(path)) return { kind: "remote", url: path };
  if (path.startsWith("s3://")) return { kind: "unsupported", path };
  return { kind: "local", path };
}

export function chatImageSourceKey(source: Source): string {
  if (source.kind === "remote") return `remote:${source.url}`;
  if (source.kind === "local") return `local:${source.path}`;
  return `unsupported:${source.path}`;
}

export function isPositiveIntersection(
  entry: Pick<IntersectionObserverEntry, "isIntersecting" | "intersectionRect">,
): boolean {
  return entry.isIntersecting && entry.intersectionRect.width > 0 && entry.intersectionRect.height > 0;
}

const IMAGE_FRAME_CLASSES = "block w-fit max-h-64 max-w-full";
const IMAGE_MEDIA_CLASSES = "max-h-64 max-w-full object-contain";
const CHAT_IMAGE_MEDIA_CLASSES = `block ${IMAGE_MEDIA_CLASSES} rounded border border-sol-base02`;

function chatImageMediaClass(className?: string): string {
  return className ? `${className} ${IMAGE_MEDIA_CLASSES}` : `block ${IMAGE_MEDIA_CLASSES}`;
}

function normalizeImageSize(value: unknown): ImageSize | null {
  if (!Array.isArray(value) || value.length !== 2) return null;
  const [width, height] = value;
  if (
    typeof width !== "number"
    || typeof height !== "number"
    || !Number.isFinite(width)
    || !Number.isFinite(height)
    || width <= 0
    || height <= 0
  ) {
    return null;
  }
  return [width, height];
}

async function requestImageSizes(paths: string[]): Promise<Map<string, ImageSize | null> | null> {
  if (!paths.length) return new Map();
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), IMAGE_SIZE_TIMEOUT_MS);
  try {
    const response = await authFetch(`${API}/api/module/file/image-sizes`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths }),
      signal: controller.signal,
    });
    if (!response.ok) return null;
    const data = await response.json();
    const sizes = data && typeof data === "object"
      ? (data as { sizes?: Record<string, unknown> }).sizes
      : undefined;
    if (!sizes || typeof sizes !== "object") return null;
    const result = new Map<string, ImageSize | null>();
    for (const path of paths) {
      result.set(path, normalizeImageSize((sizes as Record<string, unknown>)[path]));
    }
    return result;
  } catch {
    return null;
  } finally {
    window.clearTimeout(timer);
  }
}

function imagePlaceholderUrl(size: ImageSize): string {
  const [width, height] = size;
  const svg = `<svg xmlns='http://www.w3.org/2000/svg' width='${width}' height='${height}' viewBox='0 0 ${width} ${height}'><rect width='100%' height='100%' fill='#334155'/></svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

function decodeImageUrl(url: string): Promise<void> {
  if (typeof Image !== "function") return Promise.resolve();
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => {
      if (typeof image.decode === "function") {
        image.decode().then(() => resolve(), () => resolve());
      } else {
        resolve();
      }
    };
    image.onerror = () => reject(new Error("image load failed"));
    image.src = url;
  });
}

function placeholderStyle(width?: string | number, height?: string | number): React.CSSProperties {
  return {
    width: width ?? 96,
    height: height ?? 96,
  };
}

function ImageFrame({
  slotRef,
  pending,
  inlineImage,
  className,
  children,
}: {
  slotRef?: (el: Element | null) => void;
  pending?: boolean;
  inlineImage?: boolean;
  className?: string;
  children?: ReactNode;
}) {
  return (
    <span
      ref={slotRef}
      className={`${IMAGE_FRAME_CLASSES} ${className ?? ""}`.trim()}
      {...(pending ? { [CHAT_IMAGE_PENDING_ATTR]: "" } : {})}
      {...(inlineImage ? { [CHAT_INLINE_IMAGE_ATTR]: "" } : {})}
    >
      {children}
    </span>
  );
}

function SlotPlaceholder({
  slotRef,
  width,
  height,
  pending,
  className,
  mediaClassName,
  size,
  inlineImage,
}: {
  slotRef: (el: Element | null) => void;
  width?: string | number;
  height?: string | number;
  pending: boolean;
  className?: string;
  mediaClassName?: string;
  size?: ImageSize | null;
  inlineImage?: boolean;
}) {
  return (
    <ImageFrame slotRef={slotRef} pending={pending} inlineImage={inlineImage}>
      {size ? (
        <img
          src={imagePlaceholderUrl(size)}
          alt=""
          width={width}
          height={height}
          className={mediaClassName || `block ${IMAGE_MEDIA_CLASSES}`}
          draggable={false}
        />
      ) : (
        <span
          className={`block ${className || "h-24 w-24 rounded border border-sol-base02 bg-sol-base02"}`}
          style={placeholderStyle(width, height)}
        />
      )}
    </ImageFrame>
  );
}

function useSlot(controller: Controller | null, key: string | null) {
  const lastEl = useRef<Element | null>(null);
  return useCallback((el: Element | null) => {
    if (lastEl.current && lastEl.current !== el) controller?.registerSlot(lastEl.current, null);
    lastEl.current = el;
    controller?.registerSlot(el, key);
  }, [controller, key]);
}

export function ChatImageScope({
  scopeId,
  root = null,
  rootRef,
  mode = "visible",
  allowLocalAttachments,
  onSizesSettled,
  children,
}: {
  scopeId: string;
  root?: HTMLElement | null;
  rootRef?: RefObject<HTMLElement | null>;
  mode?: ChatImageScopeMode;
  // Omitted preserves the legacy token gate. false denies local files even
  // when a token is present (public share / public trace).
  allowLocalAttachments?: boolean;
  onSizesSettled?: () => void;
  children?: ReactNode;
}) {
  const storeRef = useRef(new Map<string, Entry>());
  const slotsRef = useRef(new Map<Element, string>());
  const observerRef = useRef<IntersectionObserver | null>(null);
  const allowLocalRef = useRef(allowLocalAttachments !== false);
  const [resolvedRoot, setResolvedRoot] = useState<HTMLElement | null>(root);
  const [version, setVersion] = useState(0);
  const bump = useCallback(() => setVersion((value) => value + 1), []);
  const rawQueueRef = useRef<Entry[]>([]);
  const rawActiveRef = useRef(0);
  const pumpRawRef = useRef<() => void>(() => {});
  const aliveRef = useRef(true);
  const sizeSettledRef = useRef(false);
  const onSizesSettledRef = useRef(onSizesSettled);
  onSizesSettledRef.current = onSizesSettled;

  useEffect(() => {
    const node = root ?? rootRef?.current ?? null;
    setResolvedRoot((prev) => (prev === node ? prev : node));
  }, [root, rootRef, scopeId]);

  const clearQueues = useCallback(() => {
    for (const entry of rawQueueRef.current) entry.rawQueued = false;
    rawQueueRef.current = [];
  }, []);

  const teardown = useCallback(() => {
    observerRef.current?.disconnect();
    observerRef.current = null;
    clearQueues();
    for (const entry of storeRef.current.values()) {
      entry.abort?.abort();
      entry.abort = undefined;
      if (entry.ownedBlob) URL.revokeObjectURL(entry.ownedBlob);
    }
    storeRef.current = new Map();
    slotsRef.current = new Map();
  }, [clearQueues]);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
      teardown();
    };
  }, [scopeId, teardown]);

  useEffect(() => {
    const next = allowLocalAttachments !== false;
    if (allowLocalRef.current === next) return;
    allowLocalRef.current = next;
    clearQueues();
    for (const entry of storeRef.current.values()) {
      if (entry.source.kind === "remote") continue;
      entry.abort?.abort();
      entry.abort = undefined;
      if (entry.ownedBlob) URL.revokeObjectURL(entry.ownedBlob);
      entry.ownedBlob = undefined;
      entry.displayUrl = undefined;
      entry.rawQueued = false;
      entry.rawStarted = false;
      entry.status = next && entry.source.kind === "local" ? "idle" : "unavailable";
    }
    bump();
  }, [allowLocalAttachments, bump, clearQueues]);

  const queueRaw = useCallback((entry: Entry) => {
    if (entry.rawQueued || entry.rawStarted) return;
    if (storeRef.current.get(entry.key) !== entry || entry.status !== "loading" || !allowLocalRef.current) return;
    if (entry.source.kind !== "local") return;
    entry.rawQueued = true;
    rawQueueRef.current.push(entry);
    pumpRawRef.current();
  }, []);

  const pumpRaw = useCallback(() => {
    while (rawActiveRef.current < RAW_CONCURRENCY && rawQueueRef.current.length > 0) {
      const entry = rawQueueRef.current.shift();
      if (!entry) break;
      entry.rawQueued = false;
      if (storeRef.current.get(entry.key) !== entry || entry.status !== "loading" || !allowLocalRef.current) continue;
      if (entry.source.kind !== "local") continue;
      entry.rawStarted = true;
      rawActiveRef.current += 1;
      const abort = new AbortController();
      entry.abort = abort;
      const path = entry.source.path;
      const key = entry.key;
      void (async () => {
        let url: string | null = null;
        try {
          const response = await authFetch(
            `${API}/api/module/file/raw?path=${encodeURIComponent(path)}`,
            { signal: abort.signal },
          );
          if (!response.ok) throw new Error("failed to load image");
          const blob = await response.blob();
          if (abort.signal.aborted) return;
          url = URL.createObjectURL(blob);
          await decodeImageUrl(url);
          if (abort.signal.aborted || storeRef.current.get(key) !== entry) {
            URL.revokeObjectURL(url);
            return;
          }
          if (entry.ownedBlob) URL.revokeObjectURL(entry.ownedBlob);
          entry.displayUrl = url;
          entry.ownedBlob = url;
          url = null;
          entry.status = "ready";
          entry.abort = undefined;
          bump();
        } catch {
          if (url) URL.revokeObjectURL(url);
          if (abort.signal.aborted || storeRef.current.get(key) !== entry) return;
          entry.status = "failed";
          entry.abort = undefined;
          bump();
        } finally {
          entry.rawStarted = false;
          rawActiveRef.current -= 1;
          pumpRawRef.current();
        }
      })();
    }
  }, [bump]);
  pumpRawRef.current = pumpRaw;

  const admit = useCallback((key: string) => {
    const entry = storeRef.current.get(key);
    if (!entry || entry.status !== "idle") return;
    if (entry.source.kind === "unsupported") {
      entry.status = "unavailable";
      bump();
      return;
    }
    if (entry.source.kind === "remote") {
      entry.status = "loading";
      bump();
      const key = entry.key;
      const url = entry.source.url;
      void decodeImageUrl(url).then(
        () => {
          if (storeRef.current.get(key) !== entry || entry.status !== "loading") return;
          entry.displayUrl = url;
          entry.status = "ready";
          bump();
        },
        () => {
          if (storeRef.current.get(key) !== entry || entry.status !== "loading") return;
          entry.status = "failed";
          bump();
        },
      );
      return;
    }
    if (!allowLocalRef.current || !getToken()) {
      entry.status = "unavailable";
      bump();
      return;
    }
    entry.status = "loading";
    entry.abort = undefined;
    entry.rawQueued = false;
    entry.rawStarted = false;
    queueRaw(entry);
    bump();
  }, [bump, queueRaw]);

  const onImageError = useCallback((key: string) => {
    const entry = storeRef.current.get(key);
    if (!entry || entry.status !== "ready" || entry.source.kind !== "local") return;
    entry.status = "failed";
    entry.displayUrl = undefined;
    bump();
  }, [bump]);

  const observeIdle = useCallback(() => {
    const observer = observerRef.current;
    if (!observer) return;
    for (const [el, key] of slotsRef.current) {
      const entry = storeRef.current.get(key);
      if (!entry || entry.status !== "idle") observer.unobserve(el);
      else observer.observe(el);
    }
  }, []);

  useEffect(() => {
    if (mode === "export") {
      observerRef.current?.disconnect();
      observerRef.current = null;
      for (const entry of storeRef.current.values()) {
        if (entry.status === "idle") admit(entry.key);
      }
      return undefined;
    }
    const node = resolvedRoot;
    if (!node) return undefined;
    const syncObserver = () => {
      if (node.clientWidth <= 0 || node.clientHeight <= 0) {
        observerRef.current?.disconnect();
        observerRef.current = null;
        return;
      }
      if (observerRef.current) {
        observeIdle();
        return;
      }
      const observer = new IntersectionObserver(
        (entries) => {
          for (const item of entries) {
            if (!isPositiveIntersection(item)) continue;
            const key = slotsRef.current.get(item.target);
            if (!key) continue;
            admit(key);
            observer.unobserve(item.target);
          }
        },
        { root: node, rootMargin: "0px", threshold: 0 },
      );
      observerRef.current = observer;
      observeIdle();
    };
    syncObserver();
    const resize = typeof ResizeObserver === "function" ? new ResizeObserver(syncObserver) : null;
    resize?.observe(node);
    return () => {
      resize?.disconnect();
      observerRef.current?.disconnect();
      observerRef.current = null;
    };
  }, [admit, mode, observeIdle, resolvedRoot, scopeId]);

  const ensure = useCallback((raw: string, kind: "attachment" | "markdown"): Entry | null => {
    const source = parseChatImageSource(raw, kind);
    if (!source) return null;
    const key = chatImageSourceKey(source);
    const existing = storeRef.current.get(key);
    if (existing) return existing;
    const entry: Entry = { key, source, status: "idle" };
    if (source.kind === "local" && imageSizeCache.has(source.path)) {
      entry.size = imageSizeCache.get(source.path) ?? null;
      entry.sizeKnown = true;
    }
    storeRef.current.set(key, entry);
    return entry;
  }, []);

  const settleIfReady = useCallback(() => {
    for (const entry of storeRef.current.values()) {
      if (entry.source.kind === "local" && !entry.sizeKnown) return;
    }
    if (sizeSettledRef.current) return;
    sizeSettledRef.current = true;
    onSizesSettledRef.current?.();
  }, []);

  useLayoutEffect(() => {
    const localEntries = Array.from(storeRef.current.values()).filter(
      (entry) => entry.source.kind === "local",
    );
    if (!localEntries.length) {
      settleIfReady();
      return;
    }
    if (!allowLocalRef.current || !getToken()) {
      let changed = false;
      for (const entry of localEntries) {
        if (entry.sizeKnown) continue;
        entry.size = null;
        entry.sizeKnown = true;
        changed = true;
      }
      if (changed) bump();
      settleIfReady();
      return;
    }
    const unresolved = localEntries.filter((entry) => !entry.sizeKnown && !entry.sizeRequested);
    if (unresolved.length > 0) {
      for (const entry of unresolved) entry.sizeRequested = true;
      const paths = Array.from(new Set(
        unresolved.flatMap((entry) => (entry.source.kind === "local" ? [entry.source.path] : [])),
      ));
      const chunks: string[][] = [];
      for (let index = 0; index < paths.length; index += IMAGE_SIZE_BATCH_LIMIT) {
        chunks.push(paths.slice(index, index + IMAGE_SIZE_BATCH_LIMIT));
      }
      void Promise.all(chunks.map((chunk) => requestImageSizes(chunk))).then((results) => {
        if (!aliveRef.current) return;
        for (const result of results) {
          if (!result) continue;
          for (const [path, size] of result) imageSizeCache.set(path, size);
        }
        for (const entry of storeRef.current.values()) {
          if (entry.source.kind !== "local" || entry.sizeKnown) continue;
          if (!unresolved.includes(entry)) continue;
          const path = entry.source.path;
          entry.size = imageSizeCache.has(path) ? (imageSizeCache.get(path) ?? null) : null;
          entry.sizeKnown = true;
          entry.sizeRequested = false;
        }
        bump();
        settleIfReady();
      });
    }
    settleIfReady();
  });

  const releaseSlot = useCallback((oldKey: string) => {
    for (const mappedKey of slotsRef.current.values()) {
      if (mappedKey === oldKey) return;
    }
    const entry = storeRef.current.get(oldKey);
    if (!entry || !entry.rawQueued) return;
    rawQueueRef.current = rawQueueRef.current.filter((item) => item !== entry);
    entry.rawQueued = false;
    if (entry.status === "loading" && !entry.rawStarted) {
      entry.status = "idle";
      entry.abort = undefined;
      bump();
    }
  }, [bump]);

  const registerSlot = useCallback((el: Element | null, key: string | null) => {
    if (el && key) {
      slotsRef.current.set(el, key);
      const entry = storeRef.current.get(key);
      if (!entry || entry.status !== "idle") {
        observerRef.current?.unobserve(el);
        return;
      }
      if (mode === "export") {
        admit(key);
        return;
      }
      observerRef.current?.observe(el);
      return;
    }
    if (el) {
      const oldKey = slotsRef.current.get(el);
      slotsRef.current.delete(el);
      observerRef.current?.unobserve(el);
      if (oldKey) releaseSlot(oldKey);
    }
  }, [admit, mode, releaseSlot]);

  const get = useCallback((key: string) => storeRef.current.get(key), []);

  const allowLocal = useCallback(() => allowLocalAttachments !== false && allowLocalRef.current && Boolean(getToken()), [allowLocalAttachments]);
  const controller = useMemo<Controller>(
    () => ({ mode, allowLocal, get, ensure, admit, registerSlot, onImageError }),
    [admit, allowLocal, ensure, get, mode, onImageError, registerSlot],
  );

  return (
    <ChatImageContext.Provider value={controller}>
      <ChatImageVersionContext.Provider value={version}>{children}</ChatImageVersionContext.Provider>
    </ChatImageContext.Provider>
  );
}

function useChatImageController(): Controller | null {
  useContext(ChatImageVersionContext);
  return useContext(ChatImageContext);
}

export function ChatImage({ src, alt, width, height, className, title }: ChatImageProps) {
  const controller = useChatImageController();
  const raw = typeof src === "string" ? src : "";
  const entry = controller?.ensure(raw, "markdown") ?? null;
  const current = entry ? controller?.get(entry.key) : undefined;
  const setSlot = useSlot(controller, entry?.key ?? null);

  if (!raw || !entry) return null;
  const mediaClass = chatImageMediaClass(className);
  if (current?.displayUrl) {
    return (
      <ImageFrame slotRef={setSlot}>
        <img
          src={current.displayUrl}
          alt={alt || ""}
          title={title}
          width={width}
          height={height}
          className={mediaClass}
          onError={() => controller?.onImageError(entry.key)}
        />
      </ImageFrame>
    );
  }
  return (
    <SlotPlaceholder
      slotRef={setSlot}
      width={width}
      height={height}
      pending={current?.status === "idle" || current?.status === "loading"}
      className={className}
      mediaClassName={mediaClass}
      size={current?.size ?? null}
    />
  );
}

export function ChatMessageImages({ images }: { images?: string[] }) {
  const controller = useChatImageController();
  const [lightbox, setLightbox] = useState(-1);
  const paths = images || [];

  useEffect(() => {
    if (!controller || lightbox < 0 || lightbox >= paths.length) return;
    const entry = controller.ensure(paths[lightbox], "attachment");
    if (entry) controller.admit(entry.key);
  }, [controller, lightbox, paths]);

  if (!paths.length) return null;

  const display = paths.map((path) => {
    const entry = controller?.ensure(path, "attachment");
    return entry ? controller?.get(entry.key)?.displayUrl || "" : "";
  });

  return (
    <div className="mt-2 flex flex-wrap gap-2">
      {paths.map((path, index) => (
        <ChatMessageImageSlot key={`${path}:${index}`} path={path} onOpen={() => setLightbox(index)} />
      ))}
      <ImageLightbox
        images={display}
        index={lightbox}
        prefetchNeighbors={false}
        onClose={() => setLightbox(-1)}
        onNext={() => setLightbox((index) => (index + 1) % paths.length)}
        onPrev={() => setLightbox((index) => (index - 1 + paths.length) % paths.length)}
      />
    </div>
  );
}

export function ChatMessageFiles({ files }: { files?: string[] }) {
  if (!files?.length) return null;
  return (
    <div className="mt-2 flex flex-wrap gap-2">
      {files.map((path, index) => <ChatMessageFile key={`${path}:${index}`} path={path} />)}
    </div>
  );
}

function ChatMessageFile({ path }: { path: string }) {
  const controller = useChatImageController();
  const name = path.split("/").pop() || "attached file";
  const extension = name.includes(".") ? name.split(".").pop()?.toUpperCase() : "FILE";
  const allowed = controller?.allowLocal() ?? false;
  return (
    <span className="inline-flex max-w-full flex-col items-start gap-1">
      <button
        type="button"
        title={path}
        disabled={!allowed}
        onClick={() => {
          if (!controller?.allowLocal()) return;
          runHostCommand("file.open", { path });
        }}
        className="inline-flex max-w-full items-center gap-2 rounded border border-sol-base01/30 bg-sol-base02 px-2 py-1 text-xs text-sol-base0 enabled:cursor-pointer enabled:hover:border-sol-blue disabled:opacity-50"
      >
        <span className="shrink-0 font-mono text-[0.65rem] font-semibold text-sol-base01">{extension || "FILE"}</span>
        <span className="truncate">{name}</span>
      </button>
    </span>
  );
}

export interface ChatImageReferenceProps {
  raw?: string;
  noteId?: string;
  fallback?: ReactNode;
  title?: string;
}

/** Inline chat image reference. Renders a visibility-gated thumbnail for a
 * supported local image path, sharing the chat image scope's visibility gate,
 * authenticated blob cache and lightbox. Missing capability, disabled local
 * access, an unsupported path or a failed load falls back to the caller's
 * original chip / link / image. */
export function ChatImageReference({ raw, noteId, fallback = null, title }: ChatImageReferenceProps) {
  const controller = useChatImageController();
  const [lightbox, setLightbox] = useState(false);
  const loadPath = chatImageLoadPath(raw, noteId);
  const allowed = Boolean(loadPath) && Boolean(controller?.allowLocal());
  const entry = allowed && controller && loadPath ? controller.ensure(loadPath, "attachment") : null;
  const current = entry ? controller?.get(entry.key) : undefined;
  const setSlot = useSlot(entry ? controller : null, entry?.key ?? null);
  if (!loadPath || !controller || !allowed) return <>{fallback}</>;
  if (current?.status === "failed" || current?.status === "unavailable") return <>{fallback}</>;
  const displayUrl = current?.displayUrl;
  if (!displayUrl) {
    return (
      <SlotPlaceholder
        slotRef={setSlot}
        pending={current?.status === "idle" || current?.status === "loading"}
        mediaClassName={CHAT_IMAGE_MEDIA_CLASSES}
        size={current?.size ?? null}
        inlineImage
      />
    );
  }
  return (
    <>
      <ImageFrame slotRef={setSlot} inlineImage>
        <button
          type="button"
          title={title ?? loadPath}
          onClick={() => setLightbox(true)}
          className="block cursor-zoom-in"
        >
          <img
            src={displayUrl}
            alt={loadPath.split("/").pop() || "attached image"}
            className={CHAT_IMAGE_MEDIA_CLASSES}
            onError={() => entry && controller.onImageError(entry.key)}
          />
        </button>
      </ImageFrame>
      <ImageLightbox
        images={[displayUrl]}
        index={lightbox ? 0 : -1}
        prefetchNeighbors={false}
        onClose={() => setLightbox(false)}
        onNext={() => undefined}
        onPrev={() => undefined}
      />
    </>
  );
}

function ChatMessageImageSlot({ path, onOpen }: { path: string; onOpen: () => void }) {
  const controller = useChatImageController();
  const entry = controller?.ensure(path, "attachment") ?? null;
  const current = entry ? controller?.get(entry.key) : undefined;
  const setSlot = useSlot(controller, entry?.key ?? null);
  if (current?.displayUrl) {
    return (
      <ImageFrame slotRef={setSlot}>
        <button type="button" onClick={onOpen} className="block cursor-zoom-in">
          <img
            src={current.displayUrl}
            alt={path.split("/").pop() || "attached image"}
            className={CHAT_IMAGE_MEDIA_CLASSES}
            onError={() => entry && controller?.onImageError(entry.key)}
          />
        </button>
      </ImageFrame>
    );
  }
  return (
    <SlotPlaceholder
      slotRef={setSlot}
      pending={current?.status === "idle" || current?.status === "loading"}
      mediaClassName={CHAT_IMAGE_MEDIA_CLASSES}
      size={current?.size ?? null}
    />
  );
}
