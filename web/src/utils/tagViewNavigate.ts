// Host-side navigation for a `/<tag>` route chip. Mirrors the existing chat
// header tag identity action: an enabled module with the same slug opens its
// view; every other tag focuses the Tags detail through the host tag artifact
// intent (todo 4959). The host command owns the module-catalog check.
import { runHostCommand } from "../host/commands";

export function openTagView(tag: string): void {
  const value = tag.trim();
  if (!value) return;
  runHostCommand("tag.openView", { tag: value });
}
