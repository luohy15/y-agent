import { API, authFetch, getToken } from "../api";

export interface PreferenceItemPayload {
  key?: string;
  value?: unknown;
  updated_at?: string | null;
  updated_at_unix?: number | null;
}

export interface PreferenceFetchResult {
  ok: boolean;
  status: number;
  data: PreferenceItemPayload | null;
}

export const STARTUP_PREFERENCE_KEYS = [
  "language",
  "fileWorkspace",
  "viewSelection:host",
  "themePrefs",
  "theme",
  "activityBarOrder",
  "activityBarPinnedModules",
] as const;

const PRELOAD_TTL_MS = 15_000;

interface PendingWaiter {
  resolve: (result: PreferenceFetchResult) => void;
  reject: (err: unknown) => void;
}

interface PreloadEntry {
  promise: Promise<PreferenceFetchResult>;
  createdAt: number;
}

let preloadToken: string | null = null;
let preloadEntries = new Map<string, PreloadEntry>();

let queuedKeys: Map<string, PendingWaiter[]> | null = null;
let queuedToken: string | null = null;

function emptyItem(key: string): PreferenceItemPayload {
  return { key, value: null, updated_at: null };
}

async function fetchSingle(key: string): Promise<PreferenceFetchResult> {
  const res = await authFetch(`${API}/api/user-preference?key=${encodeURIComponent(key)}`);
  if (!res.ok) return { ok: false, status: res.status, data: null };
  const data = (await res.json()) as PreferenceItemPayload;
  return { ok: true, status: res.status, data };
}

async function fetchBatch(keys: string[]): Promise<Map<string, PreferenceFetchResult>> {
  const unique = Array.from(new Set(keys.filter(Boolean)));
  const out = new Map<string, PreferenceFetchResult>();
  if (unique.length === 0) return out;
  if (unique.length === 1) {
    out.set(unique[0], await fetchSingle(unique[0]));
    return out;
  }

  const query = unique.map((k) => encodeURIComponent(k)).join(",");
  const res = await authFetch(`${API}/api/user-preference/batch?keys=${query}`);
  if (res.status === 404) {
    // Graceful rolling-deploy fallback if web ships moments before the API route.
    const results = await Promise.all(unique.map(async (k) => [k, await fetchSingle(k)] as const));
    for (const [k, item] of results) out.set(k, item);
    return out;
  }
  if (!res.ok) {
    for (const k of unique) out.set(k, { ok: false, status: res.status, data: null });
    return out;
  }
  const body = (await res.json()) as { items?: Record<string, PreferenceItemPayload> };
  const items = body?.items && typeof body.items === "object" ? body.items : {};
  for (const k of unique) {
    const raw = Object.prototype.hasOwnProperty.call(items, k) ? items[k] : emptyItem(k);
    out.set(k, { ok: true, status: res.status, data: raw ?? emptyItem(k) });
  }
  return out;
}

function flushQueue(): void {
  const batch = queuedKeys;
  queuedKeys = null;
  queuedToken = null;
  if (!batch || batch.size === 0) return;

  const keys = Array.from(batch.keys());
  fetchBatch(keys)
    .then((results) => {
      for (const [key, waiters] of batch.entries()) {
        const result = results.get(key) ?? { ok: true, status: 200, data: emptyItem(key) };
        for (const waiter of waiters) waiter.resolve(result);
      }
    })
    .catch((err) => {
      for (const waiters of batch.values()) {
        for (const waiter of waiters) waiter.reject(err);
      }
    });
}

function syncPreloadToken(token: string | null): void {
  if (token !== preloadToken) {
    preloadToken = token;
    preloadEntries = new Map();
  }
}

/**
 * Kick off one batched startup preference read as soon as the host boots with a
 * stored JWT, overlapping with lazy route chunk loading. Each key entry is
 * one-shot (consumed on first read) and scoped to the active JWT token.
 */
export function preloadStartupPreferences(
  keys: readonly string[] = STARTUP_PREFERENCE_KEYS,
): void {
  const token = getToken();
  if (!token) return;
  syncPreloadToken(token);
  const missing = keys.filter((k) => !preloadEntries.has(k));
  if (missing.length === 0) return;

  const createdAt = Date.now();
  const batchPromise = fetchBatch(missing);
  for (const key of missing) {
    const keyPromise = batchPromise.then(
      (map) => map.get(key) ?? { ok: true, status: 200, data: emptyItem(key) },
    );
    // Avoid unhandled rejection noise if a preloaded key is never consumed.
    keyPromise.catch(() => {});
    preloadEntries.set(key, { promise: keyPromise, createdAt });
  }
}

export function dropPreloadedPreference(key: string): void {
  preloadEntries.delete(key);
}

/**
 * Read a single user preference key, consuming an active startup batch entry
 * when available or coalescing concurrent reads in the same microtask into one
 * `/api/user-preference/batch` request.
 */
export function fetchUserPreference(key: string): Promise<PreferenceFetchResult> {
  const token = getToken();
  syncPreloadToken(token);

  const preloaded = preloadEntries.get(key);
  if (preloaded) {
    preloadEntries.delete(key);
    if (Date.now() - preloaded.createdAt <= PRELOAD_TTL_MS) {
      return preloaded.promise;
    }
  }

  return new Promise<PreferenceFetchResult>((resolve, reject) => {
    if (queuedKeys && queuedToken !== token) {
      flushQueue();
    }
    if (!queuedKeys) {
      queuedKeys = new Map();
      queuedToken = token;
      queueMicrotask(flushQueue);
    }
    const list = queuedKeys.get(key);
    if (list) list.push({ resolve, reject });
    else queuedKeys.set(key, [{ resolve, reject }]);
  });
}
