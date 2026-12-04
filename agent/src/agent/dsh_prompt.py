"""Anti-redundant-`cd` prompt section for a headless dsh turn (todo 4592).

dsh starts every bash call in the session's working directory, yet the model
often prefixes commands with `cd <that same directory> &&`. The prompt never
says the fresh shell already starts there, so this module stages a small
Cordis plugin that adds one positive system-prompt section and, for every agent
it sees created, re-registers the registry bash tool definition with a corrected
description and `workdir` parameter description. It is staged beside the launch
patch and named with a `./` path anchored by the dsh loader (the same scheme as
the live-steer and OpenRouter plugins).

The plugin bytes are supplied by the launch's overrides bundle (todo 4598,
`agent.dsh_overrides`); this module only names and places them, so the uniform
section prose can be published through the `agent` module instead of a
redeploy. The plugin changes prompt text only: shell semantics, cross-directory
commands and worktrees keep working through an explicit `cd` or the bash
`workdir` argument.
"""


def plugin_path(chat_id: str) -> str:
    return f"/tmp/cc-{chat_id}-prompt.mjs"


def install(client, chat_id: str, source: bytes) -> None:
    """Stage the plugin bytes beside the launch patch for this turn."""
    sftp = client.open_sftp()
    try:
        with sftp.open(plugin_path(chat_id), "wb") as f:
            f.write(source)
    finally:
        sftp.close()
