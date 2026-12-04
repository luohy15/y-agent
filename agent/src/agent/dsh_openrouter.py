"""OpenRouter response normalization for a headless dsh turn (todo 4583).

dsh's native Messages adapter rejects OpenRouter's null cache counters
(`cache_read_input_tokens` / `cache_creation_input_tokens`) with
`MALFORMED_RESPONSE` before any text arrives. The staged
`dsh_openrouter_plugin.mjs` wraps the turn's fetch and rewrites those two usage
fields to 0 on OpenRouter Messages event streams only; the provider route,
request shape and model stay unchanged.

The plugin is staged beside the launch patch under `/tmp`, so the launch patch
names it with a `./` name anchored by the dsh loader (the same scheme as the
live-steer plugin).
"""

from pathlib import Path

PLUGIN_FILENAME = "dsh_openrouter_plugin.mjs"


def plugin_name(chat_id: str) -> str:
    """The insert name written into the launch patch."""
    return f"./cc-{chat_id}-openrouter.mjs"


def plugin_path(chat_id: str) -> str:
    return f"/tmp/cc-{chat_id}-openrouter.mjs"


def plugin_source() -> bytes:
    """The plugin bytes, read beside this module in the deployed agent tree."""
    return Path(__file__).with_name(PLUGIN_FILENAME).read_bytes()


def install(client, chat_id: str) -> None:
    """Stage the plugin beside the launch patch for this turn."""
    sftp = client.open_sftp()
    try:
        with sftp.open(plugin_path(chat_id), "wb") as f:
            f.write(plugin_source())
    finally:
        sftp.close()
