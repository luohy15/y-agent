import { lazy, Suspense, useEffect } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Routes, Route, Navigate, useLocation } from "react-router";
import { SWRConfig } from "swr";
import { AuthProvider, useAuth } from "./hooks/useAuth";
import { LanguageProvider } from "./i18n";
import { abortMiddleware } from "./utils/swrAbort";
import { localStorageProvider } from "./utils/swrPersistedCache";
import { applyPrefs, loadPrefs } from "./utils/theme";
import { API, getToken } from "./api";
import { preloadStartupPreferences } from "./hooks/userPreferenceBatch";
// Global highlight.js theme for every `.hljs` block (ArtifactView raw specs
// and module code views). Loaded here so it no longer depends on which host
// component happens to import highlight.js (todo 3708).
import "highlight.js/styles/base16/solarized-dark.min.css";

const App = lazy(() => import("./App"));
const Landing = lazy(() => import("./components/Landing"));
const ShareView = lazy(() => import("./components/ShareView"));
const PublicTraceApp = lazy(() => import("./components/PublicTraceApp"));
const ShareNoteView = lazy(() => import("./components/ShareNoteView"));

const routeFallback = <div className="h-dvh bg-sol-base03" />;

function RootGate() {
  const { isLoggedIn } = useAuth();
  return isLoggedIn ? <App /> : <Landing />;
}

// Re-resolve the document theme on client-side navigations. applyPrefs forces
// solarized-dark on public share routes and otherwise restores loaded prefs, so
// entering/leaving /t|/s|/share|/n never leaves a stale data-theme behind.
function ThemeRouteSync() {
  const { pathname } = useLocation();
  useEffect(() => {
    applyPrefs(loadPrefs());
  }, [pathname]);
  return null;
}

const rootEl = document.getElementById("root")!;

// Logged-in startup preloads all host preference keys in one batch call in
// parallel with the lazy App chunk; logged-out visitors keep the unauthed
// Lambda warm-up ping.
if (getToken()) {
  preloadStartupPreferences();
} else {
  fetch(`${API}/api/health`).catch(() => {});
}
createRoot(rootEl).render(
  <SWRConfig value={{ use: [abortMiddleware], provider: localStorageProvider }}>
    <BrowserRouter>
      <AuthProvider>
        <LanguageProvider>
          <ThemeRouteSync />
          <Suspense fallback={routeFallback}>
            <Routes>
              <Route path="/" element={<RootGate />} />
              <Route path="/docs/*" element={<Navigate to="/" replace />} />
              <Route path="/s/:shareId" element={<ShareView />} />
              <Route path="/share/:shareId" element={<ShareView />} />
              <Route path="/t/:shareId" element={<PublicTraceApp />} />
              <Route path="/n/:shareId" element={<ShareNoteView />} />
              <Route path="/trace/:traceId" element={<RootGate />} />
              <Route path="/ui/*" element={<Navigate to="/" replace />} />
              <Route path="/*" element={<RootGate />} />
            </Routes>
          </Suspense>
        </LanguageProvider>
      </AuthProvider>
    </BrowserRouter>
  </SWRConfig>
);
