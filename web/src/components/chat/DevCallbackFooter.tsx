import { useState } from "react";
import { useI18n } from "../../i18n";
import {
  callbackEvidenceLabel,
  truncateCallbackValue,
  verdictTone,
  type DevCallback,
  type VerdictTone,
} from "../../utils/devCallbackMarker";
import type { ResolveFileReference } from "./ChatMessagePresentation";

const VERDICT_STYLES: Record<VerdictTone, { icon: string; className: string }> = {
  success: { icon: "✓", className: "bg-sol-green/18 text-sol-green" },
  warning: { icon: "↺", className: "bg-sol-orange/18 text-sol-orange" },
  danger: { icon: "✕", className: "bg-sol-red/18 text-sol-red" },
  pending: { icon: "…", className: "bg-sol-yellow/18 text-sol-yellow" },
  other: { icon: "•", className: "bg-sol-base01/15 text-sol-base1" },
};

const CHIP_BASE = "inline-flex items-center rounded px-[6px] py-[2px] font-mono text-[11px] leading-[1.2] whitespace-nowrap";
const META_KEY = "text-[10.6px] leading-none text-sol-base01";
const META_ITEM = "inline-flex min-w-0 items-center gap-[4px]";

export interface DevCallbackFooterProps {
  callback: DevCallback;
  rawLine: string;
  standalone?: boolean;
  resolveFileReference?: ResolveFileReference;
  onOpenFile?: (path: string, line?: number) => void;
}

function MetaValue({ field, value }: { field: "candidate" | "worktree"; value: string }) {
  return (
    <span className={META_ITEM}>
      <span className={META_KEY}>{field}</span>
      <span
        data-testid={`dev-callback-${field}`}
        title={`${field}: ${value}`}
        className="inline-block max-w-full overflow-hidden text-ellipsis whitespace-nowrap rounded bg-sol-base01/14 px-[5px] py-[1.5px] text-[11px] leading-[1.2] text-sol-base1"
      >
        {truncateCallbackValue(value)}
      </span>
    </span>
  );
}

export default function DevCallbackFooter({
  callback,
  rawLine,
  standalone = false,
  resolveFileReference,
  onOpenFile,
}: DevCallbackFooterProps) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const tone = VERDICT_STYLES[verdictTone(callback.verdict)];
  const toggleLabel = open ? t("chat.callback.hideRaw") : t("chat.callback.showRaw");
  const resolvedEvidence = callback.evidence && resolveFileReference
    ? resolveFileReference(callback.evidence, { allowRelative: true })
    : null;
  const canOpenEvidence = Boolean(resolvedEvidence && onOpenFile);
  const evidenceLabel = callback.evidence ? callbackEvidenceLabel(callback.evidence) : "";
  return (
    <div
      data-testid="dev-callback"
      className={`rounded border border-sol-base01/16 text-[11.5px] leading-[1.45] ${standalone ? "mt-0 bg-sol-base02/40" : "mt-[7px] bg-sol-base03/55"}`}
    >
      <div className="relative flex items-center px-[7px] py-[6px]">
        <button
          type="button"
          data-testid="dev-callback-toggle"
          aria-expanded={open}
          aria-label={toggleLabel}
          title={toggleLabel}
          onClick={() => setOpen(!open)}
          className="absolute inset-0 rounded bg-transparent transition-colors hover:bg-sol-base01/9 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-cyan"
        />
        <span className="pointer-events-none relative flex min-w-0 flex-1 flex-wrap items-center gap-x-[7px] gap-y-[5px]">
          <span aria-hidden="true" className="inline-flex h-[14px] w-[14px] flex-none items-center justify-center text-sol-base01">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="block h-[13px] w-[13px]">
              <polyline points="9 10 4 15 9 20" />
              <path d="M20 4v7a4 4 0 0 1-4 4H4" />
            </svg>
          </span>
          <span data-testid="dev-callback-phase" className={`${CHIP_BASE} bg-sol-base01/18 font-medium text-sol-base1`}>
            {callback.phase}
          </span>
          <span data-testid="dev-callback-verdict" className={`${CHIP_BASE} gap-[4px] font-semibold ${tone.className}`}>
            <span aria-hidden="true" className="text-[10px] leading-none">{tone.icon}</span>
            {callback.verdict}
          </span>
          {callback.candidate && <MetaValue field="candidate" value={callback.candidate} />}
          {callback.worktree && <MetaValue field="worktree" value={callback.worktree} />}
          {callback.evidence && (
            <span className={META_ITEM}>
              <span className={META_KEY}>evidence</span>
              {canOpenEvidence ? (
                <button
                  type="button"
                  data-testid="dev-callback-evidence"
                  title={callback.evidence}
                  onClick={(event) => {
                    event.preventDefault();
                    event.stopPropagation();
                    if (resolvedEvidence) onOpenFile?.(resolvedEvidence.path, resolvedEvidence.line);
                  }}
                  className="pointer-events-auto inline-block max-w-full cursor-pointer overflow-hidden text-ellipsis whitespace-nowrap rounded bg-sol-cyan/12 px-[5px] py-[1.5px] font-mono text-[11px] font-medium leading-[1.2] text-sol-cyan transition-colors hover:bg-sol-cyan/22 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sol-cyan"
                >
                  {evidenceLabel}
                </button>
              ) : (
                <span
                  data-testid="dev-callback-evidence"
                  title={callback.evidence}
                  className="inline-block max-w-full cursor-default overflow-hidden text-ellipsis whitespace-nowrap rounded bg-sol-base01/10 px-[5px] py-[1.5px] font-mono text-[11px] font-medium leading-[1.2] text-sol-base0"
                >
                  {evidenceLabel}
                </span>
              )}
            </span>
          )}
          <span aria-hidden="true" className="ml-auto flex-none pl-[2px] text-[10px] leading-none text-sol-base01">
            {open ? "▴" : "▾"}
          </span>
        </span>
      </div>
      {open && (
        <pre
          data-testid="dev-callback-raw"
          className="mx-[6px] mb-[6px] whitespace-pre-wrap break-words rounded border border-sol-base01/14 bg-sol-base03/72 px-[7px] py-[5px] font-mono text-[10.8px] leading-[1.5] text-sol-base01"
        >
          {rawLine}
        </pre>
      )}
    </div>
  );
}
