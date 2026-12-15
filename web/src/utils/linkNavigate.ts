// Host-side navigation into the Link module (todo 3708 A2, todo 4774, todo 4797).
// One live authority: a latched intent. `link` means "show this one record";
// `link-list` means "show the link list" (the aggregate `ui:link` tab) with
// its source / author filter state (todo 4797). Todo 4774: a payload carrying
// a `linkId` opens a record tab (`link:<id>`, `utils/linkTab.ts`); any other
// payload keeps the aggregate tab but still shows that one record through the
// detail intent. The module no longer falls back to a localStorage selection,
// so nothing is written there.
import { artifactTabKey } from "../host/artifacts";
import { setArtifactIntent } from "../host/intents";
import { linkTabKey, parseLinkTab } from "./linkTab";

export type LinkListSource = "rss" | null;
export type LinkListNotice = "rss-moved" | null;

export interface LinkIntent {
  kind: "link";
  activityId: string | null;
  linkId: string | null;
  contentKey: string | null;
  nonce: number;
}

/** Focus intent for the link browser list (todo 4774 D3, extended by todo
 * 4797 with the unified RSS source / author filters and moved notice). */
export interface LinkListIntent {
  kind: "link-list";
  source: LinkListSource;
  authorId: string | null;
  notice: LinkListNotice;
  nonce: number;
}

/** Parsed `link.openList` payload. `reset` clears every list dimension (All
 * links / Clear all); omitted filter fields mean the default "all" state. */
export interface LinkListPayload {
  source: LinkListSource;
  authorId: string | null;
  notice: LinkListNotice;
  reset: boolean;
}

export interface LinkPayload {
  activityId: string | null;
  linkId: string | null;
  contentKey: string | null;
  /** Display / search metadata carried by `link.open`; never required. */
  title?: string | null;
  url?: string | null;
}

/** Payload for one record tab, after the link id passed validation. */
export interface LinkTabTarget {
  linkId: string;
  activityId: string | null;
  contentKey: string | null;
  title: string | null;
  url: string | null;
}

function optionalString(payload: Record<string, unknown>, field: string): string | null | undefined {
  const value = payload[field];
  if (value === undefined || value === null) return null;
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  if (!trimmed) return undefined;
  return trimmed;
}

/** Validate a `link.openList` payload. Unknown keys are ignored; a wrong type
 * or an unknown `source` / `notice` value makes the whole payload invalid
 * (returns null) so the tab is not opened. `authorId` forces `source: "rss"`;
 * `reset: true` clears source, author and notice. */
export function linkListPayloadFromPayload(payload: unknown): LinkListPayload | null {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return null;
  const raw = payload as Record<string, unknown>;

  let source: LinkListSource = null;
  if (raw.source !== undefined && raw.source !== null) {
    if (raw.source !== "rss") return null;
    source = "rss";
  }

  const authorId = optionalString(raw, "authorId");
  if (authorId === undefined) return null;

  let notice: LinkListNotice = null;
  if (raw.notice !== undefined && raw.notice !== null) {
    if (raw.notice !== "rss-moved") return null;
    notice = "rss-moved";
  }

  let reset = false;
  if (raw.reset !== undefined) {
    if (typeof raw.reset !== "boolean") return null;
    reset = raw.reset;
  }

  if (authorId) source = "rss";
  if (reset) {
    source = null;
    notice = null;
  }
  return { source, authorId: reset ? null : authorId, notice, reset };
}

/** Validate an already-latched `link` intent as a link-list intent. Returns
 * null for a record intent or any malformed value. */
export function linkListIntentFrom(value: unknown): LinkListIntent | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const raw = value as Partial<LinkListIntent>;
  if (raw.kind !== "link-list") return null;
  const authorId = optionalString(raw as Record<string, unknown>, "authorId");
  if (authorId === undefined) return null;
  const source = authorId || raw.source === "rss" ? "rss" : null;
  const notice = raw.notice === "rss-moved" ? "rss-moved" : null;
  const nonce = typeof raw.nonce === "number" && Number.isFinite(raw.nonce) ? raw.nonce : 0;
  return { kind: "link-list", source, authorId, notice, nonce };
}

/** The default aggregate list intent: every source/author, no moved notice. */
export function defaultLinkListIntent(now: () => number = Date.now): LinkListIntent {
  return { kind: "link-list", source: null, authorId: null, notice: null, nonce: now() };
}

/** Latch the unified-list intent, then open or activate `ui:link`. Latching
 * first means the generic `ui:link` opener sees an existing link-list intent
 * and leaves it untouched (todo 4797). */
export function openLinkList(
  payload: LinkListPayload,
  handleOpenFile: (path: string) => void,
  now: () => number = Date.now,
): void {
  setArtifactIntent("link", {
    kind: "link-list",
    source: payload.authorId ? "rss" : payload.source,
    authorId: payload.authorId,
    notice: payload.notice,
    nonce: now(),
  } satisfies LinkListIntent);
  handleOpenFile(artifactTabKey("link"));
}

/** `link.openList` body. Invalid payloads are ignored; no tab is opened. */
export function handleLinkOpenList(
  payload: unknown,
  handleOpenFile: (path: string) => void,
): void {
  const parsed = linkListPayloadFromPayload(payload);
  if (!parsed) return;
  openLinkList(parsed, handleOpenFile);
}

/** `{activityId?, linkId?, contentKey?}` from a host-command payload. Needs
 * at least one nonempty ID string (`activityId` or `linkId`); `contentKey`
 * alone is not a valid target. Returns null when invalid. */
export function linkPayloadFromPayload(payload: unknown): LinkPayload | null {
  if (!payload || typeof payload !== "object") return null;
  const { activityId, linkId, contentKey, title, url } = payload as {
    activityId?: unknown;
    linkId?: unknown;
    contentKey?: unknown;
    title?: unknown;
    url?: unknown;
  };
  const a = typeof activityId === "string" ? activityId.trim() : "";
  const l = typeof linkId === "string" ? linkId.trim() : "";
  const c = typeof contentKey === "string" ? contentKey.trim() : "";
  if (!a && !l) return null;
  return {
    activityId: a || null,
    linkId: l || null,
    contentKey: c || null,
    title: typeof title === "string" ? title : null,
    url: typeof url === "string" ? url : null,
  };
}

/** A record-tab target when the payload carries a usable link id. */
export function linkTabTargetFromPayload(payload: LinkPayload): LinkTabTarget | null {
  if (!payload.linkId || !parseLinkTab(linkTabKey(payload.linkId))) return null;
  return {
    linkId: payload.linkId,
    activityId: payload.activityId,
    contentKey: payload.contentKey,
    title: payload.title ?? null,
    url: payload.url ?? null,
  };
}

/** Latch this record's detail intent, then open the aggregate `ui:link` tab.
 * Order is the semantics (todo 4774 D3): opening the tab first latches the
 * `link-list` intent, and the detail intent set afterwards is what a payload
 * without a link id shows. */
export function openLink(
  payload: LinkPayload,
  handleOpenFile: (path: string) => void,
): void {
  const { activityId, linkId, contentKey } = payload;
  if (!activityId && !linkId) return;
  handleOpenFile(artifactTabKey("link"));
  setArtifactIntent("link", {
    kind: "link",
    activityId,
    linkId,
    contentKey,
    nonce: Date.now(),
  } satisfies LinkIntent);
}

/** `link.open` body. Invalid payloads are ignored; the tab is not opened.
 * A payload with a link id goes to `openLinkTab` (record tab); anything else
 * keeps the legacy aggregate-tab path. */
export function handleLinkOpen(
  payload: unknown,
  handleOpenFile: (path: string) => void,
  openLinkTab?: (target: LinkTabTarget) => void,
): void {
  const parsed = linkPayloadFromPayload(payload);
  if (!parsed) return;
  if (openLinkTab) {
    const target = linkTabTargetFromPayload(parsed);
    if (target) {
      openLinkTab(target);
      return;
    }
  }
  openLink(parsed, handleOpenFile);
}
