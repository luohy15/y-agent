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
  "/api/upload",
  "/api/module/file/upload",
];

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
  if (!shouldQueue(url)) return run();
  const release = await acquireSlot(opts.signal ?? undefined);
  try {
    return await run();
  } finally {
    release();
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
