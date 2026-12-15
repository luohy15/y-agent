// Host-side navigation into RSS (todo 3708 A2). Todo 4797 retired the
// standalone RSS detail tab: `rss.open` now redirects to the unified link
// list (`link.openList`) with the RSS source filter, the requested feed as
// author (omitted for `__all_rss__` / null) and the `rss-moved` notice.
import { openLinkList, type LinkListPayload } from "./linkNavigate";

export interface RssPayload {
  feedId: string | null;
  label: string | null;
}

/** The legacy "All feeds" sentinel the retired RSS module sent. */
export const ALL_RSS_FEEDS_ID = "__all_rss__";

/** `{feedId?, label?}` from a host-command payload. `feedId` may be a
 * nonempty string or `null` (Clear); any other shape is invalid. */
export function rssPayloadFromPayload(payload: unknown): RssPayload | null {
  if (!payload || typeof payload !== "object") return null;
  const { feedId, label } = payload as { feedId?: unknown; label?: unknown };
  if (feedId !== null && typeof feedId !== "string") return null;
  const f = typeof feedId === "string" ? feedId.trim() : null;
  if (feedId !== null && !f) return null;
  const l = typeof label === "string" ? label.trim() : "";
  return { feedId: f, label: l || null };
}

/** Redirect a legacy `rss.open` payload to the unified link list. An invalid
 * payload is ignored; no tab is opened. */
export function handleRssOpen(
  payload: unknown,
  handleOpenFile: (path: string) => void,
): void {
  const parsed = rssPayloadFromPayload(payload);
  if (!parsed) return;
  const authorId = parsed.feedId && parsed.feedId !== ALL_RSS_FEEDS_ID ? parsed.feedId : null;
  const target: LinkListPayload = {
    source: "rss",
    authorId,
    notice: "rss-moved",
    reset: false,
  };
  openLinkList(target, handleOpenFile);
}
