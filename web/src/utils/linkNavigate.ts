// Host-side navigation into the Link module (todo 3708 A2, todo 4774).
// One live authority: a latched intent. `link` means "show this one record";
// `link-list` means "show the link list" (the aggregate `ui:link` tab).
// Todo 4774: a payload carrying a `linkId` opens a record tab (`link:<id>`,
// `utils/linkTab.ts`); any other payload keeps the aggregate tab but still
// shows that one record through the detail intent. The module no longer falls
// back to a localStorage selection, so nothing is written there.
import { artifactTabKey } from "../host/artifacts";
import { setArtifactIntent } from "../host/intents";
import { linkTabKey, parseLinkTab } from "./linkTab";

export interface LinkIntent {
  kind: "link";
  activityId: string | null;
  linkId: string | null;
  contentKey: string | null;
  nonce: number;
}

/** Focus intent for the link browser list (todo 4774 D3). */
export interface LinkListIntent {
  kind: "link-list";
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
