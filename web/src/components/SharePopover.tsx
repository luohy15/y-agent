import { useState, useEffect, useRef, type ReactNode } from "react";
import { useI18n } from "../i18n";

export type ShareMode = "public" | "generate" | "custom";

interface CreateResult {
  share_id: string;
  password?: string;
}

export interface ExistingShare {
  share_id: string;
  has_password: boolean;
  selection?: Partial<Record<"chat_ids" | "note_ids" | "link_ids", string[]>> | null;
}

interface SharePopoverProps {
  onCreate: (opts: { password?: string; generate_password?: boolean }) => Promise<CreateResult>;
  buildUrl: (shareId: string) => string;
  buttonClassName?: string;
  buttonLabel?: string;
  align?: "left" | "right";
  // Render the trigger as an icon button (title / aria-label carry the state text).
  iconOnly?: boolean;
  existingShare?: ExistingShare | null;
  onRefresh?: () => Promise<unknown>;
  onDelete?: (shareId: string) => Promise<void>;
  extra?: ReactNode;
  ownerPanel?: ReactNode;
  hasGrants?: boolean;
}

export default function SharePopover({ onCreate, buildUrl, buttonClassName, buttonLabel, align = "right", iconOnly = false, existingShare, onRefresh, onDelete, extra, ownerPanel, hasGrants }: SharePopoverProps) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<ShareMode>("public");
  const [customPassword, setCustomPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<"idle" | "copied" | "error" | "deleted" | "refreshed">("idle");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    window.addEventListener("mousedown", onDown);
    return () => window.removeEventListener("mousedown", onDown);
  }, [open]);

  useEffect(() => {
    if (!open) setConfirmDelete(false);
  }, [open]);

  const doShare = async () => {
    if (busy) return;
    if (mode === "custom" && !customPassword.trim()) return;
    setBusy(true);
    setStatus("idle");
    try {
      const opts =
        mode === "public" ? {} :
        mode === "generate" ? { generate_password: true } :
        { password: customPassword };
      const result = await onCreate(opts);
      const base = buildUrl(result.share_id);
      const password = result.password ?? (mode === "custom" ? customPassword : undefined);
      const url = password ? `${base}?p=${encodeURIComponent(password)}` : base;
      await navigator.clipboard.writeText(url);
      setStatus("copied");
      setTimeout(() => { setOpen(false); setStatus("idle"); }, 1500);
    } catch {
      setStatus("error");
      setTimeout(() => setStatus("idle"), 1500);
    } finally {
      setBusy(false);
    }
  };

  const doCopyExisting = async () => {
    if (!existingShare) return;
    try {
      await navigator.clipboard.writeText(buildUrl(existingShare.share_id));
      setStatus("copied");
      setTimeout(() => setStatus("idle"), 1500);
    } catch {
      setStatus("error");
      setTimeout(() => setStatus("idle"), 1500);
    }
  };

  const doRefresh = async () => {
    if (!existingShare || !onRefresh || busy) return;
    setBusy(true);
    setStatus("idle");
    try {
      await onRefresh();
      setStatus("refreshed");
      setTimeout(() => setStatus("idle"), 1500);
    } catch {
      setStatus("error");
      setTimeout(() => setStatus("idle"), 1500);
    } finally {
      setBusy(false);
    }
  };

  const doDelete = async () => {
    if (!existingShare || !onDelete || busy) return;
    setBusy(true);
    setStatus("idle");
    try {
      await onDelete(existingShare.share_id);
      setStatus("deleted");
      setConfirmDelete(false);
      setTimeout(() => { setOpen(false); setStatus("idle"); }, 1500);
    } catch {
      setStatus("error");
      setTimeout(() => setStatus("idle"), 1500);
    } finally {
      setBusy(false);
    }
  };

  const label = status === "copied" ? t("share.copiedBang")
    : status === "error" ? t("share.error")
    : status === "deleted" ? t("share.deleted")
    : status === "refreshed" ? t("share.refreshed")
    : existingShare ? t("share.shared")
    : buttonLabel ?? t("share.share");
  const stateCls =
    status === "copied" ? "bg-sol-green/20 text-sol-green" :
    status === "error" ? "bg-sol-red/20 text-sol-red" :
    status === "deleted" ? "bg-sol-base02 text-sol-base01" :
    status === "refreshed" ? "bg-sol-green/20 text-sol-green" :
    existingShare ? "bg-sol-green/10 text-sol-green" :
    "";
  const iconLabel = status === "copied" ? t("share.copied")
    : status === "error" ? t("share.failed")
    : status === "deleted" ? t("share.unshared")
    : status === "refreshed" ? t("share.refreshed")
    : existingShare ? t("share.shared")
    : t("share.share");
  const iconStateCls =
    status === "copied" || status === "refreshed" || (status === "idle" && existingShare) ? "text-sol-green" :
    status === "error" ? "text-sol-red" :
    "text-sol-base01 hover:text-sol-base0";

  return (
    <div className="relative inline-block" ref={ref}>
      {iconOnly ? (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className={`${buttonClassName ?? ""} ${hasGrants ? "text-sol-green" : iconStateCls}`}
          title={hasGrants ? t("share.shared") : iconLabel}
          aria-label={hasGrants ? t("share.shared") : iconLabel}
          aria-haspopup="dialog"
          aria-expanded={open}
        >
          <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <circle cx="18" cy="5" r="3" />
            <circle cx="6" cy="12" r="3" />
            <circle cx="18" cy="19" r="3" />
            <line x1="8.59" y1="13.51" x2="15.42" y2="17.49" />
            <line x1="15.41" y1="6.51" x2="8.59" y2="10.49" />
          </svg>
        </button>
      ) : (
        <button
          onClick={() => setOpen((v) => !v)}
          className={buttonClassName ? `${buttonClassName} ${stateCls}` : stateCls}
        >
          {label}
        </button>
      )}
      {open && (
        <div role="dialog" aria-label={t("share.share")} className={`${ownerPanel ? "y-share-popover overflow-hidden p-0" : `absolute ${align === "left" ? "left-0" : "right-0"} top-full w-64 p-2`} mt-1 z-20 bg-sol-base03 border border-sol-base02 rounded shadow-float text-xs`}>
          {ownerPanel ?? (existingShare ? (
            <>
              <div className="text-sol-base01 mb-1.5">{t("share.currentlyShared")}</div>
              <div className="bg-sol-base02/50 rounded px-2 py-1 mb-2 font-mono text-[0.65rem] text-sol-base0 break-all">
                {buildUrl(existingShare.share_id)}
                {existingShare.has_password && <span className="ml-1 text-sol-base01">[password]</span>}
              </div>
              <div className="flex gap-1">
                <button
                  onClick={doCopyExisting}
                  disabled={busy}
                  className="flex-1 px-2 py-1 bg-sol-blue text-sol-base03 rounded font-semibold text-xs cursor-pointer disabled:opacity-50"
                >
                  {t("share.copyLink")}
                </button>
                {onRefresh && (
                  <button
                    onClick={doRefresh}
                    disabled={busy}
                    className="flex-1 px-2 py-1 bg-sol-base02 text-sol-cyan rounded text-xs cursor-pointer disabled:opacity-50"
                  >
                    {busy ? "..." : t("share.refresh")}
                  </button>
                )}
                {onDelete && (
                  confirmDelete ? (
                    <button
                      onClick={doDelete}
                      disabled={busy}
                      className="flex-1 px-2 py-1 bg-sol-red text-sol-base03 rounded font-semibold text-xs cursor-pointer disabled:opacity-50"
                      title={t("share.confirmHint")}
                    >
                      {busy ? "..." : t("share.confirm")}
                    </button>
                  ) : (
                    <button
                      onClick={() => setConfirmDelete(true)}
                      disabled={busy}
                      className="flex-1 px-2 py-1 bg-sol-base02 text-sol-red rounded text-xs cursor-pointer disabled:opacity-50"
                      title={t("share.unshareHint")}
                    >
                      {t("share.unshare")}
                    </button>
                  )
                )}
              </div>
              {confirmDelete && (
                <div className="mt-1 text-[0.6rem] text-sol-base01">{t("share.url404")}</div>
              )}
            </>
          ) : (
            <>
              <div className="text-sol-base01 mb-1.5">{t("share.shareAs")}</div>
              <label className="flex items-center gap-2 py-0.5 cursor-pointer">
                <input type="radio" name="share-mode" checked={mode === "public"} onChange={() => setMode("public")} />
                <span className="text-sol-base0">{t("share.publicLink")}</span>
              </label>
              <label className="flex items-center gap-2 py-0.5 cursor-pointer">
                <input type="radio" name="share-mode" checked={mode === "generate"} onChange={() => setMode("generate")} />
                <span className="text-sol-base0">{t("share.generatePassword")}</span>
              </label>
              <label className="flex items-center gap-2 py-0.5 cursor-pointer">
                <input type="radio" name="share-mode" checked={mode === "custom"} onChange={() => setMode("custom")} />
                <span className="text-sol-base0">{t("share.customPassword")}</span>
              </label>
              {mode === "custom" && (
                <input
                  type="text"
                  value={customPassword}
                  onChange={(e) => setCustomPassword(e.target.value)}
                  placeholder={t("share.passwordPlaceholder")}
                  className="mt-1 w-full px-2 py-1 bg-sol-base02 text-sol-base1 rounded text-xs outline-none"
                />
              )}
              {extra}
              <button
                onClick={doShare}
                disabled={busy || (mode === "custom" && !customPassword.trim())}
                className="mt-2 w-full px-2 py-1 bg-sol-blue text-sol-base03 rounded font-semibold text-xs cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {busy ? "..." : t("share.copyLink")}
              </button>
            </>
          ))}
        </div>
      )}
    </div>
  );
}
