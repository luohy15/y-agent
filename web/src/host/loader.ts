// Artifact bundle loader (plan sub-task S6, pages/plan-2412-ui-dynamic-artifacts.md):
// fetch the bundle -> crypto.subtle sha256 verify -> Blob -> blob: import()
// -> validate the module's surfaces. See
// pages/decision-2412-runtime-contract.md for the load-bearing findings this
// implements (A3 fail-closed, F5 cache key) and
// pages/decision-2412-module-shape.md for the panel+detail module contract.
import type { ComponentType } from "react";
import { API, authFetch } from "../api";
import { HOST_CONTRACT_VERSION } from "./contract";
import { ensureLazyExternals } from "./lazyExternals";

export interface ArtifactVersionRef {
  version_id: string;
  version_no: number;
  ui_sha256: string;
  min_host_version: number;
  // Comma list drawn from {panel, detail, shell} (V1, todo 3042); absent on
  // an older host response, so callers should treat undefined as "panel".
  ui_surfaces?: string;
}

// One artifact is one pluggable UI module defining up to three surfaces:
//   export const panel   -> optional, the ~280px left sidebar surface
//   export const detail  -> optional, the center / full-width surface
//   export const shell   -> optional, the persistent center-column surface
//                            claimed via module_version.ui_surfaces (V1)
// At least one of panel or detail is required.
// `export default <Component>` is the shorthand for a panel-only artifact.
export interface LoadedArtifact {
  Panel: ComponentType<Record<string, never>> | null;
  Detail: ComponentType<Record<string, never>> | null;
  Shell: ComponentType<Record<string, never>> | null;
  css: string;
}

export type ArtifactLoadErrorKind = "fetch" | "integrity" | "version-skew" | "bundle";

export class ArtifactLoadError extends Error {
  kind: ArtifactLoadErrorKind;
  constructor(kind: ArtifactLoadErrorKind, message: string) {
    super(message);
    this.name = "ArtifactLoadError";
    this.kind = kind;
  }
}

// Indirection so tests can substitute a fake dynamic import: a `blob:` URL
// import() only resolves in a real browser, not under vitest/jsdom.
export const artifactImporter = {
  importBundle(url: string): Promise<ArtifactModule> {
    return import(/* @vite-ignore */ url);
  },
};

interface ArtifactModule {
  panel?: unknown;
  detail?: unknown;
  shell?: unknown;
  default?: unknown;
  css?: unknown;
}

function bundleUrl(versionId: string): string {
  return `${API}/api/module/bundle/${encodeURIComponent(versionId)}`;
}

function toHex(buffer: ArrayBuffer): string {
  return Array.from(new Uint8Array(buffer))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

// F5 (decision note): key the cache on url+sha256, not sha256 alone. Keying
// on the hash alone would let a bundle that FAILS verification for one url be
// served the cached module of a different bundle that happens to share a
// hash (or, more concretely, serve a stale passing entry for a url whose
// current bytes no longer verify).
const cache = new Map<string, Promise<LoadedArtifact>>();

export function loadArtifact(version: ArtifactVersionRef): Promise<LoadedArtifact> {
  // Default an absent/null field to 1 (the lowest real contract version)
  // rather than letting `undefined > N` silently evaluate to false and pass
  // the gate open.
  const minHostVersion = version.min_host_version ?? 1;
  if (minHostVersion > HOST_CONTRACT_VERSION) {
    return Promise.reject(
      new ArtifactLoadError(
        "version-skew",
        `This artifact requires host contract v${minHostVersion}; the running host is v${HOST_CONTRACT_VERSION}.`,
      ),
    );
  }

  const url = bundleUrl(version.version_id);
  const key = `${url}::${version.ui_sha256}`;
  const cached = cache.get(key);
  if (cached) return cached;

  const promise = fetchAndVerify(url, version.ui_sha256).catch((err) => {
    // Don't pin a failed load in the cache: a retry (e.g. after the user fixes
    // a plain-HTTP origin, or a transient network blip) should refetch rather
    // than replay the same rejection forever.
    cache.delete(key);
    throw err;
  });
  cache.set(key, promise);
  return promise;
}

async function fetchAndVerify(url: string, expectedSha256: string): Promise<LoadedArtifact> {
  let res: Response;
  try {
    res = await authFetch(url);
  } catch (err) {
    throw new ArtifactLoadError("fetch", `Could not reach the bundle: ${(err as Error).message ?? err}`);
  }
  if (!res.ok) {
    throw new ArtifactLoadError("fetch", `Bundle fetch failed (HTTP ${res.status}).`);
  }
  const bytes = await res.arrayBuffer();

  // A3 (decision note, confirmed empirically): crypto.subtle is undefined on
  // an insecure origin (plain-HTTP LAN IP, non-localhost). Fail closed rather
  // than mount a bundle whose integrity cannot be checked.
  if (!globalThis.crypto?.subtle) {
    throw new ArtifactLoadError(
      "integrity",
      "Bundle integrity cannot be verified in this context (crypto.subtle is unavailable; requires HTTPS or localhost).",
    );
  }
  const digest = toHex(await globalThis.crypto.subtle.digest("SHA-256", bytes));
  if (digest !== (expectedSha256 ?? "").trim().toLowerCase()) {
    throw new ArtifactLoadError("integrity", "Bundle failed integrity check (sha256 mismatch).");
  }

  const source = new TextDecoder().decode(bytes);
  try {
    await ensureLazyExternals(source);
  } catch (err) {
    throw new ArtifactLoadError(
      "fetch",
      `Could not load required host runtime library: ${(err as Error).message ?? err}`,
    );
  }

  const blob = new Blob([bytes], { type: "text/javascript" });
  const blobUrl = URL.createObjectURL(blob);
  let mod: ArtifactModule;
  try {
    mod = await artifactImporter.importBundle(blobUrl);
  } catch (err) {
    // A module that throws at top level is an artifact bug, not a network
    // problem -- kept out of "fetch" so the failure card blames the bundle.
    throw new ArtifactLoadError("bundle", `Bundle failed to evaluate: ${(err as Error).message ?? err}`);
  } finally {
    URL.revokeObjectURL(blobUrl);
  }

  // `panel` is the canonical name; a bare default export is the panel-only
  // shorthand the starter template documents.
  const panel = typeof mod.panel === "function" ? mod.panel : mod.default;
  if (typeof panel !== "function" && typeof mod.detail !== "function") {
    throw new ArtifactLoadError(
      "bundle",
      "Bundle did not export a panel or detail component (expected `export const panel`, `export const detail`, or a default export).",
    );
  }
  // N1 (review round 2): `null` is accepted alongside `undefined` — an author
  // computing the export (`export const detail = FLAG ? Wide : null`) should
  // get a panel-only artifact, not a bundle failure, for a value that means
  // exactly the same thing as omitting the export.
  if (mod.detail !== undefined && mod.detail !== null && typeof mod.detail !== "function") {
    throw new ArtifactLoadError("bundle", "Bundle exported a `detail` that is not a component.");
  }
  // Same null-tolerant shape as `detail` above (V1, todo 3042).
  if (mod.shell !== undefined && mod.shell !== null && typeof mod.shell !== "function") {
    throw new ArtifactLoadError("bundle", "Bundle exported a `shell` that is not a component.");
  }
  return {
    Panel: (typeof panel === "function" ? panel : null) as LoadedArtifact["Panel"],
    Detail: (typeof mod.detail === "function" ? mod.detail : null) as LoadedArtifact["Detail"],
    Shell: (typeof mod.shell === "function" ? mod.shell : null) as LoadedArtifact["Shell"],
    css: typeof mod.css === "string" ? mod.css : "",
  };
}
