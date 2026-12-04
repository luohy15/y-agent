"""Anti-redundant-`cd` prompt section for a headless dsh turn (todo 4592).

dsh starts every bash call in the session's working directory, yet the model
often prefixes commands with `cd <that same directory> &&`. The prompt never
says the fresh shell already starts there, so this module stages a small
Cordis plugin that adds one positive system-prompt section and, for every agent
it sees created, re-registers the registry bash tool definition with a corrected
description and `workdir` parameter description. It is staged beside the launch
patch under `/tmp` and named with a `./` path anchored by the dsh loader (the
same scheme as the live-steer and OpenRouter plugins).

The plugin changes prompt text only: shell semantics, cross-directory commands
and worktrees keep working through an explicit `cd` or the bash `workdir`
argument.
"""

from pathlib import Path

PLUGIN_FILENAME = "dsh_prompt_plugin.mjs"


def plugin_name(chat_id: str) -> str:
    """The insert name written into the launch patch."""
    return f"./cc-{chat_id}-prompt.mjs"


def plugin_path(chat_id: str) -> str:
    return f"/tmp/cc-{chat_id}-prompt.mjs"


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
