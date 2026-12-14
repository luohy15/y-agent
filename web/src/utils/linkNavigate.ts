// Host-side navigation into the Link module (todo 3708 A2).
// One live authority: a latched `{ kind: "link", activityId, linkId,
// contentKey, nonce }` intent. Both module surfaces consume it; the three
// `selectedLink*` keys stay the reload fallback (existing legacy behavior).
// Todo 4774: a payload carrying a `linkId` opens a record tab (`link:<id>`,
// `utils/linkTab.ts`) instead of the aggregate `ui:link` tab; the legacy latch
// stays only for payloads without a link id (older module build, entity links).
import { artifactTabKey } from "../host/artifacts";
import { setArtifactIntent } from "../host/intents";
import { linkTabKey, parseLinkTab } from "./linkTab";

export const SELECTED_LINK_ID_KEY = "selectedLinkId";
export const SELECTED_LINK_LINK_ID_KEY = "selectedLinkLinkId";
export const SELECTED_LINK_CONTENT_KEY_KEY = "selectedLinkContentKey";

export interface LinkIntent {
  kind: "link";
  activityId: string | null;
  linkId: string | null;
  contentKey: string | null;
  nonce: number;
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

/** Persist the three reload-fallback keys, latch the intent, then open `ui:link`. */
export function openLink(
  payload: LinkPayload,
  handleOpenFile: (path: string) => void,
): void {
  const { activityId, linkId, contentKey } = payload;
  if (!activityId && !linkId) return;
  try {
    if (activityId) localStorage.setItem(SELECTED_LINK_ID_KEY, activityId);
    else localStorage.removeItem(SELECTED_LINK_ID_KEY);
    if (linkId) localStorage.setItem(SELECTED_LINK_LINK_ID_KEY, linkId);
    else localStorage.removeItem(SELECTED_LINK_LINK_ID_KEY);
    if (contentKey) localStorage.setItem(SELECTED_LINK_CONTENT_KEY_KEY, contentKey);
    else localStorage.removeItem(SELECTED_LINK_CONTENT_KEY_KEY);
  } catch { /* private mode / quota — the latched intent still navigates */ }
  setArtifactIntent("link", {
    kind: "link",
    activityId,
    linkId,
    contentKey,
    nonce: Date.now(),
  } satisfies LinkIntent);
  handleOpenFile(artifactTabKey("link"));
}

/** The last legacy `ui:link` selection, as a record-tab target (todo 4774 D2
 * restore migration). Null when that legacy surface had no link id. */
export function storedLinkTabTarget(): LinkTabTarget | null {
  try {
    const linkId = localStorage.getItem(SELECTED_LINK_LINK_ID_KEY)?.trim() ?? "";
    if (!linkId) return null;
    const activityId = localStorage.getItem(SELECTED_LINK_ID_KEY)?.trim() ?? "";
    const contentKey = localStorage.getItem(SELECTED_LINK_CONTENT_KEY_KEY)?.trim() ?? "";
    return linkTabTargetFromPayload({
      activityId: activityId || null,
      linkId,
      contentKey: contentKey || null,
    });
  } catch {
    return null;
  }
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
