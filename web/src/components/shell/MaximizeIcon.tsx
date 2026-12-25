/** Shared maximize / restore icon for desktop header and mobile fullscreen toggle. */
export default function MaximizeIcon({ maximized, className = "w-4 h-4" }: { maximized: boolean; className?: string }) {
  return maximized ? (
    <svg className={className} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1" aria-hidden="true">
      <polyline points="14,6 10,6 10,2" />
      <line x1="14" y1="2" x2="10" y2="6" />
      <polyline points="2,10 6,10 6,14" />
      <line x1="2" y1="14" x2="6" y2="10" />
    </svg>
  ) : (
    <svg className={className} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1" aria-hidden="true">
      <polyline points="10,2 14,2 14,6" />
      <line x1="9" y1="7" x2="14" y2="2" />
      <polyline points="6,14 2,14 2,10" />
      <line x1="7" y1="9" x2="2" y2="14" />
    </svg>
  );
}
