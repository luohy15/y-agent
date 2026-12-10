// Heavy optional externals kept out of the initial host entry bundle and
// registered on demand into `globalThis.__Y_HOST__.modules` before an artifact
// bundle evaluates. Kept separate from `registry.ts` so `loader.ts` does not
// pull in `sdk.ts`.

function asModule(ns: Record<string, unknown>): Record<string, unknown> {
  return { ...ns, __esModule: true, default: ns.default ?? ns };
}

const lazyExternalLoaders: Record<string, () => Promise<Record<string, unknown>>> = {
  recharts: async () => asModule((await import("recharts")) as unknown as Record<string, unknown>),
  "lightweight-charts": async () =>
    asModule((await import("lightweight-charts")) as unknown as Record<string, unknown>),
};

// Match the actual `__Y_HOST__.modules[...]` lookup or shim error string
// emitted by `cli/src/yagent/sdk/shims/*.cjs`, avoiding false positives from
// unrelated prose/comments in non-chart modules.
const lazyExternalMatchers: Record<string, RegExp> = {
  recharts:
    /\bmodules(?:\.recharts|\[\s*["']recharts["']\s*\])|host registry has no module ['"]recharts['"]/,
  "lightweight-charts":
    /\bmodules\[\s*["']lightweight-charts["']\s*\]|host registry has no module ['"]lightweight-charts['"]/,
};

export const LAZY_EXTERNAL_SPECIFIERS: readonly string[] = Object.keys(lazyExternalLoaders);

const lazyExternalCache = new Map<string, Promise<Record<string, unknown>>>();

/** Load and register any lazy externals referenced by an artifact bundle source. */
export async function ensureLazyExternals(source: string): Promise<void> {
  const needed = LAZY_EXTERNAL_SPECIFIERS.filter((specifier) =>
    lazyExternalMatchers[specifier].test(source),
  );
  if (needed.length === 0) return;

  const registry = globalThis.__Y_HOST__;
  await Promise.all(
    needed.map(async (specifier) => {
      if (registry?.modules[specifier]) return;
      let pending = lazyExternalCache.get(specifier);
      if (!pending) {
        pending = lazyExternalLoaders[specifier]().catch((err) => {
          lazyExternalCache.delete(specifier);
          throw err;
        });
        lazyExternalCache.set(specifier, pending);
      }
      const mod = await pending;
      if (globalThis.__Y_HOST__) {
        globalThis.__Y_HOST__.modules[specifier] = mod;
      }
    }),
  );
}
