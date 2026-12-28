/**
 * Quiet selection outline for the sidebar currently targeted by Apple Ctrl+R
 * (todo 5158). It sits above panel content and never intercepts pointer events.
 */
export default function RefreshRegionSelection({ visible }: { visible: boolean }) {
  if (!visible) return null;
  return (
    <div
      aria-hidden="true"
      data-refresh-region-selected=""
      className="pointer-events-none absolute inset-0 z-30 ring-1 ring-inset ring-sol-blue/40"
    />
  );
}
