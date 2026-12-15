import type React from "react";

export const PANEL_RESIZE_CLASS = "y-panel-resizing";

export interface PanelResizeOptions {
  /** Pointer axis that drives the panel dimension. */
  axis: "x" | "y";
  /** +1 when moving the pointer forward grows the panel, -1 when it shrinks. */
  sign?: 1 | -1;
  min: number;
  max: number;
  /** Panel dimension at pointerdown. */
  start: number;
  onResize: (next: number) => void;
  onStart?: () => void;
  onEnd?: () => void;
}

let activeCleanup: (() => void) | null = null;

/**
 * Shared host panel resize drag (todos 4793): tracks pointermove on the parent
 * document while `body.y-panel-resizing` disables iframe pointer events, and
 * restores the body state on pointerup / pointercancel / window blur.
 */
export function startPanelResize(event: React.PointerEvent, options: PanelResizeOptions): void {
  event.preventDefault();
  activeCleanup?.();

  const { axis, sign = 1, min, max, start, onResize, onStart, onEnd } = options;
  const origin = axis === "x" ? event.clientX : event.clientY;

  let finished = false;
  const onMove = (ev: PointerEvent) => {
    const delta = (axis === "x" ? ev.clientX : ev.clientY) - origin;
    const next = Math.max(min, Math.min(max, start + sign * delta));
    onResize(next);
  };
  const finish = () => {
    if (finished) return;
    finished = true;
    document.removeEventListener("pointermove", onMove);
    document.removeEventListener("pointerup", finish);
    document.removeEventListener("pointercancel", finish);
    window.removeEventListener("blur", finish);
    document.body.classList.remove(PANEL_RESIZE_CLASS);
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
    activeCleanup = null;
    onEnd?.();
  };
  activeCleanup = finish;

  document.addEventListener("pointermove", onMove);
  document.addEventListener("pointerup", finish);
  document.addEventListener("pointercancel", finish);
  window.addEventListener("blur", finish);
  document.body.classList.add(PANEL_RESIZE_CLASS);
  document.body.style.cursor = axis === "x" ? "col-resize" : "row-resize";
  document.body.style.userSelect = "none";
  onStart?.();
}
