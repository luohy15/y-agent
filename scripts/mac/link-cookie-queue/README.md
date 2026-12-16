# Mac Bilibili cookie API watcher

A GUI-session LaunchAgent watcher on Roy's Mac that answers short cookie
requests from y-agent. It polls the authenticated API for one pending request,
extracts only `.bilibili.com` Chrome cookies, and posts the short-lived result
back to the API. It never runs `y link fetch`, never prints cookie values, and
never stores cookies locally.

## Files on the Mac

Support directory: `/Users/roy/.y-agent/link-cookie-queue/` (directory `0700`,
files `0600`). It holds only the local lock and logs; the old file queue and
heartbeat are retired.

- `logs/watcher.log`: request id, status, error code, cookie count, byte count,
  duration, or a poll error. No cookie names or values.
- `watcher.lock`: single-instance `flock` lock.
- `watcher.py`: copied from this repository directory.

The watcher reads the bearer token and API base URL from
`~/.y-agent/auth.json` (the normal `y login` file), or
`$Y_AGENT_LINK_COOKIE_API_URL` when set. Each poll is
`GET /api/link/cookies/pending`; a pending request is answered with
`POST /api/link/cookies/requests/<request_id>/result`. The API stores the
encrypted-capable cache in the owner's shared `link_cookie_state` row and the
request/result in `link_cookie_request`.

## Install

Copy the assets to the Mac and set permissions:

```bash
install -d -m 700 /Users/roy/.y-agent/link-cookie-queue/logs
install -m 600 watcher.py /Users/roy/.y-agent/link-cookie-queue/watcher.py
install -m 600 com.luohy15.y-agent-link-cookie.plist \
  /Users/roy/Library/LaunchAgents/com.luohy15.y-agent-link-cookie.plist
```

Bootstrap the GUI session (the watcher must run in Aqua to read Chrome's
keychain key):

```bash
launchctl bootstrap gui/501 /Users/roy/Library/LaunchAgents/com.luohy15.y-agent-link-cookie.plist
launchctl print gui/501/com.luohy15.y-agent-link-cookie
```

The plist uses `/Users/roy/.local/share/uv/tools/y-agent-cli/bin/python` (the
existing `y` tool environment, which provides `browser_cookie3`). After a
Python/tool upgrade, re-run a read-only extraction check to confirm the
keychain ACL still allows `/usr/bin/security`.

## Verify heartbeat

The API considers the Mac watcher alive when its last poll was within 30
seconds (`link_cookie_state.watcher_last_seen_at_unix`, updated by
`GET /api/link/cookies/pending`). Check the local log and the LaunchAgent:

```bash
tail -n 20 /Users/roy/.y-agent/link-cookie-queue/logs/watcher.log
launchctl print gui/501/com.luohy15.y-agent-link-cookie
```

## Logs

```bash
tail -n 50 /Users/roy/.y-agent/link-cookie-queue/logs/watcher.log
```

Log lines contain only timestamp, request id, status, error code, count, bytes,
and duration.

## Uninstall and cleanup

```bash
launchctl bootout gui/501/com.luohy15.y-agent-link-cookie
rm /Users/roy/Library/LaunchAgents/com.luohy15.y-agent-link-cookie.plist
rm -rf /Users/roy/.y-agent/link-cookie-queue
```

## Error codes

`keychain_unavailable`, `login_cookie_missing`, `cookie_missing`,
`cookie_too_large`, `invalid_request`, `expired`, `timeout`, `extract_failed`.
All failures keep the fetch from reaching Oxylabs.
