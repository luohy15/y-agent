import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { MODES, type Mode, type ThemePrefs } from "../utils/theme";
import { LANGUAGES, useI18n, type Language } from "../i18n";
import { listAudioInputs, readInputDeviceId, writeInputDeviceId, type AudioInput } from "../utils/voiceInput";
import { useDiffWrap } from "../hooks/useDiffWrap";

interface SettingsModalProps {
  open: boolean;
  prefs: ThemePrefs;
  onModeChange: (mode: Mode) => void;
  onClose: () => void;
}

function MicrophoneField() {
  const { t } = useI18n();
  const [devices, setDevices] = useState<AudioInput[]>([]);
  const [deviceId, setDeviceId] = useState(() => readInputDeviceId(window.localStorage));
  const [unavailable, setUnavailable] = useState(false);

  useEffect(() => {
    const media = navigator.mediaDevices;
    let cancelled = false;
    const load = async () => {
      if (!media?.enumerateDevices) {
        if (!cancelled) setUnavailable(true);
        return;
      }
      try {
        const listed = await media.enumerateDevices();
        if (cancelled) return;
        setUnavailable(false);
        setDevices(listAudioInputs(listed));
      } catch {
        if (!cancelled) setUnavailable(true);
      }
    };
    void load();
    const onChange = () => { void load(); };
    media?.addEventListener("devicechange", onChange);
    return () => {
      cancelled = true;
      media?.removeEventListener("devicechange", onChange);
    };
  }, []);

  const known = devices.some((device) => device.deviceId === deviceId);
  return (
    <div>
      <label htmlFor="settings-microphone" className="block text-[13px] font-medium leading-snug text-sol-base1">{t("settings.microphone")}</label>
      <select
        id="settings-microphone"
        aria-label={t("settings.microphone")}
        value={deviceId}
        onChange={(event) => {
          const next = event.target.value;
          writeInputDeviceId(window.localStorage, next);
          setDeviceId(next);
        }}
        className="y-field mt-2 min-h-9 w-full rounded px-2 py-1.5 text-[15px] leading-snug"
      >
        <option value="">{t("settings.microphoneDefault")}</option>
        {devices.map((device) => (
          <option key={device.deviceId} value={device.deviceId}>{device.label}</option>
        ))}
        {deviceId && !known ? <option value={deviceId}>{t("settings.microphoneSaved")}</option> : null}
      </select>
      <p className="mt-1.5 text-[13px] leading-snug text-sol-base01">
        {unavailable
          ? t("settings.microphoneUnavailable")
          : t("settings.microphoneHint")}
      </p>
    </div>
  );
}

function DiffWrapField() {
  const { t } = useI18n();
  const { wrap, setWrap } = useDiffWrap();
  return (
    <div>
      <label htmlFor="settings-diff-wrap" className="flex items-start gap-2 text-[13px] font-medium leading-snug text-sol-base1">
        <input
          id="settings-diff-wrap"
          type="checkbox"
          checked={wrap}
          onChange={(event) => setWrap(event.target.checked)}
          className="accent-sol-blue mt-[1px] h-4 w-4 shrink-0"
        />
        <span>{t("settings.diffWrap")}</span>
      </label>
      <p className="mt-1.5 text-[13px] leading-snug text-sol-base01">{t("settings.diffWrapHint")}</p>
    </div>
  );
}

export default function SettingsModal({ open, prefs, onModeChange, onClose }: SettingsModalProps) {
  const { language, setLanguage, t } = useI18n();
  useEffect(() => {
    if (!open) return;
    const handler = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      onClose();
    };
    document.addEventListener("keydown", handler);
    return () => document.removeEventListener("keydown", handler);
  }, [open, onClose]);

  if (!open) return null;

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-title"
        className="w-full max-w-md max-h-full flex flex-col overflow-hidden bg-sol-base03 border border-sol-base01 rounded shadow-float"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="shrink-0 flex items-start justify-between gap-2.5 px-4 py-[13px] border-b border-sol-base02">
          <div>
            <h2 id="settings-title" className="text-sol-base1 text-[15px] font-semibold leading-snug">{t("settings.title")}</h2>
            <p className="mt-0.5 text-sol-base01 text-[13px] leading-snug">{t("settings.subtitle")}</p>
          </div>
          <button
            onClick={onClose}
            className="-mt-1.5 -mr-2 shrink-0 inline-flex h-9 w-9 items-center justify-center text-sol-base01 hover:text-sol-base1 hover:bg-sol-base02/60 rounded cursor-pointer"
            title={t("settings.close")}
            aria-label={t("settings.close")}
          >
            <svg className="w-[18px] h-[18px]" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <line x1="18" y1="6" x2="6" y2="18" /><line x1="6" y1="6" x2="18" y2="18" />
            </svg>
          </button>
        </div>
        <div className="flex-1 min-h-0 overflow-y-auto px-4 py-4 flex flex-col gap-[17px]">
          <div>
            <div className="text-[13px] font-medium leading-snug text-sol-base1">{t("settings.mode")}</div>
            <div role="radiogroup" aria-label={t("settings.mode")} className="grid grid-cols-3 gap-[3px] mt-2 rounded border border-sol-base02 p-1">
              {MODES.map((option) => {
                const active = option.value === prefs.mode;
                return (
                  <button
                    key={option.value}
                    role="radio"
                    aria-checked={active}
                    onClick={() => onModeChange(option.value)}
                    className={`min-h-9 rounded px-2 py-1.5 text-center text-[15px] leading-tight cursor-pointer transition-colors ${
                      active
                        ? "bg-sol-base02 text-sol-base1"
                        : "text-sol-base00 hover:bg-sol-base02 hover:text-sol-base1"
                    }`}
                  >
                    {t(`settings.theme.${option.value}`)}
                  </button>
                );
              })}
            </div>
          </div>
          <div>
            <label htmlFor="settings-language" className="block text-[13px] font-medium leading-snug text-sol-base1">{t("settings.language")}</label>
            <select
              id="settings-language"
              aria-label={t("settings.language")}
              value={language}
              onChange={(event) => setLanguage(event.target.value as Language)}
              className="y-field mt-2 min-h-9 w-full rounded px-2 py-1.5 text-[15px] leading-snug"
            >
              {LANGUAGES.map((value) => (
                <option key={value} value={value}>{t(`settings.language.${value}`)}</option>
              ))}
            </select>
            <p className="mt-1.5 text-[13px] leading-snug text-sol-base01">{t("settings.languageHint")}</p>
          </div>
          <DiffWrapField />
          <MicrophoneField />
        </div>
      </div>
    </div>,
    document.body,
  );
}
