// Per-link record tabs in the host workspace (todo 4774 D1).
// One tab per saved link row, keyed `link:<link_id>`: the link id is the
// stable row identity the Link module fetches and the tab label comes from the
// link title. The prefix keeps these tabs out of the ordinary file-path
// namespace (the same reason `ui:`, `diff:` and `artifact:` carry one); a raw
// URL cannot be the key because it collides with file paths, is not unique per
// link row (the same page can be saved twice) and is rewritten by
// normalization / resolve, while `link_id` never changes.
import type { LinkTabTarget } from "./linkNavigate";

export const LINK_TAB_PREFIX = "link:";
/** Title portion of a tab label; the disambiguating ` · <id>` suffix may make
 * the final label slightly longer. */
export const LINK_TAB_LABEL_MAX = 64;
/** Persisted metadata cap; oldest entries drop first. */
export const LINK_TAB_META_LIMIT = 200;
export const LINK_TAB_META_STORAGE_KEY = "host.linkTabMeta.v1";

const LINK_ID_RE = /^[A-Za-z0-9_-]{1,64}$/;

export interface LinkTabMeta {
  id: string;
  title: string | null;
  url: string | null;
  activityId: string | null;
  contentKey: string | null;
}

export interface LinkTabSibling {
  id: string;
  title?: string | null;
}

export function linkTabKey(linkId: string): string {
  return `${LINK_TAB_PREFIX}${linkId.trim()}`;
}

/** The link id behind a `link:<id>` tab key, or null for any other key. */
export function parseLinkTab(key: string): string | null {
  if (!key.startsWith(LINK_TAB_PREFIX)) return null;
  const id = key.slice(LINK_TAB_PREFIX.length).trim();
  return LINK_ID_RE.test(id) ? id : null;
}

export function linkTabMetaFromTarget(target: LinkTabTarget): LinkTabMeta {
  return {
    id: target.linkId,
    title: target.title?.trim() || null,
    url: target.url?.trim() || null,
    activityId: target.activityId,
    contentKey: target.contentKey,
  };
}

export function linkTabMetaFromUnknown(value: unknown): LinkTabMeta | null {
  if (!value || typeof value !== "object") return null;
  const raw = value as { id?: unknown; title?: unknown; url?: unknown; activityId?: unknown; contentKey?: unknown };
  const id = typeof raw.id === "string" ? raw.id.trim() : "";
  if (!LINK_ID_RE.test(id)) return null;
  const text = (input: unknown) => (typeof input === "string" && input.trim() ? input : null);
  return {
    id,
    title: text(raw.title),
    url: text(raw.url),
    activityId: text(raw.activityId),
    contentKey: text(raw.contentKey),
  };
}

/** Parse the persisted `linkTabs` list of a workspace payload into a map keyed
 * by tab key. Malformed entries are skipped, never failing the payload. */
export function linkTabMetaFromPayload(payload: unknown): Record<string, LinkTabMeta> {
  if (!payload || typeof payload !== "object") return {};
  const list = (payload as { linkTabs?: unknown }).linkTabs;
  if (!Array.isArray(list)) return {};
  return linkTabMetaMap(list);
}

export function linkTabMetaMap(list: readonly unknown[]): Record<string, LinkTabMeta> {
  const out: Record<string, LinkTabMeta> = {};
  for (const item of list.slice(-LINK_TAB_META_LIMIT)) {
    const meta = linkTabMetaFromUnknown(item);
    if (meta) out[linkTabKey(meta.id)] = meta;
  }
  return out;
}

/** Keep only the metadata of still-open link tabs, in tab order, capped at
 * LINK_TAB_META_LIMIT (oldest drop first). */
export function serializeLinkTabMeta(
  meta: Record<string, LinkTabMeta>,
  openTabs: readonly string[],
): LinkTabMeta[] {
  const out: LinkTabMeta[] = [];
  for (const key of openTabs) {
    const entry = meta[key];
    if (entry) out.push(entry);
  }
  return out.slice(-LINK_TAB_META_LIMIT);
}

/** Cap the live metadata map at LINK_TAB_META_LIMIT, dropping the oldest
 * inserted entries. */
export function capLinkTabMeta(meta: Record<string, LinkTabMeta>): Record<string, LinkTabMeta> {
  const keys = Object.keys(meta);
  if (keys.length <= LINK_TAB_META_LIMIT) return meta;
  const keep = new Set(keys.slice(-LINK_TAB_META_LIMIT));
  return Object.fromEntries(keys.filter((key) => keep.has(key)).map((key) => [key, meta[key]]));
}

export function readStoredLinkTabMeta(storage: Pick<Storage, "getItem">): Record<string, LinkTabMeta> {
  try {
    const raw = storage.getItem(LINK_TAB_META_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as unknown;
    return Array.isArray(parsed) ? linkTabMetaMap(parsed) : {};
  } catch {
    return {};
  }
}

export function writeStoredLinkTabMeta(
  storage: Pick<Storage, "setItem" | "removeItem">,
  meta: Record<string, LinkTabMeta>,
  openTabs: readonly string[],
): void {
  try {
    const list = serializeLinkTabMeta(meta, openTabs);
    if (list.length === 0) storage.removeItem(LINK_TAB_META_STORAGE_KEY);
    else storage.setItem(LINK_TAB_META_STORAGE_KEY, JSON.stringify(list));
  } catch {
    // Private mode or quota: the server workspace payload still carries them.
  }
}

function flatTitle(title: string): string {
  return title.replace(/\s+/g, " ").trim();
}

function truncatedTitle(title: string): string {
  const flat = flatTitle(title);
  if (flat.length <= LINK_TAB_LABEL_MAX) return flat;
  return `${flat.slice(0, LINK_TAB_LABEL_MAX - 1)}…`;
}

/** Tab label: the link title (whitespace-collapsed, truncated with `…`), or
 * the link id when no title is known. Two open tabs whose titles render the
 * same get their id appended so they stay distinguishable. */
export function linkTabLabel(
  id: string,
  title: string | null | undefined,
  siblings: Iterable<LinkTabSibling> = [],
): string {
  const base = title?.trim() ? truncatedTitle(title) : id;
  let clash = false;
  for (const sibling of siblings) {
    if (sibling.id === id) continue;
    const siblingBase = sibling.title?.trim() ? truncatedTitle(sibling.title) : sibling.id;
    if (siblingBase === base) {
      clash = true;
      break;
    }
  }
  return clash ? `${base} · ${id}` : base;
}

/** Full-title tooltip for a link tab (title plus the id it belongs to). */
export function linkTabTitle(id: string, title: string | null | undefined): string {
  const flat = title?.trim() ? flatTitle(title) : "";
  return flat ? `${flat} · ${id}` : id;
}
