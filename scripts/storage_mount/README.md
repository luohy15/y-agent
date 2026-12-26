# Workspace storage cutover tools (todo 5069)

Local scripts backing the S3 Files workspace cutover plan
`assets/5069-file-cdn-fallback/proposal-5069-storage-architecture.md`.
They encode the proposal's selection boundary, metadata format, bisync
retirement, and EC2 cutover/rollback steps. Defaults are dry-run/read-only;
mutating commands require an explicit `--apply` / `--apply-uploads` flag and
are executed only in the separately authorized T6 window.

Run from a y-agent checkout with its Python 3.11 environment:

```bash
.venv/bin/python -m scripts.storage_mount.<tool> ...
```

## Tools

- `inventory.py` (T1): scans the local workspace and the bucket (or an offline
  bucket manifest), writes `local-manifest.jsonl`, `bucket-manifest.jsonl`,
  `reconcile-diff.jsonl`, and `reconcile-report.json`. It classifies reserved
  direct-write prefixes, historical excluded prefixes, sensitive paths, local
  EBS exclusions, and included paths, and never writes S3.
- `backfill_metadata.py` (T2): idempotently server-side copies each included
  object to itself with merged `file-owner` / `file-group` /
  `file-permissions` metadata and preserved content headers, creates/updates
  included directory markers (keys ending in `/`), and refuses non-included
  paths. Supports `--checkpoint`, `--resume`, `--workers`, and
  `--max-requests-per-second`.
- `bisync_reconcile.py` (T3): `status` inspects routine `859096`,
  `scripts/sync.sh`, rclone processes, and the two stale sockets; `disable`
  disables the routine and replaces the `scripts/sync.sh` bisync entry with a
  refusing stub while keeping the original at `scripts/sync.sh.pre-5069` and
  leaving `.sync-filter` untouched; `reconcile` writes upload and stale plans
  from the T1 diff and optionally uploads only missing/changed included files
  without deleting stale objects; `clean-sockets` removes only the two stale
  Unix sockets after checking they are sockets and inactive.
- `ec2_cutover.py` (T5): `build-bind-manifest`, `preflight`, `render-config`,
  `install-config`, `switch`, `bind-apply`, `bind-umount`, `verify`, `status`,
  `unmount`, and `rollback`. `switch` atomically renames the workspace to
  `<workspace>.ebs-5069`, mounts the configured filesystem at a fresh empty
  workspace, and applies the bind manifest. `rollback` unmounts binds and the
  S3 Files mount, preserves the mountpoint directory as
  `<workspace>.mounted-5069`, moves the EBS copy back, and restores fstab /
  service unit backups without re-enabling bisync.

## EC2 configuration

`ec2/cutover.example.json` has the placeholders for the production filesystem
id, access point, installed config directory, and bind manifest. The
filesystem/access point/mount targets and `amazon-efs-utils` >= 3.0.0 are
created/installed in the authorized T6 window; `preflight` checks the host
client, helper, workspace state, and bind sources read-only. The rendered
`fstab` entry carries `_netdev` and never `nofail`; the
`ec2/s3files-bind.service.template` unit orders after the remote mount with
`RequiresMountsFor` and runs `bind-apply` on start and `bind-umount` on stop.
`install-config` copies the bind manifest and a rewritten config to
`/etc/y-agent/`, backs up `/etc/fstab` once as `/etc/fstab.pre-5069`, writes
the unit, and reloads/enables it. Installing config does not mount or move
anything.

## Safety boundaries

- Reserved direct-write prefixes (`voice/`, `voice-parts/`, `.agents-archive/`,
  `lifelog/link/`, `files-v/`, `files-p/`) are never selected for metadata
  backfill, upload, or bind.
- Sensitive paths (`.env`, `.credentials/`, `.secrets/`, `.cloudflare/`,
  `assets/secrets/`, `agent/claude-code/.claude.json`), SQLite files, and
  cache/build directories stay on EBS and are refused by selection rules.
- Stale included objects are listed only; deleting them requires separate
  authorization.
- `rollback` never restores bisync; re-enabling it is a separate decision.
