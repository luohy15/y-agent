import { Activity, useRef, type ReactNode } from "react";

/** Mount children on first activation, then keep them mounted with React
 * `<Activity>` state/DOM preservation and paused effects while inactive
 * (todo 5083). A surface that was never shown mounts nothing. */
export function LazyActivity({ active, children }: { active: boolean; children: ReactNode }) {
  const mountedRef = useRef(active);
  if (active) mountedRef.current = true;
  return (
    <Activity mode={active ? "visible" : "hidden"}>
      {mountedRef.current ? children : null}
    </Activity>
  );
}
