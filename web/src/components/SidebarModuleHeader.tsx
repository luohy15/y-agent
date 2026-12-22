import TabRefreshButton from "./shell/TabRefreshButton";

/** Left-sidebar module panel header row (todo 4959). Rendered for every
 * module panel; `fullViewLabel` is non-null only when the module exports a
 * detail surface. */
export default function SidebarModuleHeader({
  label,
  fullViewLabel,
  tagModuleAvailable,
  canRefresh,
  openingChat,
  refreshing,
  contextLabel,
  chatLabel,
  refreshLabel,
  onOpenFullView,
  onOpenContext,
  onOpenChat,
  onPrefetchChat,
  onRefresh,
}: {
  label: string;
  fullViewLabel: string | null;
  tagModuleAvailable: boolean;
  canRefresh: boolean;
  openingChat: boolean;
  refreshing: boolean;
  contextLabel: string;
  chatLabel: string;
  refreshLabel: string;
  onOpenFullView: () => void;
  onOpenContext: () => void;
  onOpenChat: () => void;
  onPrefetchChat?: () => void;
  onRefresh: () => void;
}) {
  return (
    <div className="p-2 border-b border-sol-base02 shrink-0 flex items-center">
      {fullViewLabel ? (
        <button
          onClick={onOpenFullView}
          className="flex-1 min-w-0 flex items-center justify-center gap-2 px-3 py-1.5 rounded text-xs text-sol-base1 bg-sol-base02 hover:bg-sol-base01/20 cursor-pointer"
          title={fullViewLabel}
        >
          <svg className="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M15 3h6v6" /><path d="M10 14L21 3" /><path d="M21 14v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5" />
          </svg>
          <span className="truncate">{fullViewLabel}</span>
        </button>
      ) : (
        <span
          className="flex-1 min-w-0 truncate px-3 py-1.5 text-xs text-sol-base1"
          title={label}
        >
          {label}
        </span>
      )}
      {tagModuleAvailable && (
        <button
          type="button"
          onClick={onOpenContext}
          title={contextLabel}
          className="ml-2 shrink-0 cursor-pointer rounded px-1.5 py-0.5 text-[0.7rem] bg-sol-blue/20 text-sol-blue hover:bg-sol-blue/30"
        >
          {contextLabel}
        </button>
      )}
      <button
        type="button"
        onClick={onOpenChat}
        onPointerEnter={onPrefetchChat}
        onFocus={onPrefetchChat}
        disabled={openingChat}
        title={chatLabel}
        className="ml-2 shrink-0 cursor-pointer rounded px-1.5 py-0.5 text-[0.7rem] bg-sol-blue/20 text-sol-blue hover:bg-sol-blue/30 disabled:opacity-50"
      >
        {chatLabel}
      </button>
      {canRefresh && (
        <TabRefreshButton title={refreshLabel} spinning={refreshing} onClick={onRefresh} />
      )}
    </div>
  );
}
