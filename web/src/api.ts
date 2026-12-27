import { clearUserViewCaches } from "./utils/userViewCache";

export const API = (import.meta as any).env?.VITE_API_URL || window.location.origin;

export function getToken(): string | null {
  return localStorage.getItem("jwt_token");
}

export function setToken(token: string): void {
  localStorage.setItem("jwt_token", token);
}

export function clearToken(): void {
  localStorage.removeItem("jwt_token");
  localStorage.removeItem("user_email");
  // Selection / workspace caches are user-scoped; never leave them for the next
  // account in this browser (todo 4468).
  clearUserViewCaches();
}

export const ACCESS_REVOKED_EVENT = "y-access-revoked";

function observeAccess(res: Response): void {
  if (res.status !== 403) return;
  void res.clone().json().then((body) => {
    if (!body || body.code !== "access_not_approved") return;
    const state = body.state === "pending" ? "pending" : "required";
    clearToken();
    window.dispatchEvent(new CustomEvent(ACCESS_REVOKED_EVENT, { detail: { state } }));
  }).catch(() => undefined);
}

export function getStoredEmail(): string | null {
  return localStorage.getItem("user_email");
}

const API_QUEUE_LIMIT = 2;
// Streaming, bundle and file transfers are exempt from the small-request gate.
const API_QUEUE_EXEMPT_PREFIXES = [
  "/api/chat/messages",
  "/api/module/bundle/",
  "/api/file/",
  "/api/module/file/raw",
  "/api/module/file/image-sizes",
  "/api/upload",
  "/api/module/file/upload",
];

// Hibernating EC2 nodes answer CloudFront with 502/503/504. File-service
// requests call POST /api/vm/wake and retry with bounded backoff (todo 5087).
const FILE_SERVICE_PREFIX = "/api/module/file/";
const VM_WAKE_PATH = "/api/vm/wake";
const WAKE_RETRY_CAP_MS = 120_000;
const WAKE_RETRY_INITIAL_MS = 1_000;
const WAKE_RETRY_MAX_DELAY_MS = 5_000;
const WAKE_STATUSES = new Set([502, 503, 504]);
const IDEMPOTENT_METHODS = new Set(["GET", "HEAD", "OPTIONS", "PUT", "DELETE"]);

type QueueEntry = {
  signal?: AbortSignal;
  onAbort?: () => void;
  resolve: (release: () => void) => void;
  reject: (reason: unknown) => void;
};

let apiActive = 0;
const apiQueue: QueueEntry[] = [];

function abortError(signal?: AbortSignal): unknown {
  return signal?.reason instanceof Error
    ? signal.reason
    : new DOMException("The operation was aborted.", "AbortError");
}

function requestPath(url: string): string {
  try {
    return new URL(url, window.location.origin).pathname;
  } catch {
    return url;
  }
}

function shouldQueue(url: string): boolean {
  const path = requestPath(url);
  if (!path.startsWith("/api/")) return false;
  return !API_QUEUE_EXEMPT_PREFIXES.some((prefix) => path.startsWith(prefix));
}

function releaseSlot(): void {
  apiActive -= 1;
  while (apiActive < API_QUEUE_LIMIT && apiQueue.length > 0) {
    const next = apiQueue.shift()!;
    if (next.onAbort) next.signal?.removeEventListener("abort", next.onAbort);
    if (next.signal?.aborted) {
      next.reject(abortError(next.signal));
      continue;
    }
    apiActive += 1;
    next.resolve(releaseSlot);
  }
}

function acquireSlot(signal?: AbortSignal): Promise<() => void> {
  if (signal?.aborted) return Promise.reject(abortError(signal));
  if (apiActive < API_QUEUE_LIMIT) {
    apiActive += 1;
    return Promise.resolve(releaseSlot);
  }
  return new Promise((resolve, reject) => {
    const entry: QueueEntry = { signal, resolve, reject };
    if (signal) {
      entry.onAbort = () => {
        const index = apiQueue.indexOf(entry);
        if (index >= 0) apiQueue.splice(index, 1);
        reject(abortError(signal));
      };
      signal.addEventListener("abort", entry.onAbort, { once: true });
    }
    apiQueue.push(entry);
  });
}

function sleep(ms: number, signal?: AbortSignal | null): Promise<void> {
  if (signal?.aborted) return Promise.reject(abortError(signal ?? undefined));
  return new Promise((resolve, reject) => {
    let timer: number | undefined;
    const onAbort = () => {
      if (timer !== undefined) window.clearTimeout(timer);
      reject(abortError(signal ?? undefined));
    };
    timer = window.setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, Math.max(0, ms));
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

let vmWakeInFlight: Promise<number | null> | null = null;

// Coalesce concurrent wake calls and return the server's retry_after seconds
// (null when absent/failed). The shared request is not tied to one caller's
// AbortSignal so an aborted tab cannot cancel the wake for other callers.
function requestVmWake(token: string): Promise<number | null> {
  if (!vmWakeInFlight) {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 10_000);
    vmWakeInFlight = fetch(`${API}${VM_WAKE_PATH}`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
      signal: controller.signal,
    })
      .then(async (res) => {
        if (!res.ok) return null;
        const body = await res.json().catch(() => null) as { retry_after?: unknown } | null;
        const retryAfter = body?.retry_after;
        return typeof retryAfter === "number" && Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter : null;
      })
      .catch(() => null)
      .finally(() => {
        window.clearTimeout(timer);
        vmWakeInFlight = null;
      });
  }
  return vmWakeInFlight;
}

export async function authFetch(url: string, opts: RequestInit = {}): Promise<Response> {
  const token = getToken();
  const headers: Record<string, string> = {
    ...(opts.headers as Record<string, string> || {}),
  };
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }
  const run = () => fetch(url, { ...opts, headers }).then((res) => {
    observeAccess(res);
    return res;
  });
  const runAttempt = async (): Promise<Response> => {
    if (!shouldQueue(url)) return run();
    const release = await acquireSlot(opts.signal ?? undefined);
    try {
      return await run();
    } finally {
      release();
    }
  };
  if (!token || !requestPath(url).startsWith(FILE_SERVICE_PREFIX)) return runAttempt();
  const method = (opts.method || "GET").toUpperCase();
  const startedAt = Date.now();
  let delayMs = WAKE_RETRY_INITIAL_MS;
  for (;;) {
    const res = await runAttempt();
    if (!WAKE_STATUSES.has(res.status)) return res;
    // Non-idempotent requests never retry a 504: the origin may have applied
    // the write before the timeout response.
    if (res.status === 504 && !IDEMPOTENT_METHODS.has(method)) return res;
    const elapsed = Date.now() - startedAt;
    if (elapsed >= WAKE_RETRY_CAP_MS) return res;
    const retryAfter = await requestVmWake(token);
    if (opts.signal?.aborted) throw abortError(opts.signal);
    const remaining = WAKE_RETRY_CAP_MS - (Date.now() - startedAt);
    if (remaining <= 0) return res;
    if (res.body && typeof res.body.cancel === "function") {
      void res.body.cancel().catch(() => undefined);
    }
    const wakeDelay = retryAfter !== null ? retryAfter * 1000 : delayMs;
    const waitMs = Math.min(Math.max(wakeDelay, WAKE_RETRY_INITIAL_MS), WAKE_RETRY_MAX_DELAY_MS, remaining);
    await sleep(waitMs, opts.signal);
    delayMs = Math.min(delayMs * 2, WAKE_RETRY_MAX_DELAY_MS);
  }
}

export async function jsonFetcher(url: string, opts: { signal?: AbortSignal } = {}): Promise<any> {
  const res = await authFetch(url, { signal: opts.signal });
  if (res.status === 401) {
    clearToken();
    throw new Error("Unauthorized");
  }
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || res.statusText || `HTTP ${res.status}`);
  }
  return res.json();
}
