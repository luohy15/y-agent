import { useState } from "react";
import { useI18n } from "../../i18n";
import { HANDOFF_MARKER_TOKENS, type HandoffMarker } from "../../utils/handoffMarker";

// One collapsed marker for the machine handoff text a stored message carries
// (todo 4673). It reads as a timeline event, not a user turn: the model already
// saw the raw text, this only stops it from looking like something the user
// typed. Expanded detail is the stored marker line verbatim.
export default function HandoffTip({ markers }: { markers: HandoffMarker[] }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  if (!markers.length) return null;
  const detail = markers.map((marker) => `${HANDOFF_MARKER_TOKENS[marker.kind]}${marker.detail}`).join("\n");
  return (
    <div className="mb-1 flex flex-col items-start gap-1" data-testid="handoff-tip">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        aria-label={open ? t("chat.handoff.hideDetail") : t("chat.handoff.showDetail")}
        title={open ? t("chat.handoff.hideDetail") : t("chat.handoff.showDetail")}
        className="inline-flex items-center gap-1 rounded-full border border-sol-base02 px-2 py-0.5 text-xs text-sol-base01 hover:border-sol-base01 hover:text-sol-base1 cursor-pointer"
      >
        <span aria-hidden="true">⇄</span>
        <span>{t("chat.handoff.label")}</span>
        <span aria-hidden="true" className="font-mono">{open ? "▴" : "▾"}</span>
      </button>
      {open && (
        <pre className="max-w-full overflow-x-auto whitespace-pre-wrap break-words rounded bg-sol-base02 px-2 py-1 font-mono text-xs text-sol-base01" data-testid="handoff-tip-detail">{detail}</pre>
      )}
    </div>
  );
}
