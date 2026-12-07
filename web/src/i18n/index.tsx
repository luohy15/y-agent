// Host-owned web i18n runtime (plan-4653, contract v36).
//
// One flat catalog per language, one provider, one hook. Modules consume
// `useI18n` / `t` through `@y/host`; they never ship their own catalogs, so a
// missing translation is visible to the host instead of silently duplicated.
// The fallback chain is `zhs -> en -> key`, and a key missing from both
// catalogs is recorded once in `window.__y_i18n_missing` (a static parity check
// between the two catalogs is the release gate; this is the runtime backstop).
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useAuth } from "../hooks/useAuth";
import { useUserPreference } from "../hooks/useUserPreference";
import en from "./en.json";
import zhs from "./zhs.json";

export const LANGUAGES = ["en", "zhs"] as const;
export type Language = (typeof LANGUAGES)[number];
export const DEFAULT_LANGUAGE: Language = "en";

/** The `user_preference` key that owns the one language source. */
export const LANGUAGE_PREFERENCE_KEY = "language";

/**
 * Legacy aliases normalized on read and write (plan decision: `zh` is kept only
 * as an alias of `zhs`; no row rewrite and no free-form values).
 */
const LANGUAGE_ALIASES: Record<string, Language> = {
  zh: "zhs",
  "zh-cn": "zhs",
  "zh-hans": "zhs",
  "zh-hans-cn": "zhs",
  "zh-sg": "zhs",
};

/** Missing or invalid values resolve to `en` (readers never fail a notice). */
export function normalizeLanguage(value: unknown): Language {
  if (typeof value !== "string") return DEFAULT_LANGUAGE;
  const normalized = value.trim().toLowerCase();
  if ((LANGUAGES as readonly string[]).includes(normalized)) return normalized as Language;
  return LANGUAGE_ALIASES[normalized] ?? DEFAULT_LANGUAGE;
}

type Catalog = Record<string, string>;
const CATALOGS: Record<Language, Catalog> = {
  en: en as Catalog,
  zhs: zhs as Catalog,
};

export type TranslateParams = Record<string, string | number>;
export type TFunction = (key: string, params?: TranslateParams, fallback?: string) => string;

const missingKeys = new Set<string>();

/** Record a key absent from both catalogs once. */
function recordMissingKey(key: string, warn: boolean): void {
  if (missingKeys.has(key)) return;
  missingKeys.add(key);
  if (typeof window !== "undefined") {
    const host = window as unknown as { __y_i18n_missing?: string[] };
    if (!Array.isArray(host.__y_i18n_missing)) host.__y_i18n_missing = [];
    host.__y_i18n_missing.push(key);
  }
  if (warn) console.warn(`[i18n] missing key: ${key}`);
}

function interpolate(template: string, params?: TranslateParams): string {
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (match, name: string) =>
    Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : match,
  );
}

/**
 * Pure translator. `params` fill `{name}` placeholders; `fallback` is used when
 * the key is missing from both catalogs (a module nav label falls back to the
 * published `active_version.label` this way). Without a fallback the key itself
 * is returned and recorded as missing.
 */
export function translate(
  language: Language | string | null | undefined,
  key: string,
  params?: TranslateParams,
  fallback?: string,
): string {
  const resolved = normalizeLanguage(language);
  const template = CATALOGS[resolved]?.[key] ?? CATALOGS[DEFAULT_LANGUAGE][key];
  if (template === undefined) {
    recordMissingKey(key, fallback === undefined);
    return fallback ?? key;
  }
  return interpolate(template, params);
}

export interface I18nContextValue {
  language: Language;
  /** Switch immediately in-app, then persist the account preference (debounced). */
  setLanguage: (language: Language) => void;
  t: TFunction;
}

const I18nContext = createContext<I18nContextValue | null>(null);

// Modules always render below the provider. This read-only English fallback
// only covers an isolated mount (a fixture or a host component rendered without
// the app shell), so it never throws.
const FALLBACK_I18N: I18nContextValue = {
  language: DEFAULT_LANGUAGE,
  setLanguage: () => {},
  t: (key, params, fallback) => translate(DEFAULT_LANGUAGE, key, params, fallback),
};

export function LanguageProvider({ children }: { children?: ReactNode }) {
  const { isLoggedIn } = useAuth();
  const preference = useUserPreference<unknown>(LANGUAGE_PREFERENCE_KEY, { enabled: isLoggedIn });
  const [language, setLocalLanguage] = useState<Language>(DEFAULT_LANGUAGE);
  /**
   * A value this provider just wrote. The preference hook debounces its PUT and
   * only adopts the server value when the write succeeds, so an earlier GET
   * landing afterwards must not revert the user's switch. The guard clears once
   * the server copy catches up, or when the write fails (no retry in flight).
   */
  const pendingSwitchRef = useRef<Language | null>(null);

  const preferred = isLoggedIn ? normalizeLanguage(preference.serverValue) : DEFAULT_LANGUAGE;

  useEffect(() => {
    const pending = pendingSwitchRef.current;
    if (pending !== null) {
      if (preferred === pending) pendingSwitchRef.current = null;
      if (preference.status === "error" || preference.status === "offline") {
        pendingSwitchRef.current = null;
      }
      return;
    }
    setLocalLanguage(preferred);
  }, [preferred, preference.status]);

  const setPreference = preference.setValue;
  const setLanguage = useCallback(
    (next: Language) => {
      const value = normalizeLanguage(next);
      pendingSwitchRef.current = value;
      setLocalLanguage(value);
      if (isLoggedIn) setPreference(value);
    },
    [isLoggedIn, setPreference],
  );

  const t = useCallback<TFunction>(
    (key, params, fallback) => translate(language, key, params, fallback),
    [language],
  );

  // Alignment only; the language itself is React state, not an attribute.
  useEffect(() => {
    document.documentElement.lang = language === "zhs" ? "zh-Hans" : "en";
  }, [language]);

  const value = useMemo<I18nContextValue>(
    () => ({ language, setLanguage, t }),
    [language, setLanguage, t],
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18nContextValue {
  return useContext(I18nContext) ?? FALLBACK_I18N;
}

// The one language-aware date/time surface (contract v37). Every host date
// render goes through these so no page formats dates inline again.
export {
  dateLocale,
  formatDate,
  formatDateTime,
  formatTime,
  type DateFormatOptions,
  type DateValue,
} from "./datetime";
