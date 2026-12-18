# Mac Bilibili cookie API watcher

A GUI-session LaunchAgent watcher on Roy's Mac that answers short cookie
requests from y-agent. It polls the authenticated API for one pending request,
extracts only `.bilibili.com` Chrome cookies, and posts the short-lived result
back to the API.

Security and privacy invariants:

- Never run `y link fetch`; the watcher only extracts and returns cookies.
- Never print cookie names or values and never store cookies locally. Logs
  contain only request id, status, error code, cookie count, byte count and
  duration.
- Only `.bilibili.com` cookies are extracted; all failures keep the fetch from
  reaching Oxylabs.
- The watcher runs in the GUI session (Aqua) so it can read Chrome's keychain
  key.

The support directory `/Users/roy/.y-agent/link-cookie-queue/` is mode 0700
with files 0600; it holds only the single-instance lock and logs (the old file
queue and heartbeat are retired). The watcher reads the bearer token and API
base URL from `~/.y-agent/auth.json` (or the documented environment override)
and talks to the pending/result endpoints. The API stores the encrypted-capable
cache in the owner's shared `link_cookie_state` row and requests/results in
`link_cookie_request`. The API considers the watcher alive when its last poll
was within 30 seconds; server state, not local heartbeat files, is
authoritative.

The plist in this directory is the source for installation/uninstallation
commands. After a Python or tool upgrade, re-run a read-only extraction check
to confirm the keychain ACL still allows `/usr/bin/security`.
