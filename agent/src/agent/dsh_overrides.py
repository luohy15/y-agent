"""Host-validated dsh launch overrides (todo 4598, S1).

The dsh launch patch and its Cordis plugins used to be Python string builders
and files inside the deployed agent tree, so any prose change needed a
y-agent redeploy. The bytes now come from an `overrides` bundle that the
worker loads at launch time (from the `agent` module, cached per owner), and
this module turns that bundle into the launch files. The host ships no built-in
bundle: when no bundle is reachable the launch renders the host-generated base
patch (route rows, no banner or system-prompt section) plus the host-owned
plugins: the OpenRouter usage plugin (cache-counter normalization, session
affinity and the reported-cost spool), the cross-model replay repair, and the
Fireworks session-affinity header plugin:

  launch template   declarative text generation. The host owns the route
                    (provider, model, thinking policy, reasoning effort) and
                    the plugin wiring; the template contributes the banner
                    comment, an optional trailing system-prompt section, and
                    named slot values.
  plugins/*.mjs     plugin sources, each declared with its capabilities.

The host keeps the mechanism and its safety rules:

* **Rendering is authoritative for the route.** Route rows are always produced
  here from the launch's own model / effort / OpenRouter parameters; a
  template directive that touches `agent-default-model`, `llm-deepseek`,
  provider, model or reasoning effort is rejected.
* **The tool scope is host-owned.** The rows that narrow dsh to the y-agent
  tool allowlist (todo 4600) are emitted on every launch, including the
  bundle-less base patch, and a template row naming a base plugin is rejected
  by `parse_launch_yaml`. A bundle may change prose and plugins, never the
  tool surface.
* **The replay repair is host-owned on every launch.** dsh 0.2.2-rc.5 sends a
  thinking block without its `signature` whenever a session is replayed under
  another model, which the provider rejects before any text. The host always
  inserts `dsh-replay-repair` from its own bytes (replacing a bundle-declared
  copy) on both routes and in the bundle-less base patch, so a bundle cannot
  skip or weaken it.
* **Paths are host-chosen.** The patch and its plugins are staged in the
  directory the dsh loader anchors `./` plugin names at; the bundle supplies
  content only, never a filename or a path.
* **Plugins are validated before they are staged.** A plugin may import Node
  built-ins, bundled siblings (`./x.mjs`) or a dsh package it declares
  (`dsh:packages`); a bare npm import, a dynamic import, `require`, a process
  spawn or a second default export fails closed.

Nothing here reads the database or the network: `render` and `schema_check`
are pure functions over plain data, which is what lets the backend contract
expose them to modules (S4).
"""

import json
import re
from datetime import date
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from loguru import logger

from agent import dsh_openrouter

# The launch patch's two host-authoritative rows. A template line naming either
# id is a route override, not text, and is rejected.
ROUTE_ROW_IDS = ("agent-default-model", "llm-deepseek")
ROUTE_DIRECTIVES = frozenset({
    "provider", "model", "reasoningEffort", "thinking", "base_url", "api_key",
})

# Thinking policy of every dsh turn (todo 4616). dsh's `llm-deepseek` schema
# accepts only `off|low|high|max`, so the launch patch keeps the OpenRouter
# route row at `thinking: disabled` / `reasoningEffort: off` (an enabled block
# without `budget_tokens` is rejected) and the exact level rides the wire
# plugin's config instead. The plugin rewrites the outbound Messages body to an
# adaptive thinking block with that level, which the provider accepts.
OPENROUTER_THINKING = "adaptive"
# No explicit effort means think at `high` (claude_code's default; dsh's own
# default effort is high too).
DEFAULT_THINKING_EFFORT = "high"
# The official `api.deepseek.com` route keeps dsh's native shape, whose effort
# enum has only low / high / max; the two finer levels collapse to the nearest.
OFFICIAL_EFFORT_MAP = {"medium": "high", "xhigh": "max"}
# OpenRouter rejects a request carrying more than 16 file references, and dsh
# counts one reference per retained `read_image` occurrence in the session
# history (not per unique file), so the 17th screenshot fails the whole turn
# with a provider 400. Bounding the request makes dsh's own
# `compaction-image-offload` swap the oldest occurrences for placeholder text
# that still names the saved path. The quantum must be stated as well: dsh's
# `resolveAdapterOptions` refuses `imageOffloadCountQuantum` above
# `maxImagesPerRequest`, so the bound alone fails the launch. A quantum of 1
# trims only the excess. Official route untouched: whether the same limit
# belongs to the gateway or upstream DeepSeek is unverified (todo 4654).
OPENROUTER_MAX_REQUEST_FILE_REFERENCES = 16

# The tool scope of every launch (todo 4600), aligned with the
# `CLAUDE_TOOLS_ALLOWLIST` surface. dsh 0.2.2-rc.5 has no config-level
# allow/deny contract, so the scope is whole base-profile plugin rows disabled
# in the patch. Each row is `(id, name)` as declared by `@deepseek-ai/dsh-base`
# `cordis.patch.yml`. The loader warns and skips a non-insert patch that names
# an unknown id, or whose `name` does not match the target plugin, so a wrong
# `name` costs the whole row; that is why every row restates its `name`.
#
# Only whole rows go here. A plugin that also registers a kept tool stays
# mounted and is narrowed through `TOOL_SCOPE_NARROWED_ROWS` instead: `bash`
# lives in `tool-bash`, and `read` / `write` / `edit` / `read_image` live in
# `tool-fs`, so disabling either row would delete an allowlisted core tool.
TOOL_SCOPE_DISABLED_ROWS = (
    # Subagent surface: delegation, the agent team and its control tools.
    ("agent-team", "@deepseek-ai/dsh-agent-team"),
    ("subagent", "@deepseek-ai/dsh-subagent"),
    ("subagent-spawn-in-process", "@deepseek-ai/dsh-subagent-spawn-in-process"),
    ("subagent-fork-in-process", "@deepseek-ai/dsh-subagent-fork-in-process"),
    ("tool-agent-team", "@deepseek-ai/dsh-tool-agent-team"),
    ("tool-subagent", "@deepseek-ai/dsh-tool-subagent"),
    # Second row of the same package: it mounts the `subagent_fork` tool.
    ("tool-subagent-fork", "@deepseek-ai/dsh-tool-subagent"),
    ("tool-subagent-control", "@deepseek-ai/dsh-tool-subagent-control"),
    # Workflow, background jobs and the working-directory tool.
    ("workflow-ptc", "@deepseek-ai/dsh-workflow-ptc"),
    ("tool-workflow", "@deepseek-ai/dsh-tool-workflow"),
    # Both rows: the tools without the registry, or vice versa, is worse than
    # neither. `enableRunInBackground` below is the third half of this.
    ("tool-jobs", "@deepseek-ai/dsh-tool-jobs"),
    ("jobs", "@deepseek-ai/dsh-jobs-local"),
    ("tool-working-directory", "@deepseek-ai/dsh-tool-working-directory"),
    # Each of these registers only tools the allowlist does not carry, and
    # none shares a plugin with a kept tool (`skill` has its own `tool-skill`
    # row), so the row is the finest available granularity.
    ("tool-goal", "@deepseek-ai/dsh-tool-goal"),
    ("tool-todo", "@deepseek-ai/dsh-tool-todo"),
    ("tool-web", "@deepseek-ai/dsh-tool-web"),
)

# Rows that stay mounted but carry a narrowed config. A row's `config` is
# replaced wholesale, never deep-merged, so every key the base profile sets
# must be restated: omitting `applyPatch` would silently re-enable a default
# the base profile turns off.
TOOL_SCOPE_NARROWED_ROWS = (
    # With background off the plugin registers `bashTool(undefined)` and
    # `promoteOnTimeout` is short-circuited, so a foreground call can neither
    # request `run_in_background` nor turn into an uncollectable job on
    # timeout. `disabled` (the Windows guard) is a separate key and survives.
    (
        "tool-bash",
        "@deepseek-ai/dsh-tool-bash",
        (("enableRunInBackground", False),),
    ),
    # `applyPatch: false` restates the base default. `readImage` is left at
    # its plugin default (on), so `read_image` stays alongside `read` /
    # `write` / `edit` on this still-mounted row; disabling the row for
    # `apply_patch` alone would take all four.
    ("tool-fs", "@deepseek-ai/dsh-tool-fs", (("applyPatch", False),)),
)

# Rows this host disables on every launch beyond the tool scope. They are
# host-authoritative for the same reason: a bundle must not re-enable a call
# the launch does not pay for.
LAUNCH_DISABLED_ROWS = (
    # dsh generates a session title with an extra first-prompt LLM call (a
    # ~55 KB body with adaptive thinking); y-agent never reads it.
    ("session-title-llm", "@deepseek-ai/dsh-session-title-first-prompt-llm"),
)

# Rows this host reconfigures on the OpenRouter route only, `(id, name,
# config)`. The official route keeps dsh's vendor default (todo 4623).
OPENROUTER_CONFIGURED_ROWS = (
    # `@deepseek-ai/dsh-session-log-deepseek` uploads a lossless copy of the
    # session as the top-level `dsh_session_log` field (48.5 KB of an 80.5 KB
    # first-turn body). OpenRouter ignores the field, so on that route it only
    # adds upload bytes and a second copy in the AI Gateway's stored request
    # logs; y-agent never reads it. Resume is unaffected: it replays the local
    # session file under `DSH_HOME`, and disabling is lossless because the
    # server never returns the field. The official route keeps it: there the
    # field reaches a receiver that owns its retry/replay semantics. `config`
    # is replaced wholesale, and the base row has none, so `maxBytes` keeps
    # its plugin default.
    ("session-log-deepseek", "@deepseek-ai/dsh-session-log-deepseek", (("enabled", False),)),
)

# Rows this host reconfigures on the OpenCode Go route only, `(id, name,
# config)`. OpenCode rejects the two DeepSeek-only request extension fields with
# a 400 (`requires a native Anthropic Messages target`), so both contributing
# plugins are disabled there while the official and OpenRouter routes keep
# their existing behavior (todo 4890). The route rows keep the official native
# shape: OpenCode speaks the same DeepSeek adapter contract, so no thinking
# override or extra model catalog row is added for it.
OPENCODE_CONFIGURED_ROWS = (
    ("session-log-deepseek", "@deepseek-ai/dsh-session-log-deepseek", (("enabled", False),)),
    (
        "plugin-package-inventory-deepseek",
        "@deepseek-ai/dsh-plugin-package-inventory-deepseek",
        (("enabled", False),),
    ),
)

# The plugin rows the host wires into every launch, in insertion order, with
# the slug their staged file name uses (`./cc-<chat_id>-<slug>.mjs`). The
# replay repair is host-owned and always first: it repairs the outbound request
# on both routes and in the bundle-less base patch. The Fireworks session
# affinity plugin is host-owned too and inserted on every launch; it only
# touches requests to `api.fireworks.ai` (todo 5131).
PLUGIN_ROLES = {
    "dsh-replay-repair": "replay",
    "dsh-session-affinity": "affinity",
    # Baseten's Anthropic-compatible endpoint only reads a Bearer token, so a
    # launch against it needs a second auth header beside dsh's own `x-api-key`
    # (todo 4727). The plugin comes from the bundle, adds the header the request
    # does not carry, and is inserted on both routes.
    "dsh-bearer-auth": "bearer",
    "dsh-openrouter-usage": "openrouter",
    "y-agent-steer": "steer",
    "y-agent-prompt": "prompt",
}
# The plugins a module bundle must supply. The replay repair is never required
# from the bundle: the host always substitutes its own bytes, so a bundle that
# omits (or ships) it is neither missing a role nor trusted with the repair.
BUNDLE_PLUGIN_ROLES = ("dsh-openrouter-usage", "y-agent-steer", "y-agent-prompt")
# Only the OpenRouter route inserts the usage normalizer.
ROUTE_GATED_ROLES = frozenset({"dsh-openrouter-usage"})

# The bundle resource the host also keeps (todo 4598 no-defaults decision):
# an OpenRouter-routed dsh turn fails before any text when the provider's null
# cache counters are not normalized, so a missing or invalid
# `dsh-openrouter-usage` plugin is replaced by this host copy.
FALLBACK_PLUGIN_ID = "dsh-openrouter-usage"
FALLBACK_PLUGIN_FILE = "openrouter_usage_plugin.mjs"

# The replay repair the host always inserts (todo 4599). dsh 0.2.2-rc.5 drops a
# thinking block's `signature` when the session was written under another model,
# and the provider rejects the whole request; the normalization is launch
# safety, not prose, so the host owns the bytes on every route.
REPLAY_PLUGIN_ID = "dsh-replay-repair"
REPLAY_PLUGIN_FILE = "replay_repair_plugin.mjs"

# Fireworks/Nexus prompt-cache affinity (todo 5131). The host always inserts
# this wire plugin so a Fireworks-routed turn carries the per-chat sticky key
# even when the module bundle is unavailable; it is inert on every other host.
SESSION_AFFINITY_PLUGIN_ID = "dsh-session-affinity"
SESSION_AFFINITY_PLUGIN_FILE = "session_affinity_plugin.mjs"

FALLBACK_PLUGIN_DIR = Path(__file__).with_name("dsh_fallback")

# Every plugin capability a bundle may declare. Anything else (process spawn,
# child processes) is refused: a launch plugin must not reach the machine
# beyond the staged node files and the turn's own model requests.
PLUGIN_CAPABILITIES = frozenset({"none", "fs:read", "fs:write", "fs:spool", "net:fetch"})

# Template directives that shape generation but never the route.
TEMPLATE_DIRECTIVES = frozenset({"system_prompt", "placeholder"})

# A Node built-in import specifier (`node:fs`, `fs`, `path/posix`).
NODE_BUILTINS = frozenset({
    "assert", "buffer", "child_process", "crypto", "events", "fs", "http",
    "https", "module", "net", "os", "path", "process", "readline", "stream",
    "string_decoder", "timers", "tls", "url", "util", "worker_threads",
    "zlib",
})
DYNAMIC_IMPORT_RE = re.compile(r"\bimport\s*\(")
REQUIRE_RE = re.compile(r"\brequire\s*\(")
EXPORT_DEFAULT_RE = re.compile(r"\bexport\s+default\b")
EXPORT_NAME_RE = re.compile(r"""\bexport\s+const\s+name\s*=\s*['"]([^'"]+)['"]""")
LOCAL_IMPORT_RE = re.compile(r"^\./[A-Za-z0-9._-]+\.mjs$")
PLUGIN_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.mjs$")
PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,40}$")

MAX_LAUNCH_BYTES = 256 * 1024
MAX_PLUGIN_BYTES = 256 * 1024
MAX_PLUGINS = 16
DEFAULT_PLACEHOLDER = "# y-dsh:model"


@dataclass(frozen=True)
class PluginBundle:
    """One plugin source, declared by the bundle manifest."""

    id: str
    filename: str
    source: str
    capabilities: Tuple[str, ...] = ("none",)
    plugins_dir: str = ""


@dataclass(frozen=True)
class DshOverrides:
    """A validated overrides bundle: launch template plus plugin sources.

    `source` says where the bundle came from (`module` for published module
    bytes, `unavailable` for the host-generated base patch) and is carried only
    for logging.
    """

    launch_yaml: str
    plugins: Tuple[PluginBundle, ...] = ()
    source: str = "default"
    version: str = ""
    placeholder: str = DEFAULT_PLACEHOLDER

    def plugin(self, plugin_id: str) -> Optional[PluginBundle]:
        for plugin in self.plugins:
            if plugin.id == plugin_id:
                return plugin
        return None


# ---------------------------------------------------------------------------
# Transport: manifest JSON + plugin sources -> bundle
# ---------------------------------------------------------------------------


def _plugin_entry(item: Any) -> Tuple[Optional[PluginBundle], Optional[str]]:
    """One `plugins[]` manifest entry -> (bundle, error code)."""
    if not isinstance(item, dict):
        return None, "plugin_entry_invalid"
    plugin_id = item.get("id")
    if not isinstance(plugin_id, str) or not PLUGIN_ID_RE.match(plugin_id):
        return None, "plugin_id_invalid"
    filename = item.get("file")
    if not isinstance(filename, str) or not PLUGIN_NAME_RE.match(filename):
        return None, f"plugin_file_invalid:{plugin_id}"
    raw_capabilities = item.get("capabilities", ["none"])
    if isinstance(raw_capabilities, str):
        raw_capabilities = [raw_capabilities]
    if not isinstance(raw_capabilities, list) or not raw_capabilities:
        return None, f"plugin_capabilities_invalid:{plugin_id}"
    capabilities = []
    for capability in raw_capabilities:
        if not isinstance(capability, str) or capability not in PLUGIN_CAPABILITIES:
            return None, f"plugin_capability_not_allowed:{plugin_id}:{capability}"
        capabilities.append(capability)
    return PluginBundle(
        id=plugin_id,
        filename=filename,
        source="",
        capabilities=tuple(capabilities),
    ), None


def _decode_source(raw: Any) -> Tuple[Optional[str], Optional[str]]:
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None, "plugin_source_not_utf8"
    if not isinstance(raw, str):
        return None, "plugin_source_invalid"
    return raw, None


def bundle_from_json(
    manifest: Any,
    sources: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[DshOverrides], List[str]]:
    """Build a bundle from a transport manifest plus its plugin sources.

    `manifest` is the JSON document (object or string) that the worker gets
    from the module and that the backend contract hands to modules; `sources`
    maps each plugin's `file` to its source text. A plugin whose source is
    missing is a `plugin_source_missing` violation, never an empty plugin.
    """
    codes: List[str] = []
    if isinstance(manifest, bytes):
        manifest = manifest.decode("utf-8", "replace")
    if isinstance(manifest, str):
        try:
            manifest = json.loads(manifest)
        except ValueError:
            return None, ["manifest_invalid_json"]
    if not isinstance(manifest, dict):
        return None, ["manifest_invalid"]
    launch_yaml = manifest.get("launch")
    if not isinstance(launch_yaml, str):
        return None, ["launch_missing"]
    raw_plugins = manifest.get("plugins")
    if raw_plugins is None:
        raw_plugins = []
    if not isinstance(raw_plugins, list):
        return None, ["plugins_invalid"]
    if len(raw_plugins) > MAX_PLUGINS:
        return None, ["too_many_plugins"]

    sources = sources if isinstance(sources, dict) else {}
    plugins: List[PluginBundle] = []
    seen_ids = set()
    seen_files = set()
    for item in raw_plugins:
        plugin, code = _plugin_entry(item)
        if code:
            return None, codes + [code]
        if plugin.id in seen_ids:
            return None, codes + [f"plugin_id_duplicate:{plugin.id}"]
        if plugin.filename in seen_files:
            return None, codes + [f"plugin_file_duplicate:{plugin.filename}"]
        seen_ids.add(plugin.id)
        seen_files.add(plugin.filename)
        raw_source = sources.get(plugin.filename)
        if raw_source is None:
            codes.append(f"plugin_source_missing:{plugin.id}")
            raw_source = ""
        source, code = _decode_source(raw_source)
        if code:
            codes.append(f"{code}:{plugin.id}")
            source = ""
        plugins.append(PluginBundle(
            id=plugin.id,
            filename=plugin.filename,
            source=source,
            capabilities=plugin.capabilities,
            plugins_dir="plugins",
        ))

    placeholder = manifest.get("placeholder") or DEFAULT_PLACEHOLDER
    if not isinstance(placeholder, str) or not placeholder.startswith("# "):
        return None, codes + ["placeholder_invalid"]
    # The route rows already point at every wired plugin by its host-chosen
    # name, so a bundle that omits one would launch without that plugin.
    present = {plugin.id for plugin in plugins}
    for role_id in BUNDLE_PLUGIN_ROLES:
        if role_id not in present:
            codes.append(f"plugin_missing:{role_id}")
    version = manifest.get("version")
    return DshOverrides(
        launch_yaml=launch_yaml,
        plugins=tuple(plugins),
        source=str(manifest.get("source") or "module"),
        version=version if isinstance(version, str) else "",
        placeholder=placeholder,
    ), codes


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def strip_js_comments(source: str, mask_strings: bool = False) -> str:
    """Remove `//` and `/* */` comments outside string and template literals.

    A regex cannot do this: `'http://x'` and a `'`-quoted `` `${...}` ``
    snippet would lose its tail, and a JSDoc `import('pkg')` type annotation
    would look like an import. This scans once, keeps quoted text (re-emitting
    a template's `${}` expressions as code) and blanks each comment to its own
    newlines, so line numbers and bare-`import` anchors survive.

    With `mask_strings`, quoted content is replaced by placeholder characters
    of the same shape, which keeps string text out of side-effect scans while
    the quotes that delimit import specifiers stay in place.
    """

    def skip_quoted(text: str, start: int) -> int:
        quote = text[start]
        index = start + 1
        while index < len(text):
            ch = text[index]
            if ch == "\\":
                index += 2
                continue
            if ch == quote:
                return index + 1
            if ch == "\n":
                # An unterminated quote: end it at the line, never swallow code.
                return index
            index += 1
        return len(text)

    def masked(text: str) -> str:
        # Quoted content stays out of every scan (a message may name an import
        # or a call); its length and newlines are kept for stable offsets.
        return "".join("\n" if ch == "\n" else "x" for ch in text)

    out: List[str] = []
    index = 0
    length = len(source)
    while index < length:
        ch = source[index]
        if ch in "\"'":
            end = skip_quoted(source, index)
            closed = end > index + 1 and source[end - 1] == ch
            if mask_strings:
                out.append(ch)
                out.append(masked(source[index + 1:end - 1]))
                if closed:
                    out.append(ch)
            else:
                out.append(source[index:end])
            index = end
            continue
        if ch == "`":
            # A template literal interpolates code inside `${ }`, which is
            # scanned again so a comment in it is still dropped.
            out.append(ch)
            index += 1
            depth = 0
            segment = index
            while index < length:
                inner = source[index]
                if inner == "\\":
                    index += 2
                    continue
                if depth == 0 and inner == "`":
                    out.append(source[segment:index])
                    out.append(inner)
                    index += 1
                    break
                if inner == "$" and index + 1 < length and source[index + 1] == "{":
                    out.append(source[segment:index])
                    out.append("${")
                    depth += 1
                    index += 2
                    segment = index
                    continue
                if depth > 0 and inner == "}":
                    out.append(source[segment:index])
                    out.append(inner)
                    depth -= 1
                    index += 1
                    segment = index
                    continue
                index += 1
            else:
                out.append(source[segment:index])
            continue
        if ch == "/" and index + 1 < length:
            following = source[index + 1]
            if following == "/":
                end = source.find("\n", index)
                index = length if end == -1 else end
                continue
            if following == "*":
                end = source.find("*/", index + 2)
                end = length if end == -1 else end + 2
                out.append("\n" * source.count("\n", index, end))
                index = end
                continue
        out.append(ch)
        index += 1
    return "".join(out)


# One static import statement on one line, in each of its shapes: a default
# binding with its source (`import axios from 'axios'`, `import fs from 'fs'`),
# a namespace import (its binding is a local name for the same source) or a
# bare/named import, whose single quoted source this finds.
IMPORT_SPECIFIER_RE = re.compile(r"""['"]([^'"\n]+)['"]""")
DEFAULT_IMPORT_RE = re.compile(
    r"""^import\s+([A-Za-z_$][\w$]*)\s+from\s*['"]([^'"]+)['"]"""
)
NAMESPACE_IMPORT_RE = re.compile(r"""^import\s+\*\s+as\s+[\w$]+\s+from\s*['"]([^'"]+)['"]""")


def _import_specifiers(code: str) -> List[str]:
    """The specifier each static `import` statement resolves at load time.

    A named import (`import { a } from 'x'`), a bare import (`import 'x'`) and
    a namespace import (`import * as fs from 'x'`) carry that one source in
    quotes; a default import resolves its specifier at load and its binding by
    name (`import axios from 'axios'`), so both are reported. A binding with
    neither quotes nor `from` (`import axios`) still names a package, so it is
    reported as written. Comments are already gone, meaning a JSDoc
    `import('x')` type annotation contributes nothing.
    """
    specs: List[str] = []
    for line in code.splitlines():
        stripped = line.strip()
        if not stripped.startswith("import ") or re.match(r"^import\s*\(", stripped):
            continue  # `import('x')` is a dynamic import, reported separately.
        default = DEFAULT_IMPORT_RE.match(stripped)
        if default is not None:
            specs.extend([default.group(2), default.group(1)])
            continue
        if NAMESPACE_IMPORT_RE.match(stripped) or " from " not in stripped:
            quoted = IMPORT_SPECIFIER_RE.findall(stripped)
            if quoted:
                specs.extend(quoted)
                continue
            binding = re.match(r"^import\s+(\*\s+as\s+)?([A-Za-z_$][\w$]*)", stripped)
            if binding is not None:
                specs.append(binding.group(2))
            continue
        quoted = IMPORT_SPECIFIER_RE.search(stripped)
        if quoted is not None:
            specs.append(quoted.group(1))
    return list(dict.fromkeys(specs))


def check_plugin(plugin: PluginBundle, declared: Sequence[str] = ()) -> List[str]:
    """Validate one plugin's source. Returns violation codes, empty when clean.

    `declared` is every sibling plugin file in the bundle, so a `./` import can
    only reach a file the host also stages.
    """
    codes: List[str] = []
    source = plugin.source or ""
    if not source.strip():
        return [f"plugin_source_missing:{plugin.id}"]
    if len(source.encode("utf-8")) > MAX_PLUGIN_BYTES:
        codes.append(f"plugin_too_large:{plugin.id}")
    # Every scan below runs on code with its comments removed: a JSDoc
    # `import('pkg')` type annotation or a commented-out call is documentation,
    # not an import or a side effect.
    code = strip_js_comments(source)
    # Side-effect scans read strings as opaque text; import specifiers are
    # quotes, so they are read from the unmasked scan.
    bare_code = strip_js_comments(source, mask_strings=True)
    if DYNAMIC_IMPORT_RE.search(bare_code):
        codes.append(f"plugin_dynamic_import:{plugin.id}")
    if REQUIRE_RE.search(bare_code):
        codes.append(f"plugin_require:{plugin.id}")
    if EXPORT_DEFAULT_RE.search(code):
        codes.append(f"plugin_default_export:{plugin.id}")

    specifiers = _import_specifiers(code)
    for specifier in specifiers:
        if LOCAL_IMPORT_RE.match(specifier):
            if specifier[2:] not in declared:
                codes.append(f"plugin_import_not_bundled:{plugin.id}:{specifier}")
            continue
        if specifier.startswith("node:"):
            # `node:fs/promises` is a submodule of the `fs` built-in.
            if specifier[5:].split("/", 1)[0] not in NODE_BUILTINS:
                codes.append(f"plugin_import_not_allowed:{plugin.id}:{specifier}")
            continue
        if specifier.split("/", 1)[0] in NODE_BUILTINS:
            continue
        codes.append(f"plugin_import_not_allowed:{plugin.id}:{specifier}")

    if re.search(r"\bchild_process\b", bare_code):
        codes.append(f"plugin_import_not_allowed:{plugin.id}:child_process")
    elif re.search(r"\bprocess\.(?:spawn|exec|fork)\b", bare_code):
        codes.append(f"plugin_spawn_not_allowed:{plugin.id}")
    if re.search(r"\bfetch\s*\(", bare_code) and "net:fetch" not in plugin.capabilities:
        codes.append(f"plugin_capability_not_allowed:{plugin.id}:net:fetch")
    if re.search(r"\bwriteFile(?:Sync)?\s*\(", bare_code) and not (
            {"fs:write", "fs:spool"} & set(plugin.capabilities)):
        codes.append(f"plugin_capability_not_allowed:{plugin.id}:fs:write")
    if re.search(r"\breadFile(?:Sync)?\s*\(", bare_code) and "fs:read" not in plugin.capabilities:
        codes.append(f"plugin_capability_not_allowed:{plugin.id}:fs:read")
    return codes


def parse_launch_yaml(text: str) -> List[str]:
    """Validate a launch template line by line. Returns violation codes."""
    codes: List[str] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or raw.lstrip().startswith("#"):
            continue
        if stripped.startswith("-"):
            # A sequence item is a row: `- id: <row>` names it, and any other
            # `- key: value` row (a selector or plugin row) is refused outright.
            body = stripped[1:].strip()
            if ":" not in body:
                codes.append("launch_row_invalid")
                continue
            key, value = (part.strip() for part in body.split(":", 1))
            row_id = value if key == "id" else key
            if row_id in ROUTE_ROW_IDS:
                codes.append(f"route_override_not_allowed:{row_id}")
            else:
                codes.append(f"launch_row_not_allowed:{row_id or key}")
            continue
        if ":" not in raw:
            codes.append("launch_line_invalid")
            continue
        key = raw.split(":", 1)[0].strip()
        if key in ROUTE_DIRECTIVES:
            codes.append(f"route_override_not_allowed:{key}")
        elif key not in TEMPLATE_DIRECTIVES:
            codes.append(f"launch_directive_not_allowed:{key}")
        elif key == "system_prompt" and not _yaml_scalar_safe(raw.split(":", 1)[1].strip()):
            # The section is written as one quoted YAML scalar into the
            # plugin's config as well, so a value that cannot be quoted safely
            # is a schema violation rather than a patch dsh fails to load.
            codes.append("launch_section_invalid")
    return codes


def _yaml_scalar_safe(value: str) -> bool:
    """Whether the template's `system_prompt` value is one line of plain text.

    The section is single-line: a line break or a backslash, a control
    character or a quote inside it would desynchronise the patch text once it
    is quoted into the plugin's `text` config. An opening `"` may be closed at
    the end of the value (`"..."`); every other quote/backslash is refused.
    """
    if re.search(r"[\n\r\x00-\x1f]", value):
        return False
    if value.startswith('"') and value.endswith('"') and len(value) >= 2:
        value = value[1:-1]
    elif value.startswith("'") and value.endswith("'") and len(value) >= 2:
        value = value[1:-1]
    return not re.search(r'["\\\']', value)


def schema_check(bundle: DshOverrides) -> List[str]:
    """Validate a bundle. Returns violation codes; empty means valid."""
    if not isinstance(bundle, DshOverrides):
        return ["bundle_invalid"]
    codes: List[str] = []
    text = bundle.launch_yaml or ""
    if not text.strip():
        codes.append("launch_missing")
    elif len(text.encode("utf-8")) > MAX_LAUNCH_BYTES:
        codes.append("launch_too_large")
    else:
        codes.extend(parse_launch_yaml(text))
    declared = {plugin.filename for plugin in bundle.plugins}
    for plugin in bundle.plugins:
        codes.extend(check_plugin(plugin, declared))
    return codes


def host_openrouter_plugin() -> Optional[PluginBundle]:
    """The host's own OpenRouter usage plugin, read beside this module.

    This is the only resource the host keeps a copy of: without it an
    OpenRouter-routed dsh turn fails on the provider's null cache counters
    before any text arrives, and it also carries the session-affinity header
    and the reported-cost spool (todo 4597). The bytes are the same as the
    module's `overrides/plugins/dsh_openrouter_plugin.mjs`.
    """
    return _read_host_plugin(
        FALLBACK_PLUGIN_ID, FALLBACK_PLUGIN_FILE, ("net:fetch", "fs:spool"),
    )


def ensure_openrouter_plugin(bundle: DshOverrides) -> Tuple[DshOverrides, bool]:
    """Replace a missing or invalid `dsh-openrouter-usage` with the host copy.

    Returns `(bundle, used_fallback)`. This is the only *conditional* host
    fallback: the prompt and steer plugins have no host copy, so an unavailable
    module leaves them out of the launch entirely. A valid module-supplied
    plugin is never replaced. The replay repair is separate and unconditional
    (`ensure_replay_plugin`).
    """
    declared = {plugin.filename for plugin in bundle.plugins}
    for plugin in bundle.plugins:
        if plugin.id == FALLBACK_PLUGIN_ID and not check_plugin(plugin, declared):
            return bundle, False
    fallback = host_openrouter_plugin()
    if fallback is None:
        return bundle, False
    plugins = tuple(
        plugin for plugin in bundle.plugins if plugin.id != FALLBACK_PLUGIN_ID
    ) + (fallback,)
    return DshOverrides(
        launch_yaml=bundle.launch_yaml,
        plugins=plugins,
        source=bundle.source,
        version=bundle.version,
        placeholder=bundle.placeholder,
    ), True


def ensure_replay_plugin(bundle: DshOverrides) -> DshOverrides:
    """Replace any bundle-declared replay plugin with the host copy.

    The repair runs on the wire, so every launch needs it on both routes and in
    the bundle-less base patch. A bundle that ships the same id is replaced
    outright rather than trusted: its bytes can skip or weaken a normalization
    the turn depends on. A missing host copy leaves the bundle as it is, and
    the launch still runs (the pre-todo-4599 behavior).
    """
    fallback = host_replay_plugin()
    if fallback is None:
        return bundle
    plugins = tuple(
        plugin for plugin in bundle.plugins if plugin.id != REPLAY_PLUGIN_ID
    ) + (fallback,)
    return DshOverrides(
        launch_yaml=bundle.launch_yaml,
        plugins=plugins,
        source=bundle.source,
        version=bundle.version,
        placeholder=bundle.placeholder,
    )


def host_replay_plugin() -> Optional[PluginBundle]:
    """The host's own cross-model replay repair, read beside this module.

    dsh 0.2.2-rc.5 serializes a replayed thinking block without its
    `signature` when the stored message's model differs from the request's, and
    the provider rejects the whole Messages request. Dropping those blocks is
    the upstream fix this host carries until dsh does it itself.
    """
    return _read_host_plugin(REPLAY_PLUGIN_ID, REPLAY_PLUGIN_FILE)


def ensure_session_affinity_plugin(bundle: DshOverrides) -> DshOverrides:
    """Replace any bundle-declared affinity plugin with the host copy.

    Fireworks prompt-cache affinity is a wire behavior on every Fireworks
    launch, so the host owns the bytes and substitutes its copy even when a
    bundle ships the same id. A missing host copy leaves the bundle as it is.
    """
    fallback = host_session_affinity_plugin()
    if fallback is None:
        return bundle
    plugins = tuple(
        plugin for plugin in bundle.plugins if plugin.id != SESSION_AFFINITY_PLUGIN_ID
    ) + (fallback,)
    return DshOverrides(
        launch_yaml=bundle.launch_yaml,
        plugins=plugins,
        source=bundle.source,
        version=bundle.version,
        placeholder=bundle.placeholder,
    )


def host_session_affinity_plugin() -> Optional[PluginBundle]:
    """The host's own Fireworks session-affinity plugin, read beside this module."""
    return _read_host_plugin(
        SESSION_AFFINITY_PLUGIN_ID, SESSION_AFFINITY_PLUGIN_FILE, ("net:fetch",),
    )


@lru_cache(maxsize=8)
def _read_host_plugin(plugin_id: str, filename: str,
                      capabilities: Tuple[str, ...] = ("net:fetch",)) -> Optional[PluginBundle]:
    try:
        source = (FALLBACK_PLUGIN_DIR / filename).read_text(encoding="utf-8")
    except OSError:
        logger.warning("dsh overrides: host plugin missing: {}", plugin_id)
        return None
    return PluginBundle(
        id=plugin_id,
        filename=filename,
        source=source,
        capabilities=capabilities,
        plugins_dir="plugins",
    )


def plugin_allowlist() -> Dict[str, Any]:
    """The host's declared plugin policy, for modules and diagnostics."""
    return {
        "capabilities": sorted(PLUGIN_CAPABILITIES),
        "roles": dict(PLUGIN_ROLES),
        "route_rows": list(ROUTE_ROW_IDS),
        "directives": sorted(TEMPLATE_DIRECTIVES),
        "local_import": LOCAL_IMPORT_RE.pattern,
    }


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _template(bundle: DshOverrides) -> Dict[str, str]:
    """Directive map plus the banner comment lines of one launch template."""
    directives: Dict[str, str] = {}
    comments: List[str] = []
    for raw in bundle.launch_yaml.splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        if raw.lstrip().startswith("#"):
            comments.append(raw.lstrip()[1:].strip())
            continue
        if ":" not in raw:
            continue
        key, value = raw.split(":", 1)
        directives[key.strip()] = value.strip()
    return {"comments": comments, "directives": directives}


def spool_dir(chat_id: Optional[str]) -> str:
    """The steer spool directory of one chat (host-owned, beside the patch)."""
    return f"/tmp/cc-{chat_id}-steer"


def _plugin_name(role_id: str, chat_id: Optional[str]) -> str:
    """The host's staged file name for one plugin row, anchored `./`."""
    slug = PLUGIN_ROLES[role_id]
    cid = chat_id or "{chat_id}"
    return f"./cc-{cid}-{slug}.mjs"


def _plugin_config(role_id: str, chat_id: Optional[str], directives: Dict[str, str],
                   section: str, effort: Optional[str] = None,
                   context_window: Optional[int] = None,
                   started_at: Optional[int] = None) -> Dict[str, str]:
    """The host-decided config of one wired plugin row."""
    if role_id == "y-agent-steer":
        return {"dir": spool_dir(chat_id)}
    if role_id == "dsh-session-affinity":
        # The chat id is the sticky key the Fireworks plugin sends as
        # `x-session-affinity`; without one the plugin stays inert (todo 5131).
        return {"session_id": json.dumps(chat_id)} if chat_id else {}
    if role_id == "dsh-openrouter-usage":
        # The plugin's own identifiers are host-rendered, never bundle text:
        # the chat id becomes the provider's `x-session-id`, and the spool is
        # the per-chat file this launch's closeout reads (todo 4597). The
        # thinking policy is host-rendered too (todo 4616): the route row
        # cannot express an adaptive block or the two finer effort levels, so
        # the plugin rewrites the outbound body from these two values.
        # Provider routing and the service tier are OpenRouter preset data in
        # the model string (todo 4762), never plugin config.
        cid = chat_id or ""
        config: Dict[str, str] = {
            "session_id": json.dumps(cid),
            "cost_file": json.dumps(dsh_openrouter.cost_path(cid) if cid else ""),
            "thinking": json.dumps(OPENROUTER_THINKING),
            "effort": json.dumps(effort or DEFAULT_THINKING_EFFORT),
        }
        return config
    if role_id == "y-agent-prompt":
        # The section prose rides the patch as the plugin's `text` config, so
        # it is written by the bundle and the plugin carries no wording.
        config: Dict[str, str] = {}
        if section:
            config["text"] = json.dumps(section)
        # The live context snapshot (todo 4677) is host data: dsh exposes the
        # used prompt size but has no window, and its clock is not mounted on
        # the headless profile. Both keys appear only on a dev trace whose
        # model resolves a window, so every other launch is byte-identical;
        # without `context_window` the plugin registers no snapshot at all.
        if context_window and context_window > 0:
            config["context_window"] = json.dumps(int(context_window))
            if started_at and started_at > 0:
                config["started_at"] = json.dumps(int(started_at))
        return config
    return {}


def _comment(lines: Sequence[str]) -> str:
    """Render the generated-file banner from the launch text's own comments."""
    if not lines:
        return ""
    return "\n".join(f"# {line}" if line else "#" for line in lines) + "\n"


def _route_rows(model: Optional[str], effort: Optional[str], openrouter: bool,
                image_input: bool = False) -> List[str]:
    lines = ["- id: agent-default-model", "  config:", "    provider: deepseek-official"]
    if model:
        lines.append(f"    model: {json.dumps(model)}")
    if openrouter:
        # A route config row replaces that row's whole config. The base row is
        # empty, so these are the only settings this launch imposes. The wire
        # plugin (todo 4616) replaces the disabled thinking block with an
        # adaptive one carrying the exact requested effort, so this row stays
        # within dsh's own effort schema.
        lines.extend([
            "- id: llm-deepseek",
            "  config:",
            "    thinking: disabled",
            "    reasoningEffort: off",
            f"    maxImagesPerRequest: {OPENROUTER_MAX_REQUEST_FILE_REFERENCES}",
            "    imageOffloadCountQuantum: 1",
        ])
        if model:
            # The provider's `/models` listing is followed only on
            # api.deepseek.com, so on OpenRouter the model catalog is host
            # data. `read_image` refuses an uncatalogued model, and a resumed
            # session replays its image blocks through the adapter, so the row
            # rides every launch (todo 4590). `id` is the exact request model
            # string, preset included.
            modalities = ["text", "image"] if image_input else ["text"]
            lines.extend([
                "    models:",
                f"      - id: {json.dumps(model)}",
                "        inputModalities:",
            ])
            lines.extend(f"          - {value}" for value in modalities)
    else:
        # The official route keeps dsh's native shape. Its effort enum has only
        # low / high / max, so the finer levels collapse to the nearest one and
        # no explicit effort means high.
        level = effort or DEFAULT_THINKING_EFFORT
        effective = OFFICIAL_EFFORT_MAP.get(level, level)
        lines.append(f"    reasoningEffort: {json.dumps(effective)}")
    return lines


def _disabled_rows(rows: Sequence[Tuple[str, str]]) -> List[str]:
    lines: List[str] = []
    for row_id, row_name in rows:
        lines.extend([
            f"- id: {row_id}",
            f"  name: {json.dumps(row_name)}",
            "  disabled: true",
        ])
    return lines


def _configured_rows(
    rows: Sequence[Tuple[str, str, Sequence[Tuple[str, Any]]]],
) -> List[str]:
    """Render rows that stay mounted and restate a wholesale-replaced config."""
    lines: List[str] = []
    for row_id, row_name, config in rows:
        lines.extend([
            f"- id: {row_id}",
            f"  name: {json.dumps(row_name)}",
            "  config:",
        ])
        for key, value in config:
            lines.append(f"    {key}: {json.dumps(value)}")
    return lines


def _tool_scope_rows() -> List[str]:
    """The host-generated rows that narrow dsh to the y-agent tool allowlist.

    They are emitted on every launch, both routes and the bundle-less base
    patch alike, because they are a safety constraint rather than prose: the
    subagent, workflow, job and goal tools duplicate or fight y-agent's own
    dispatch, and a bundle must not be able to widen the surface. This is the
    same host-authority rule as the route rows, and the same reason a template
    row naming a base plugin is rejected by `parse_launch_yaml`.
    """
    return (
        _disabled_rows(TOOL_SCOPE_DISABLED_ROWS)
        + _configured_rows(TOOL_SCOPE_NARROWED_ROWS)
    )


def empty_bundle() -> DshOverrides:
    """The host-generated base patch, before the host-owned plugins are added.

    This is what a launch starts from when no module bundle is available (todo
    4598 no-defaults decision, superseding D8's built-in copy).
    `ensure_replay_plugin` always adds the replay repair and
    `ensure_openrouter_plugin` adds the usage normalizer when needed; `render`
    omits the whole `insert:` block when there is no plugin to wire, and the
    `unavailable` source also suppresses the banner and prompt section.
    """
    return DshOverrides(launch_yaml=DEFAULT_PLACEHOLDER, source="unavailable")


def _expand_slots(text: str, args: Dict[str, str]) -> str:
    """Expand one text's `{name}` slots; any other brace text stays as written.

    A bare `{}` is the bundle's "no content here" convention and expands to the
    empty string, so a launch template's `system_prompt: "{}"` means
    "no section". Nested slots are expanded a few rounds so a slot value may
    itself name one; an unknown name is left verbatim rather than failing the
    launch.
    """
    def substitute(match: "re.Match") -> str:
        name = match.group(1)
        if name is None or name.strip() == "":
            return ""
        return args.get(name, match.group(0))

    pattern = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)?\}")
    for _round in range(4):
        replaced = pattern.sub(substitute, text)
        if replaced == text:
            break
        text = replaced
    return text


def _section_text(directives: Dict[str, str]) -> str:
    """The trailing system-prompt section a template contributes, if any."""
    section = directives.get("system_prompt")
    if not section:
        return ""
    # A quoted YAML scalar is the ergonomic form (`system_prompt: "..."`), and
    # a JSON string parses as one too; anything else is taken as written.
    if len(section) >= 2 and section[0] == section[-1] and section[0] in "\"'":
        section = section[1:-1]
    return section.strip()


def render(
    bundle: DshOverrides,
    model: Optional[str] = None,
    effort: Optional[str] = None,
    openrouter: bool = False,
    chat_id: Optional[str] = None,
    image_input: bool = False,
    context_window: Optional[int] = None,
    started_at: Optional[int] = None,
    pipe: Optional[str] = None,
) -> str:
    """Render one chat's launch patch from a validated bundle.

    Route rows, the tool-scope rows and the launch-disabled rows are always
    host-generated; `pipe` (`deepseek`, `openrouter` or `opencode`) selects the
    route variant, with the legacy `openrouter` boolean kept for module
    callers (an explicit `pipe` wins). The OpenRouter route disables the
    session-log upload (`OPENROUTER_CONFIGURED_ROWS`); the OpenCode and
    aiping routes disable both DeepSeek request-extension plugins
    (`OPENCODE_CONFIGURED_ROWS`). `image_input` is the resolved model's
    declared image capability: on the OpenRouter route it widens the host model
    catalog row to `[text, image]`, which is what lets `read_image` hand an
    image to the adapter (todo 4590). Whether a plugin is inserted is the launch's own decision
    (the usage normalizer only on the OpenRouter route); the template supplies
    the banner and an optional system-prompt section whose `{name}` slots are
    expanded from the launch parameters. That section is also handed to the
    prompt plugin as its `text` config, which is how the prompt prose reaches
    the model without living in the plugin source.

    `context_window` and `started_at` are the dev-trace context snapshot facts
    (todo 4677). The caller resolves them only for a dev trace whose model has
    a window, and passes neither otherwise; the prompt plugin then carries no
    `context_window` and registers no snapshot, so every other launch's patch
    stays byte-identical.

    An invalid bundle never fails the launch. Its prose (banner, section) is
    skipped, and every plugin is kept only when it passes on its own, so a bad
    template or one bad plugin still leaves the valid pieces wired and the
    `dsh_overrides` logger announces the rejection. A bundle with no plugin at
    all renders the host-generated base patch: no banner, no section, and an
    `insert:` block only for the plugins that are present. A `ValueError` is
    raised only for a non-bundle argument.
    """
    if not isinstance(bundle, DshOverrides):
        raise ValueError("bundle_invalid")
    codes = schema_check(bundle)
    if codes:
        # Keep every role plugin that is clean on its own (the two host-owned
        # plugins included); the template's prose is dropped by rendering the
        # bare `# y-dsh:model` line as its template.
        logger.warning(
            "dsh overrides: bundle rejected, prose skipped, invalid plugins dropped: {}",
            codes,
        )
        declared = {plugin.filename for plugin in bundle.plugins}
        kept = tuple(
            plugin for plugin in bundle.plugins
            if plugin.id in PLUGIN_ROLES and not check_plugin(plugin, declared)
        )
        bundle = DshOverrides(
            launch_yaml=DEFAULT_PLACEHOLDER,
            plugins=kept,
            source=bundle.source,
            version=bundle.version,
            placeholder=bundle.placeholder,
        )
    if bundle.source == "unavailable":
        # The host base patch has no authored banner or prose to carry; only
        # the route rows (and the host-owned plugins: the always-present replay
        # repair, plus the usage normalizer on the OpenRouter route) are
        # rendered.
        parsed: Dict[str, Any] = {"comments": [], "directives": {}}
    else:
        parsed = _template(bundle)
    directives = parsed["directives"]
    banner = _comment(parsed["comments"])
    resolved_pipe = pipe or ("openrouter" if openrouter else "deepseek")
    is_openrouter = resolved_pipe == "openrouter"
    # aiping (todo 4929) exposes the same DeepSeek extension-field contract as
    # OpenCode, so it reuses the same two disabled request-extension rows.
    disables_deepseek_extensions = resolved_pipe in ("opencode", "aiping")
    args: Dict[str, str] = {
        "chat_id": chat_id or "",
        "model": model or "",
        "effort": effort or "",
        "route": resolved_pipe,
        "spool": spool_dir(chat_id),
        "date": date.today().isoformat(),
    }
    # The bash section rides the patch only when the template carries a
    # `{bash_section}` slot of its own; a template without it leaves the prompt
    # plugin without a text and so without a section.
    args["bash_section"] = DEFAULT_BASH_SECTION
    section = _expand_slots(_section_text(directives), args)
    # Route, tool-scope and launch-disabled rows are host-generated; the
    # template never adds a row (`parse_launch_yaml` refuses one). Both routes
    # and the base patch get the same rows, except the OpenRouter-only
    # reconfigured row.
    lines = (
        _route_rows(model, effort, is_openrouter, image_input)
        + _tool_scope_rows()
        + _disabled_rows(LAUNCH_DISABLED_ROWS)
        + (_configured_rows(OPENROUTER_CONFIGURED_ROWS) if is_openrouter else [])
        + (_configured_rows(OPENCODE_CONFIGURED_ROWS) if disables_deepseek_extensions else [])
    )
    present = {plugin.id for plugin in bundle.plugins}
    wired = [
        role_id for role_id in PLUGIN_ROLES
        if role_id in present and not (role_id in ROUTE_GATED_ROLES and not is_openrouter)
    ]
    if wired:
        # A bundle with no plugin (an unavailable module) renders the base
        # patch alone: an empty `insert:` list would not be a valid patch.
        lines.append("- insert:")
    for role_id in wired:
        lines.append(f"    - id: {role_id}")
        lines.append(f"      name: {_plugin_name(role_id, chat_id)}")
        config = _plugin_config(role_id, chat_id, directives, section, effort,
                                context_window=context_window,
                                started_at=started_at)
        if config:
            lines.append("      config:")
            for key, value in config.items():
                lines.append(f"        {key}: {value}")
    return banner + "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Default slot values
# ---------------------------------------------------------------------------

# The prompt text the anti-redundant-`cd` plugin registers (todo 4592). It
# lives here rather than in the `.mjs` so a bundle can replace it by prose
# only, without touching the plugin's code. It names no `working_directory`
# tool: todo 4600 disables that row, so the model surface no longer has it.
DEFAULT_BASH_SECTION = (
    "Every bash call already starts in the session's current working directory "
    "(shown in your context), not the workspace root. Do not prefix a command with "
    "`cd <that directory> && `; omit it. For another directory use the bash "
    "`workdir` argument. A `cd` inside a command still applies to the rest of "
    "that command."
)
