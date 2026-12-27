"""Fireworks session affinity for a headless dsh turn (todo 5131).

Fireworks/Nexus caches a prompt prefix best when a session's requests stay on
one upstream. The staged plugin (`dsh-session-affinity`, staged as
`cc-<chat_id>-affinity.mjs`) wraps the turn's fetch and adds
`x-session-affinity: <chat_id>` to requests to `api.fireworks.ai`; the chat id
is host-rendered config, matching the `claude_code` route's sticky key. Every
other host, and a launch with no chat id, passes through unchanged. The plugin
bytes are host-owned (`agent.dsh_overrides`); this module only names and
places them.
"""


def plugin_path(chat_id: str) -> str:
    return f"/tmp/cc-{chat_id}-affinity.mjs"


def install(client, chat_id: str, source: bytes) -> None:
    """Stage the plugin bytes beside the launch patch for this turn."""
    sftp = client.open_sftp()
    try:
        with sftp.open(plugin_path(chat_id), "wb") as f:
            f.write(source)
    finally:
        sftp.close()
