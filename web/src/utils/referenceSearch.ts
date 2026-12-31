// Registered-reference search client for the Ctrl+P palette (todo 5229).
//
// Reuses the composer picker surface (`/api/reference/types` and single-type
// `/api/reference/search`) plus the note module inventory for the note type,
// which returns only content_key paths (same matching as the note sidebar).
import { API, authFetch } from "../api";
import { translate, type TFunction } from "../i18n";
import { TYPE_KEYWORDS } from "./entityLinks";

export interface ReferenceTypeInfo {
  entity_type: string;
  source: string;
  module: string | null;
  /** Published module `label` (English); null for host types (todo 5250). */
  label: string | null;
  /** Published module `label_zhs` (Simplified Chinese); null for host types. */
  label_zhs: string | null;
}

export interface ReferenceObjectItem {
  id: string;
  title: string;
}

export interface TagVocabularyItem {
  tag: string;
  count: number;
  parent: string | null;
}

export type ReferenceSearchResult =
  | { kind: "note"; contentKeys: string[] }
  | { kind: "objects"; items: ReferenceObjectItem[]; total: number };

export interface ParsedReferenceQuery {
  entityType: string;
  query: string;
  /** Set for the whole-query shorthands (`#5236`, 6-character chat id). */
  shorthand?: "todo" | "chat";
}

export interface SearchReferenceOptions {
  signal?: AbortSignal;
  vmName?: string | null;
  /** Return only an exact id match (used by the 6-character chat shorthand). */
  exactId?: boolean;
}

let typesPromise: Promise<ReferenceTypeInfo[]> | null = null;
let resolvedTypes: ReferenceTypeInfo[] | null = null;
const typeSubscribers = new Set<() => void>();

function publishTypes(list: ReferenceTypeInfo[]): void {
  resolvedTypes = list;
  for (const listener of typeSubscribers) listener();
}

/** Latest successfully fetched reference types, or null before the first load.
 * Lets synchronous surfaces (entity reference chips) read module labels. */
export function getReferenceTypesSnapshot(): ReferenceTypeInfo[] | null {
  return resolvedTypes;
}

export function subscribeReferenceTypes(listener: () => void): () => void {
  typeSubscribers.add(listener);
  return () => { typeSubscribers.delete(listener); };
}

function cleanLabel(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function parseTypes(raw: unknown): ReferenceTypeInfo[] {
  if (!raw || typeof raw !== "object") return [];
  const types = (raw as { types?: unknown }).types;
  if (!Array.isArray(types)) return [];
  const out: ReferenceTypeInfo[] = [];
  const seen = new Set<string>();
  for (const item of types) {
    if (!item || typeof item !== "object") continue;
    const obj = item as Record<string, unknown>;
    if (typeof obj.entity_type !== "string" || !obj.entity_type.trim()) continue;
    const entityType = obj.entity_type.trim();
    if (seen.has(entityType)) continue;
    seen.add(entityType);
    out.push({
      entity_type: entityType,
      source: typeof obj.source === "string" ? obj.source : "host",
      module: typeof obj.module === "string" ? obj.module : null,
      label: cleanLabel(obj.label),
      label_zhs: cleanLabel(obj.label_zhs),
    });
  }
  return out;
}

/** Host entity-type display name from the host i18n catalog (`reference.type.<type>`),
 * falling back to the English catalog entry, never to the raw type when a
 * translation exists. */
export function hostReferenceTypeLabel(entityType: string, t: TFunction): string {
  const key = `reference.type.${entityType}`;
  const english = translate("en", key, {}, "");
  return t(key, {}, english || entityType);
}

/** Unified display name for a reference type (todo 5250). Host types use the
 * host i18n catalog; module carriers prefer the active version's published
 * `label_zhs` / `label` for the account language, then the host `module.<slug>`
 * dictionary, then the module slug. The raw `entity_type` is never shown for a
 * registered type. */
export function referenceTypeLabel(
  info: ReferenceTypeInfo,
  t: TFunction,
  language: string,
): string {
  if (info.source !== "module") return hostReferenceTypeLabel(info.entity_type, t);
  const en = info.label?.trim();
  const zhs = info.label_zhs?.trim();
  const slug = info.module ?? "";
  const dict = slug ? t(`module.${slug}`, {}, "") : "";
  if (language === "zhs") return zhs || en || dict || slug || info.entity_type;
  return en || dict || zhs || slug || info.entity_type;
}

/** Cached reference type list; a failed fetch is evicted for the next attempt. */
export function fetchReferenceTypes(): Promise<ReferenceTypeInfo[]> {
  if (!typesPromise) {
    const pending = (async () => {
      const res = await authFetch(`${API}/api/reference/types`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const parsed = parseTypes(await res.json());
      publishTypes(parsed);
      return parsed;
    })();
    typesPromise = pending.catch((err) => {
      if (typesPromise === pending) typesPromise = null;
      throw err;
    });
  }
  return typesPromise;
}

function typeKeywords(
  types: readonly ReferenceTypeInfo[],
  labelOf?: (info: ReferenceTypeInfo) => string,
): Array<[string, string]> {
  const map = new Map<string, string>();
  const registered = new Set(types.map((info) => info.entity_type));
  for (const [entityType, keywords] of Object.entries(TYPE_KEYWORDS)) {
    if (!registered.has(entityType)) continue;
    for (const keyword of keywords) map.set(keyword.toLowerCase(), entityType);
  }
  for (const info of types) {
    const key = info.entity_type.toLowerCase();
    if (!map.has(key)) map.set(key, info.entity_type);
  }
  for (const info of types) {
    const label = labelOf?.(info)?.trim().toLowerCase();
    if (label && !map.has(label)) map.set(label, info.entity_type);
  }
  return [...map.entries()].sort((a, b) => b[0].length - a[0].length);
}

const TODO_SHORTHAND_RE = /^#(\d+)$/;
const CHAT_SHORTHAND_RE = /^[A-Za-z0-9]{6}$/;

/** Parse an explicit type prefix (`todo #5228`, `todo:5228`, `待办 5228`,
 * `photo <id>`) or the palette shorthands (`#5236` for todo, a standalone
 * 6-character alphanumeric chat id for chat) into its registered entity type
 * and remaining query. Plain words, unknown types, unregistered shorthand
 * targets and a bare keyword without a query return null. */
export function parseReferenceQuery(
  raw: string,
  types: readonly ReferenceTypeInfo[],
  labelOf?: (info: ReferenceTypeInfo) => string,
): ParsedReferenceQuery | null {
  const text = raw.trim();
  if (!text) return null;
  const lower = text.toLowerCase();
  for (const [keyword, entityType] of typeKeywords(types, labelOf)) {
    if (!lower.startsWith(keyword)) continue;
    const rest = text.slice(keyword.length);
    const separator = /^\s*(?:#|:|：)\s*/.exec(rest) ?? /^\s+/.exec(rest);
    if (!separator) continue;
    const query = rest.slice(separator[0].length).trim();
    if (!query) continue;
    return { entityType, query };
  }
  const registered = new Set(types.map((info) => info.entity_type));
  const todoShorthand = TODO_SHORTHAND_RE.exec(text);
  if (todoShorthand && registered.has("todo")) {
    return { entityType: "todo", query: todoShorthand[1], shorthand: "todo" };
  }
  if (CHAT_SHORTHAND_RE.test(text) && registered.has("chat")) {
    return { entityType: "chat", query: lower, shorthand: "chat" };
  }
  return null;
}

/** Registered types matching a query over type name, keywords, module slug and
 * optional localized label, deduplicated by entity_type in API order. */
export function matchReferenceTypes(
  types: readonly ReferenceTypeInfo[],
  query: string,
  labelOf?: (info: ReferenceTypeInfo) => string,
): ReferenceTypeInfo[] {
  const needle = query.trim().toLowerCase();
  const seen = new Set<string>();
  const out: ReferenceTypeInfo[] = [];
  for (const info of types) {
    if (seen.has(info.entity_type)) continue;
    const keywords = TYPE_KEYWORDS[info.entity_type] ?? [];
    const haystacks = [
      info.entity_type,
      info.module ?? "",
      labelOf?.(info) ?? "",
      ...keywords,
    ];
    if (!needle || haystacks.some((value) => value.toLowerCase().includes(needle))) {
      seen.add(info.entity_type);
      out.push(info);
    }
  }
  return out;
}

/** Normalize the tag module vocabulary rows (`/api/module/tag/list`). */
export function parseTagVocabulary(payload: unknown): TagVocabularyItem[] {
  const rows = Array.isArray(payload) ? payload : [];
  const seen = new Set<string>();
  const items: TagVocabularyItem[] = [];
  for (const row of rows) {
    if (!row || typeof row !== "object") continue;
    const obj = row as Record<string, unknown>;
    const tag = typeof obj.tag === "string" ? obj.tag.trim() : "";
    if (!tag || seen.has(tag)) continue;
    seen.add(tag);
    const count = typeof obj.count === "number" && Number.isFinite(obj.count) ? obj.count : 0;
    const parent = typeof obj.parent === "string" && obj.parent.trim() ? obj.parent.trim() : null;
    items.push({ tag, count, parent });
  }
  return items;
}

/** Fetch the owner's tag vocabulary for direct palette search (todo 5240). */
export async function fetchTagVocabulary(): Promise<TagVocabularyItem[]> {
  const res = await authFetch(`${API}/api/module/tag/list`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return parseTagVocabulary(await res.json());
}

/** Tags matching a query over tag name, ranked shorter name first (length
 * ascending) and then exact -> prefix -> substring, usage count and
 * lexicographic, bounded to `limit` (todo 5240). Empty queries return no tag
 * rows. */
export function matchTagVocabulary(
  items: readonly TagVocabularyItem[],
  query: string,
  limit = 6,
): TagVocabularyItem[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return [];
  const ranked: Array<{ item: TagVocabularyItem; rank: number; length: number }> = [];
  for (const item of items) {
    const tag = item.tag.toLowerCase();
    if (!tag.includes(needle)) continue;
    const rank = tag === needle ? 0 : tag.startsWith(needle) ? 1 : 2;
    ranked.push({ item, rank, length: item.tag.length });
  }
  ranked.sort((a, b) => a.length - b.length
    || a.rank - b.rank
    || b.item.count - a.item.count
    || a.item.tag.localeCompare(b.item.tag));
  return ranked.slice(0, limit).map((entry) => entry.item);
}

/** Normalize a `/api/reference/search` payload, dropping malformed and duplicate
 * ids and bounding the list to `limit`. */
export function normalizeReferenceSearchPayload(
  payload: unknown,
  limit = 6,
): { items: ReferenceObjectItem[]; total: number } {
  const rawItems = payload && typeof payload === "object"
    ? (payload as { items?: unknown }).items
    : undefined;
  const items: ReferenceObjectItem[] = [];
  const seen = new Set<string>();
  if (Array.isArray(rawItems)) {
    for (const raw of rawItems) {
      if (!raw || typeof raw !== "object") continue;
      const obj = raw as Record<string, unknown>;
      const id = typeof obj.id === "string" ? obj.id.trim() : "";
      if (!id || seen.has(id)) continue;
      const title = typeof obj.title === "string" && obj.title.trim() ? obj.title.trim() : id;
      seen.add(id);
      items.push({ id, title });
      if (items.length >= limit) break;
    }
  }
  const totalRaw = payload && typeof payload === "object"
    ? (payload as { total?: unknown }).total
    : undefined;
  const total = typeof totalRaw === "number" && Number.isFinite(totalRaw)
    ? Math.max(totalRaw, items.length)
    : items.length;
  return { items, total };
}

/** Map note list rows to unique non-empty content_key paths that match the
 * query case-insensitively (the note sidebar's `matchesQuery` rule). */
export function noteContentKeysFromRows(
  payload: unknown,
  query: string,
  limit = 20,
): string[] {
  const needle = query.trim().toLowerCase();
  const rows = Array.isArray(payload) ? payload : [];
  const seen = new Set<string>();
  const keys: string[] = [];
  for (const row of rows) {
    if (!row || typeof row !== "object") continue;
    const raw = (row as { content_key?: unknown }).content_key;
    const key = typeof raw === "string" ? raw.trim() : "";
    if (!key) continue;
    if (needle && !key.toLowerCase().includes(needle)) continue;
    if (seen.has(key)) continue;
    seen.add(key);
    keys.push(key);
    if (keys.length >= limit) break;
  }
  return keys;
}

async function searchNoteContentKeys(
  query: string,
  limit: number,
  options: SearchReferenceOptions,
): Promise<string[]> {
  const params = new URLSearchParams({
    q: query.trim(),
    limit: String(Math.max(limit * 4, 50)),
  });
  if (options.vmName) params.set("vm_name", options.vmName);
  const res = await authFetch(
    `${API}/api/module/note/list?${params.toString()}`,
    options.signal ? { signal: options.signal } : undefined,
  );
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return noteContentKeysFromRows(await res.json(), query, limit);
}

/** Search one registered type. Notes use the note inventory and yield only
 * content_key paths; other types call `/api/reference/search`. */
export async function searchReferenceObjects(
  entityType: string,
  query: string,
  limit = 6,
  options: SearchReferenceOptions = {},
): Promise<ReferenceSearchResult> {
  if (entityType === "note") {
    const contentKeys = await searchNoteContentKeys(query, limit, options);
    return { kind: "note", contentKeys };
  }
  const params = new URLSearchParams({
    entity_type: entityType,
    q: query.trim(),
    limit: String(limit),
  });
  const res = await authFetch(
    `${API}/api/reference/search?${params.toString()}`,
    options.signal ? { signal: options.signal } : undefined,
  );
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const { items, total } = normalizeReferenceSearchPayload(await res.json(), limit);
  if (options.exactId) {
    const wanted = query.trim().toLowerCase();
    const exact = items.filter((item) => item.id.toLowerCase() === wanted);
    return { kind: "objects", items: exact, total: exact.length };
  }
  return { kind: "objects", items, total };
}
