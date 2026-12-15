# Mac Bilibili cookie queue watcher

A GUI-session LaunchAgent watcher on Roy's Mac that answers short cookie
requests from the host. It extracts only `.bilibili.com` Chrome cookies and
writes them to a short-lived result file. It never runs `y link fetch`, never
prints cookie values, and never stores cookies beyond the request.

## Files on the Mac

Queue root: `/Users/roy/.y-agent/link-cookie-queue/` (directories `0700`, files
`0600`).

- `inbox/<request_id>.json`: request written by the host (`version`, `request_id`,
  `provider`, `created_at`, `expires_at`; TTL 60s).
- `processing/<request_id>.json`: request claimed by the watcher while extracting.
- `outbox/<request_id>.result.json`: result read and deleted by the host.
- `logs/watcher.log`: request id, status, error code, cookie count, byte count,
  duration only.
- `heartbeat.json`: rewritten on every watcher pass (StartInterval 5s).
- `watcher.lock`: single-instance `flock` lock.
- `watcher.py`: copied from this repository directory.

No raw cookie values or extraction subprocess output are logged. Result files
older than 5 minutes are deleted on the next pass.

## Install

Copy the assets to the Mac and set permissions:

```bash
install -d -m 700 /Users/roy/.y-agent/link-cookie-queue/{inbox,processing,outbox,logs}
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

```bash
cat /Users/roy/.y-agent/link-cookie-queue/heartbeat.json
ls -ld /Users/roy/.y-agent/link-cookie-queue /Users/roy/.y-agent/link-cookie-queue/inbox
```

The host helper treats a heartbeat older than 30 seconds as `mac_unavailable`.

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
```

Before removing the queue directory, confirm no plaintext result is waiting:

```bash
ls -la /Users/roy/.y-agent/link-cookie-queue/{inbox,processing,outbox}
rm -rf /Users/roy/.y-agent/link-cookie-queue
```

## Error codes

`keychain_unavailable`, `login_cookie_missing`, `cookie_missing`,
`cookie_too_large`, `invalid_request`, `expired`, `timeout`, `extract_failed`.
All failures keep the fetch from reaching Oxylabs.
