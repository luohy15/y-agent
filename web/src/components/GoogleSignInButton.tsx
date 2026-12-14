import { useEffect, useRef } from "react";
import { isPreview, MAIN_DOMAIN, useAuth } from "../hooks/useAuth";
import { useI18n } from "../i18n";

/**
 * Google's multicolour "G", inlined so every auth button in the web app can
 * carry the same mark without an extra asset request.
 */
export function GoogleIcon({ className = "h-4 w-4" }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path fill="#4285F4" d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92a5.06 5.06 0 0 1-2.2 3.32v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.1z" />
      <path fill="#34A853" d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" />
      <path fill="#FBBC05" d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z" />
      <path fill="#EA4335" d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z" />
    </svg>
  );
}

type Intent = "sign-in" | "request";

interface GoogleSignInButtonProps {
  /** Visible label. Defaults to the localized "Sign in with Google". */
  label?: string;
  /** Visible button styling (colors, padding, radius, typography). */
  className?: string;
  /** Icon size override; defaults to a size that matches the button. */
  iconClassName?: string;
  /** GIS readiness; falls back to the auth context. */
  gsiReady?: boolean;
  /** Which auth flow the Google credential feeds. */
  intent?: Intent;
  /** Compact header variant (smaller GIS render + icon). */
  compact?: boolean;
  /** Render a link instead (preview deployments, access request links). */
  href?: string;
  /** Render a plain button for a non-GIS action (credential replay). */
  onClick?: () => void;
}

const DEFAULT_CLASS =
  "px-5 py-2.5 bg-sol-base02 border border-sol-base01 text-sol-base1 rounded text-sm font-semibold cursor-pointer hover:bg-sol-base01 hover:text-sol-base2";

/**
 * The one Google auth button in the web app.
 *
 * The visible face is ours (icon + label in one button, single line, page
 * radius/border). GIS renders its own button into an almost invisible
 * `opacity-[0.01]` click surface on top: its text is English-only and switches
 * to the signed-in Google account name plus email, which used to show up as a
 * second dark block wrapping across two lines. The GIS iframe keeps pointer
 * events, everything else in the overlay does not, so a failed GIS render
 * falls back to the visible button.
 */
export default function GoogleSignInButton({
  label,
  className,
  iconClassName,
  gsiReady,
  intent = "sign-in",
  compact = false,
  href,
  onClick,
}: GoogleSignInButtonProps) {
  const { t } = useI18n();
  const auth = useAuth();
  const ready = gsiReady ?? auth.gsiReady;
  const hostRef = useRef<HTMLDivElement>(null);
  const intentRef = useRef<Intent>(intent);
  intentRef.current = intent;
  const { bindIntent, promptFor } = auth;
  const text = label ?? t("login.signInWithGoogle");

  useEffect(() => {
    const node = hostRef.current;
    if (!node || !ready || href || onClick) return;
    const google = (window as any).google?.accounts?.id;
    if (!google?.renderButton || node.dataset.gsiMounted === "1") return;
    node.dataset.gsiMounted = "1";
    try {
      // `shape: rectangular` matches the host face's 4px radius; `text` is
      // set for the hidden button's own accessibility tree, never displayed.
      google.renderButton(node, {
        theme: "filled_black",
        size: compact ? "medium" : "large",
        text: intentRef.current === "request" ? "continue_with" : "signin_with",
        shape: "rectangular",
        click_listener: () => bindIntent(intentRef.current),
      });
    } catch (err) {
      console.error("GIS button render failed:", err);
      node.dataset.gsiMounted = "";
    }
  }, [bindIntent, compact, ready, href, onClick]);

  // The multicolour G keeps Google's own white tile: its blue stroke is the
  // same hue as the primary `bg-sol-blue`, so drawn directly it disappears
  // (~1.03:1). On white the mark is legible and the tile matches the icon
  // treatment on the secondary button.
  const face = (
    <>
      <span
        className={`flex shrink-0 items-center justify-center bg-white ${compact ? "h-4 w-4 rounded-[2px]" : "h-5 w-5 rounded-[3px]"}`}
      >
        <GoogleIcon className={iconClassName ?? (compact ? "h-3 w-3" : "h-3.5 w-3.5")} />
      </span>
      <span className="min-w-0 max-w-[10rem] truncate">{text}</span>
    </>
  );
  const faceClass = `inline-flex min-w-0 shrink-0 items-center justify-center gap-2 whitespace-nowrap ${className ?? DEFAULT_CLASS}`;

  if (href) {
    return <a href={href} className={faceClass}>{face}</a>;
  }
  if (onClick) {
    return (
      <button type="button" onClick={onClick} className={faceClass}>
        {face}
      </button>
    );
  }
  if (isPreview) {
    const loginUrl = `https://${MAIN_DOMAIN}?auth_redirect=${encodeURIComponent(window.location.origin + window.location.pathname + window.location.search)}`;
    return <a href={loginUrl} className={faceClass}>{face}</a>;
  }

  return (
    <span className="relative inline-flex shrink-0">
      <button type="button" disabled={!ready} className={faceClass} onClick={() => promptFor(intent)}>
        {face}
      </button>
      <div
        ref={hostRef}
        className="absolute inset-0 overflow-hidden opacity-[0.01] pointer-events-none [&_div]:pointer-events-none [&_iframe]:pointer-events-auto"
      />
    </span>
  );
}
