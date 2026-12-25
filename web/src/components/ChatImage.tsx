import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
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
  | { kind: "cdn"; path: string; url: string }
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
  signed?: boolean;
  expiresAt?: number;
  expiresIn?: number;
  signRetried?: boolean;
  rawQueued?: boolean;
  rawStarted?: boolean;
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

const RAW_FALLBACK_CONCURRENCY = 4;
const SIGNED_BATCH_MAX = 50;
const SIGNED_BATCH_DELAY_MS = 50;
const SIGNED_URL_REUSE_MARGIN_MS = 300_000;

interface CachedSignedUrl {
  url: string;
  expiresAt: number;
  expiresIn: number;
}

// Module-level cache for owner-authenticated local image URLs (todo 5057).
// Survives chat switches, page reloads within the session and scope teardown.
const signedUrlCache = new Map<string, CachedSignedUrl>();

function getCachedSignedUrl(path: string): CachedSignedUrl | null {
  const cached = signedUrlCache.get(path);
  if (!cached) return null;
  if (cached.expiresAt - Date.now() <= SIGNED_URL_REUSE_MARGIN_MS) {
    signedUrlCache.delete(path);
    return null;
  }
  return cached;
}

function recordSignedUrl(
  path: string,
  result: { url?: unknown; expires_in?: unknown } | null | undefined,
): { url: string; expiresAt?: number; expiresIn?: number } | null {
  const url = result && typeof result.url === "string" && result.url ? result.url : null;
  if (!url) return null;
  const rawExpiresIn = result?.expires_in;
  const expiresIn =
    typeof rawExpiresIn === "number" && Number.isFinite(rawExpiresIn) && rawExpiresIn > 0 ? rawExpiresIn : 0;
  if (expiresIn <= 0) return { url };
  const expiresAt = Date.now() + expiresIn * 1000;
  signedUrlCache.set(path, { url, expiresAt, expiresIn });
  return { url, expiresAt, expiresIn };
}

const ChatImageContext = createContext<Controller | null>(null);
const ChatImageVersionContext = createContext(0);

export function parseChatImageSource(path: string, kind: "attachment" | "markdown"): Source | null {
  if (!path) return null;
  if (kind === "markdown") return { kind: "remote", url: path };
  if (/^https?:\/\//i.test(path)) return { kind: "remote", url: path };
  if (path.startsWith("s3://luohy15/")) {
    return { kind: "cdn", path, url: `https://cdn.luohy15.com/${path.slice(13)}` };
  }
  if (path.startsWith("s3://")) return { kind: "unsupported", path };
  return { kind: "local", path };
}

export function chatImageSourceKey(source: Source): string {
  if (source.kind === "remote") return `remote:${source.url}`;
  if (source.kind === "cdn") return `cdn:${source.path}`;
  if (source.kind === "local") return `local:${source.path}`;
  return `unsupported:${source.path}`;
}

export function isPositiveIntersection(
  entry: Pick<IntersectionObserverEntry, "isIntersecting" | "intersectionRect">,
): boolean {
  return entry.isIntersecting && entry.intersectionRect.width > 0 && entry.intersectionRect.height > 0;
}

function placeholderStyle(width?: string | number, height?: string | number): React.CSSProperties {
  return {
    width: width ?? 96,
    height: height ?? 96,
  };
}

function SlotPlaceholder({
  slotRef,
  width,
  height,
  pending,
  className,
  inlineImage,
}: {
  slotRef: (el: HTMLDivElement | null) => void;
  width?: string | number;
  height?: string | number;
  pending: boolean;
  className?: string;
  inlineImage?: boolean;
}) {
  return (
    <div
      ref={slotRef}
      className={className || "h-24 w-24 rounded border border-sol-base02 bg-sol-base02"}
      style={placeholderStyle(width, height)}
      {...(pending ? { [CHAT_IMAGE_PENDING_ATTR]: "" } : {})}
      {...(inlineImage ? { [CHAT_INLINE_IMAGE_ATTR]: "" } : {})}
    />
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
  children,
}: {
  scopeId: string;
  root?: HTMLElement | null;
  rootRef?: RefObject<HTMLElement | null>;
  mode?: ChatImageScopeMode;
  // Omitted preserves the legacy token gate. false denies local files even
  // when a token is present (public share / public trace).
  allowLocalAttachments?: boolean;
  children?: ReactNode;
}) {
  const storeRef = useRef(new Map<string, Entry>());
  const slotsRef = useRef(new Map<Element, string>());
  const observerRef = useRef<IntersectionObserver | null>(null);
  const allowLocalRef = useRef(allowLocalAttachments !== false);
  const [resolvedRoot, setResolvedRoot] = useState<HTMLElement | null>(root);
  const [version, setVersion] = useState(0);
  const bump = useCallback(() => setVersion((value) => value + 1), []);
  const signedQueueRef = useRef<Entry[]>([]);
  const signedQueuedRef = useRef(new Set<string>());
  const signedTimerRef = useRef<number | null>(null);
  const signedControllersRef = useRef(new Set<AbortController>());
  const rawQueueRef = useRef<Entry[]>([]);
  const rawActiveRef = useRef(0);
  const pumpRawRef = useRef<() => void>(() => {});
  const flushSignedRef = useRef<() => void>(() => {});

  useEffect(() => {
    const node = root ?? rootRef?.current ?? null;
    setResolvedRoot((prev) => (prev === node ? prev : node));
  }, [root, rootRef, scopeId]);

  const clearQueues = useCallback(() => {
    if (signedTimerRef.current !== null) {
      window.clearTimeout(signedTimerRef.current);
      signedTimerRef.current = null;
    }
    signedQueueRef.current = [];
    signedQueuedRef.current = new Set();
    for (const controller of signedControllersRef.current) controller.abort();
    signedControllersRef.current = new Set();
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

  useEffect(() => () => teardown(), [scopeId, teardown]);

  useEffect(() => {
    const next = allowLocalAttachments !== false;
    if (allowLocalRef.current === next) return;
    allowLocalRef.current = next;
    clearQueues();
    for (const entry of storeRef.current.values()) {
      if (entry.source.kind !== "local") continue;
      entry.abort?.abort();
      entry.abort = undefined;
      if (entry.ownedBlob) URL.revokeObjectURL(entry.ownedBlob);
      entry.ownedBlob = undefined;
      entry.displayUrl = undefined;
      entry.signed = false;
      entry.expiresAt = undefined;
      entry.expiresIn = undefined;
      entry.signRetried = false;
      entry.rawQueued = false;
      entry.rawStarted = false;
      entry.status = next ? "idle" : "unavailable";
    }
    bump();
  }, [allowLocalAttachments, bump, clearQueues]);

  const queueRaw = useCallback((entry: Entry) => {
    if (entry.rawQueued || entry.rawStarted) return;
    if (storeRef.current.get(entry.key) !== entry || entry.status !== "loading" || !allowLocalRef.current) return;
    entry.rawQueued = true;
    rawQueueRef.current.push(entry);
    pumpRawRef.current();
  }, []);

  const pumpRaw = useCallback(() => {
    while (rawActiveRef.current < RAW_FALLBACK_CONCURRENCY && rawQueueRef.current.length > 0) {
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
        try {
          const response = await authFetch(
            `${API}/api/module/file/raw?path=${encodeURIComponent(path)}`,
            { signal: abort.signal },
          );
          if (!response.ok) throw new Error("failed to load image");
          const blob = await response.blob();
          if (abort.signal.aborted) return;
          const url = URL.createObjectURL(blob);
          if (abort.signal.aborted || storeRef.current.get(key) !== entry) {
            URL.revokeObjectURL(url);
            return;
          }
          if (entry.ownedBlob) URL.revokeObjectURL(entry.ownedBlob);
          entry.displayUrl = url;
          entry.ownedBlob = url;
          entry.signed = false;
          entry.expiresAt = undefined;
          entry.expiresIn = undefined;
          entry.status = "ready";
          entry.abort = undefined;
          bump();
        } catch {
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

  const flushSigned = useCallback(() => {
    if (signedTimerRef.current !== null) {
      window.clearTimeout(signedTimerRef.current);
      signedTimerRef.current = null;
    }
    const queued = signedQueueRef.current;
    signedQueueRef.current = [];
    const taken: Entry[] = [];
    const remaining: Entry[] = [];
    for (const entry of queued) {
      const valid = storeRef.current.get(entry.key) === entry && entry.status === "loading" && allowLocalRef.current;
      if (!valid) {
        signedQueuedRef.current.delete(entry.key);
        continue;
      }
      if (taken.length < SIGNED_BATCH_MAX) {
        taken.push(entry);
        signedQueuedRef.current.delete(entry.key);
      } else {
        remaining.push(entry);
      }
    }
    if (remaining.length > 0) {
      signedQueueRef.current = [...remaining, ...signedQueueRef.current];
      signedTimerRef.current = window.setTimeout(() => {
        signedTimerRef.current = null;
        flushSignedRef.current();
      }, 0);
    }
    if (taken.length === 0) return;
    const controller = new AbortController();
    signedControllersRef.current.add(controller);
    const paths = taken.map((entry) => (entry.source.kind === "local" ? entry.source.path : ""));
    void (async () => {
      try {
        const response = await authFetch(`${API}/api/chat/image-urls`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ paths }),
          signal: controller.signal,
        });
        if (!response.ok) throw new Error("failed to sign chat images");
        const data = await response.json().catch(() => null);
        if (controller.signal.aborted) return;
        const results = Array.isArray(data?.results) ? data.results : [];
        let changed = false;
        taken.forEach((entry, index) => {
          if (storeRef.current.get(entry.key) !== entry) return;
          if (entry.status !== "loading" || !allowLocalRef.current) return;
          const result = results[index];
          const path = entry.source.kind === "local" ? entry.source.path : "";
          const signed = path ? recordSignedUrl(path, result) : null;
          if (signed) {
            if (entry.ownedBlob) URL.revokeObjectURL(entry.ownedBlob);
            entry.ownedBlob = undefined;
            entry.displayUrl = signed.url;
            entry.signed = true;
            entry.expiresAt = signed.expiresAt;
            entry.expiresIn = signed.expiresIn;
            entry.status = "ready";
            entry.abort = undefined;
            changed = true;
          } else {
            queueRaw(entry);
          }
        });
        if (changed) bump();
      } catch {
        if (controller.signal.aborted) return;
        for (const entry of taken) {
          if (storeRef.current.get(entry.key) === entry && entry.status === "loading") queueRaw(entry);
        }
      } finally {
        signedControllersRef.current.delete(controller);
      }
    })();
  }, [bump, queueRaw]);
  flushSignedRef.current = flushSigned;

  const enqueueSigned = useCallback((entry: Entry) => {
    if (signedQueuedRef.current.has(entry.key)) return;
    signedQueuedRef.current.add(entry.key);
    signedQueueRef.current.push(entry);
    if (signedQueueRef.current.length >= SIGNED_BATCH_MAX) {
      if (signedTimerRef.current !== null) {
        window.clearTimeout(signedTimerRef.current);
        signedTimerRef.current = null;
      }
      flushSignedRef.current();
      return;
    }
    if (signedTimerRef.current === null) {
      signedTimerRef.current = window.setTimeout(() => {
        signedTimerRef.current = null;
        flushSignedRef.current();
      }, SIGNED_BATCH_DELAY_MS);
    }
  }, []);

  const admit = useCallback((key: string) => {
    const entry = storeRef.current.get(key);
    if (!entry || entry.status !== "idle") return;
    if (entry.source.kind === "unsupported") {
      entry.status = "unavailable";
      bump();
      return;
    }
    if (entry.source.kind === "remote" || entry.source.kind === "cdn") {
      entry.status = "ready";
      entry.displayUrl = entry.source.url;
      entry.signed = false;
      bump();
      return;
    }
    if (!allowLocalRef.current || !getToken()) {
      entry.status = "unavailable";
      bump();
      return;
    }
    const cached = getCachedSignedUrl(entry.source.path);
    if (cached) {
      entry.status = "ready";
      entry.displayUrl = cached.url;
      entry.signed = true;
      entry.expiresAt = cached.expiresAt;
      entry.expiresIn = cached.expiresIn;
      entry.signRetried = false;
      bump();
      return;
    }
    entry.status = "loading";
    entry.abort = undefined;
    entry.signed = false;
    entry.expiresAt = undefined;
    entry.expiresIn = undefined;
    entry.signRetried = false;
    entry.rawQueued = false;
    entry.rawStarted = false;
    enqueueSigned(entry);
    bump();
  }, [bump, enqueueSigned]);

  const onImageError = useCallback((key: string) => {
    const entry = storeRef.current.get(key);
    if (!entry || entry.status !== "ready") return;
    if (entry.source.kind !== "local") return;
    const path = entry.source.path;
    const expired = !entry.expiresAt || Date.now() >= entry.expiresAt;
    if (entry.signed && expired) {
      // The URL expired (or expiry is unknown): bypass the module cache for a
      // fresh sign and reset the retry state so a later expiry never sticks on raw.
      signedUrlCache.delete(path);
      entry.signRetried = false;
      entry.expiresAt = undefined;
      entry.expiresIn = undefined;
      entry.displayUrl = undefined;
      entry.signed = false;
      entry.status = "loading";
      entry.rawQueued = false;
      entry.rawStarted = false;
      enqueueSigned(entry);
      bump();
      return;
    }
    if (entry.signed && !entry.signRetried) {
      signedUrlCache.delete(path);
      entry.signRetried = true;
      entry.expiresAt = undefined;
      entry.expiresIn = undefined;
      entry.displayUrl = undefined;
      entry.signed = false;
      entry.status = "loading";
      entry.rawQueued = false;
      entry.rawStarted = false;
      enqueueSigned(entry);
      bump();
      return;
    }
    if (entry.signed) {
      signedUrlCache.delete(path);
      entry.displayUrl = undefined;
      entry.signed = false;
      entry.expiresAt = undefined;
      entry.expiresIn = undefined;
      entry.status = "loading";
      entry.rawQueued = false;
      entry.rawStarted = false;
      queueRaw(entry);
      bump();
      return;
    }
    entry.status = "failed";
    entry.displayUrl = undefined;
    entry.expiresAt = undefined;
    entry.expiresIn = undefined;
    bump();
  }, [bump, enqueueSigned, queueRaw]);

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
    storeRef.current.set(key, entry);
    return entry;
  }, []);

  const releaseSlot = useCallback((oldKey: string) => {
    for (const mappedKey of slotsRef.current.values()) {
      if (mappedKey === oldKey) return;
    }
    const entry = storeRef.current.get(oldKey);
    if (!entry || !entry.rawQueued) return;
    rawQueueRef.current = rawQueueRef.current.filter((item) => item !== entry);
    entry.rawQueued = false;
    if (entry.status === "loading" && !signedQueuedRef.current.has(oldKey)) {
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
  if (current?.displayUrl) {
    return (
      <img
        ref={setSlot}
        src={current.displayUrl}
        alt={alt || ""}
        title={title}
        width={width}
        height={height}
        className={className || "max-w-full"}
        crossOrigin={current.signed ? "anonymous" : undefined}
        onError={() => controller?.onImageError(entry.key)}
      />
    );
  }
  return (
    <SlotPlaceholder
      slotRef={setSlot}
      width={width}
      height={height}
      pending={current?.status === "idle" || current?.status === "loading"}
      className={className}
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

/** Inline chat image reference (todo 5057). Renders a visibility-gated
 * thumbnail for a supported local image path, sharing the chat image scope's
 * visibility gate, authenticated blob cache and lightbox. Missing capability,
 * disabled local access, an unsupported path or a failed load falls back to
 * the caller's original chip / link / image. */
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
        inlineImage
      />
    );
  }
  return (
    <>
      <button
        type="button"
        title={title ?? loadPath}
        onClick={() => setLightbox(true)}
        className="block cursor-zoom-in"
        {...{ [CHAT_INLINE_IMAGE_ATTR]: "" }}
      >
        <img
          ref={setSlot}
          src={displayUrl}
          alt={loadPath.split("/").pop() || "attached image"}
          className="max-h-64 max-w-full rounded border border-sol-base02 object-contain"
          crossOrigin={current?.signed ? "anonymous" : undefined}
          onError={() => entry && controller.onImageError(entry.key)}
        />
      </button>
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
      <button type="button" onClick={onOpen} className="block cursor-zoom-in">
        <img
          ref={setSlot}
          src={current.displayUrl}
          alt={path.split("/").pop() || "attached image"}
          className="max-h-64 max-w-full rounded border border-sol-base02 object-contain"
          crossOrigin={current.signed ? "anonymous" : undefined}
          onError={() => entry && controller?.onImageError(entry.key)}
        />
      </button>
    );
  }
  return (
    <SlotPlaceholder
      slotRef={setSlot}
      pending={current?.status === "idle" || current?.status === "loading"}
    />
  );
}
