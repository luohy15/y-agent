import type { ArtifactVersionRef } from "./loader";
import type { Language, TFunction } from "../i18n";
import { isSharedItemTabKey } from "../utils/sharedItemTabs";

export interface Module extends Record<string, unknown> {
  module_id: string;
  slug: string;
  active_version_id: string | null;
  enabled: boolean;
  active_version: (ArtifactVersionRef & {
    label?: string | null;
    /** Optional module.json `label_zhs` (todo 4653); absent on older versions. */
    label_zhs?: string | null;
    icon?: string | null;
    tag_carriers?: string[] | null;
  }) | null;
}

export type MountableModule = Module & {
  active_version: NonNullable<Module["active_version"]>;
};

export function modulesFromPayload(payload: unknown): Module[] {
  return Array.isArray(payload) ? payload : [];
}

export function mountableUiArtifacts(artifacts: unknown): MountableModule[] {
  return modulesFromPayload(artifacts).filter(
    (artifact): artifact is MountableModule =>
      artifact.enabled && !!artifact.active_version?.ui_sha256,
  );
}

/** Missing metadata retains the legacy panel behavior. */
export function isDetailOnlyArtifact(artifact: MountableModule): boolean {
  const surfaces = (artifact.active_version.ui_surfaces ?? "panel").split(",").map((surface) => surface.trim());
  return surfaces.includes("detail") && !surfaces.includes("panel");
}

export function artifactPanelKey(slug: string): `artifact:${string}` {
  return `artifact:${slug}`;
}

export function artifactTabKey(slug: string): `ui:${string}` {
  return `ui:${slug}`;
}

export function artifactSlugFromPanel(panel: string): string | null {
  return panel.startsWith("artifact:") ? panel.slice("artifact:".length) : null;
}

export function artifactSlugFromTab(path: string): string | null {
  return path.startsWith("ui:") ? path.slice("ui:".length) : null;
}

/** Module detail tabs (`ui:<slug>`) confirm before closing (todo 4966). */
export function isModuleTabKey(path: string | null | undefined): boolean {
  return !!path && artifactSlugFromTab(path) !== null;
}

// `ui:` tabs are fully reconstructible from their slug, so they are safe to
// persist; a shared-item tab holds only an in-memory label, so a restored one
// would be dead.
export function isPersistableTab(path: string): boolean {
  return !isSharedItemTabKey(path);
}

export function artifactLabel(artifact: MountableModule): string {
  return artifact.active_version.label?.trim() || artifact.slug;
}

/** The published `label_zhs`, if the active version carries one (todo 4653). */
export function artifactLabelZhs(artifact: MountableModule): string | undefined {
  return artifact.active_version.label_zhs?.trim() || undefined;
}

// One label record per module: the English `label` plus the optional `label_zhs`
// published with that version. Older cache entries hold the bare English string.
export interface UiModuleLabelEntry {
  label: string;
  label_zhs?: string;
}

// Last successful enabled-module list. A restored `ui:` tab can render before
// that list resolves (logged out, cold load, or a failed fetch). Live label
// still wins; the slug remains the last resort when nothing was ever cached.
const UI_MODULE_LABELS_KEY = "uiModuleLabels.v1";
const UI_MODULE_LABEL_CACHE_CAP = 200;

function labelRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  return value as Record<string, unknown>;
}

export function readUiModuleLabelCache(): Record<string, UiModuleLabelEntry> {
  try {
    const raw = localStorage.getItem(UI_MODULE_LABELS_KEY);
    if (!raw) return {};
    const parsed = labelRecord(JSON.parse(raw));
    if (!parsed) return {};
    const out: Record<string, UiModuleLabelEntry> = {};
    for (const [slug, value] of Object.entries(parsed)) {
      if (Object.keys(out).length >= UI_MODULE_LABEL_CACHE_CAP) break;
      if (!slug.trim()) continue;
      // Legacy entries stored the English label as a bare string.
      if (typeof value === "string") {
        const trimmed = value.trim();
        if (trimmed) out[slug] = { label: trimmed };
        continue;
      }
      const record = labelRecord(value);
      if (!record) continue;
      const label = typeof record.label === "string" ? record.label.trim() : "";
      if (!label) continue;
      const labelZhs = typeof record.label_zhs === "string" ? record.label_zhs.trim() : "";
      out[slug] = labelZhs ? { label, label_zhs: labelZhs } : { label };
    }
    return out;
  } catch {
    return {};
  }
}

export function rememberUiModuleLabels(artifacts: unknown): void {
  const labels: Record<string, UiModuleLabelEntry> = {};
  for (const artifact of mountableUiArtifacts(artifacts)) {
    if (Object.keys(labels).length >= UI_MODULE_LABEL_CACHE_CAP) break;
    const slug = artifact.slug.trim();
    const label = artifact.active_version.label?.trim() ?? "";
    if (!slug || !label) continue;
    const labelZhs = artifactLabelZhs(artifact);
    labels[slug] = labelZhs ? { label, label_zhs: labelZhs } : { label };
  }
  if (modulesFromPayload(artifacts).some((artifact) => artifact.slug === "food" && artifact.enabled)) {
    delete labels.eat;
  }
  try {
    localStorage.setItem(UI_MODULE_LABELS_KEY, JSON.stringify(labels));
  } catch {
    // Private mode or a full quota. The live label still renders this session.
  }
}

/** Module label for the account language: `label_zhs` under zhs, then the host
 * catalog's `module.<slug>` translation (contract v36), then the published
 * English label, then the slug. */
export function moduleLabel(
  slug: string,
  version: { label?: string | null; label_zhs?: string | null } | null | undefined,
  language: Language,
  t: TFunction,
): string {
  if (language === "zhs") {
    const zhs = version?.label_zhs?.trim();
    if (zhs) return zhs;
  }
  return t(`module.${slug}`, undefined, version?.label?.trim() || slug);
}

export function resolveArtifactTabLabel(
  path: string,
  artifacts: readonly MountableModule[],
  cached: Record<string, UiModuleLabelEntry>,
  language: Language,
  t: TFunction,
): string {
  const slug = artifactSlugFromTab(path);
  if (!slug) return "ui";
  const live = artifacts.find((item) => item.slug === slug)?.active_version;
  if (language === "zhs" && live?.label_zhs?.trim()) return live.label_zhs.trim();
  const cachedEntry = cached[slug];
  if (live?.label?.trim()) return t(`module.${slug}`, undefined, live.label.trim());
  if (language === "zhs" && cachedEntry?.label_zhs) return cachedEntry.label_zhs;
  if (cachedEntry?.label) return t(`module.${slug}`, undefined, cachedEntry.label);
  return t(`module.${slug}`, undefined, slug);
}

// `ui_surfaces` is a comma list; absent (older host response, or a version
// published before V1) means the pre-existing panel-only default.
export function hasSurface(module: MountableModule, surface: string): boolean {
  const raw = module.active_version.ui_surfaces ?? "panel";
  return raw.split(",").map((s) => s.trim()).includes(surface);
}

// The lowest-slug enabled module claiming `shell` (D1a, todo 3042 V1). Only
// one module may occupy the shell slot at a time; a rollback to a pre-shell
// version simply drops out of this filter and releases it.
export function shellClaimant(artifacts: MountableModule[]): MountableModule | null {
  const claimants = artifacts.filter((a) => hasSurface(a, "shell"));
  if (claimants.length === 0) return null;
  return claimants.reduce((lowest, a) => (a.slug < lowest.slug ? a : lowest));
}

// Shell-slot precedence (plan-3042-chatview.md V4 + review F2):
//   0. logged-out → host always (GoogleSignInButton stays host-owned; never
//      mount a shell module or wait on the module list, even if a claimant is
//      somehow present from cache/preload)
//   1. logged-in + cold/loading module list → wait (do not mount the fallback
//      with a real chatId and open a wasted SSE before the module replaces it)
//   2. enabled shell claimant → mount the module
//   3. otherwise → ChatFallbackView
export type ShellSlotKind = "loading" | "module" | "host";

export function resolveShellSlot(opts: {
  isLoggedIn: boolean;
  uiArtifactsLoading: boolean;
  hasShellClaimant: boolean;
}): ShellSlotKind {
  if (!opts.isLoggedIn) return "host";
  if (opts.uiArtifactsLoading) return "loading";
  if (opts.hasShellClaimant) return "module";
  return "host";
}
