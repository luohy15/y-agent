---
title: CLI EC2 File Transfer
type: prd
project: y-agent
feature: cli-file-transfer
status: active
---

# CLI EC2 File Transfer

## Motivation

The operator needs a first-class, Mac-side way to push selected local files to the EC2 host and pull files back later, using the same SSH identity already used for day-to-day access. Ad-hoc rsync one-liners are easy to get wrong (host, remote mkdir, dry-run, excludes) and do not share the CLI's known default VM target. The original need was offline backup of valuable Mac data before a device handover; the durable product need is a small, generic bidirectional transfer surface under the `y` CLI, without baking personal inventory into the public repo.

## Decisions

- Transfer lives only under `y file upload` and `y file download`; the short-lived flat top-level upload verb is retired. The group moved into the file module as a lazily resolved CLI command with no change to options, output, host resolution, rsync argv, or dry-run semantics. Historical private backup inventory and cleanup plans stay outside this PRD.
- Both directions shell out to system `rsync` over SSH; transfer is not reimplemented in paramiko. Auth is Mac-local SSH agent/config/default keys only, and the CLI writes no server-side secret to disk. A non-interactive SSH preflight fails fast on missing auth, and a preflight checks rsync presence before any transfer.
- The default host comes from the authenticated API's VM config named `default`, with a `--host` override. Paths are always user-supplied; each basename is preserved under `--dest`; upload default dest is `~/luohy15/backup/mac`; download mirrors the rules. A leading `~/` in a remote path expands on the remote shell rather than creating a literal tilde directory (shipped correctness constraint).
- Default rsync behavior is incremental archive/compress/partial with progress; `-n` / `--dry-run` prints the exact command and transfers nothing; `--mirror` opts into delete and is never default; `--checksum` is a content-verify pass; repeatable `--exclude` skips patterns. Missing local upload sources fail before any network work. Per-source progress headers and a final summary report the run; any failed source exits nonzero.
- Upload and download share one implementation of host resolution, preflight, rsync flag construction, and tilde-safe remote directory handling.
- Privacy: no personal filenames, named source groups, default personal inventories, or credential-group gating appear in code, help, or docs; sensitive backup planning remains in private notes.

## Out of Scope

- Hardcoded personal file inventories, named backup groups, or credential-group gating in the public CLI.
- Server-side or worker-initiated transfers using DB-stored SSH keys.
- Cloud object-store backends (S3/rclone) as an alternative transport.
- Automatic discovery of what should be backed up (git dirty scans, Photos library, Keychain, TCC-protected trees).
- Encryption-at-rest policy, key rotation, or credential lifecycle for the backup corpus.
- A GUI or web UI for transfers.
- Preserving a long-term dual CLI surface.
- Changing the EC2 directory scheme beyond the default destination root.
