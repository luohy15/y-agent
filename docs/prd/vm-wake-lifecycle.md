---
title: VM Wake and Hibernation
type: prd
project: y-agent
feature: vm-wake-lifecycle
status: active
---

# VM wake and hibernation

## Motivation

Always-on EC2 execution nodes should hibernate when idle and wake on demand without losing user work or racing scheduled routines. Waking must be attributable to real activity, hibernation must never interrupt running work, and ambiguous identity or failed probes must fail toward keeping a node awake.

## Decisions

- Runtime work renews the node's activity timestamp on the execution node and its default SSH anchor. The timestamp is independent of SSH readiness; a missing activity timestamp does not protect a node. Configuration updates and no-wake usage refreshes do not renew activity.
- Opening an authenticated page or returning to a tab after at least 60 seconds hidden sends one fire-and-forget `POST /api/vm-config/wake` for the owner's default node. The endpoint runs the nowait wake/probe in a worker thread with a one-second budget, returns `{ready}` without blocking first paint, and counts as user activity (it renews the activity timestamp). Missing node configuration returns `{ready: false}`.
- Every five minutes the worker considers Linux endpoints with one unambiguous EC2 identity: an address matching the AWS-described instance on port 22, or the operator-managed endpoint tag. A non-EC2 alias on its own owner's EC2 anchor shares the anchor wake path. An alias with no wake path, conflicting identity, unsupported platform, unknown activity, or failed probe prevents a stop.
- A scheduled routine command is not user activity: it never renews activity, so a frequent monitor cannot keep a node awake. Each routine command holds an instance-scoped lock for its run plus a minute and refuses to start while the idle-stop lock is live; the sweep holds the idle-stop lock and refuses while any routine lock on that instance is live, so a command is never hibernated mid-run and never starts under a stop. A routine created with `wake_vm=false` skips a stopped node and records `skipped: node asleep` instead of starting it; `wake_vm=true` (default) keeps the previous behavior.
- An optional per-node idle guard command runs over SSH on the same connection as the connection probe, with the node's own login and a 5s timeout. Exit 0 confirms no work of its own; non-zero, timeout, or error yields `guard_busy` and blocks hibernation. A dry run executes the guard too.
- The worker requires 900 seconds of inactivity, no running SQL chat or DynamoDB process on the target or through the anchor, and no other established SSH session. It locks the physical instance, probes without waking, and rechecks registry and activity before requesting hibernation. A launch touches activity before checking the same lock and waits through an in-flight stop. EC2 must reach `stopped` before starting; a jump node must accept SSH through its anchor before launch. A normal stop is never substituted for hibernation.
- The sweep checks enrolled Linux jump instances before their anchors and keeps an anchor up if any dependent cannot be confirmed stopped; a dry run uses the same order without changing power state. If an anchor is already asleep, the sweep never wakes it for a probe. It can use an existing direct default registration of the same endpoint; otherwise it retries after the next normal anchor wake. A failed probe never authorizes hibernation.
- Before hibernating the default node, the sweep runs a bounded file-mirror catch-up over SSH: it reconciles the `pages/`, `journals/` and `notes/` mirror roots against a node-local checkpoint (EBS-backed state outside the workspace and backup) plus every S3 pointer for the owner, uploads new or changed files in bounded parallel batches as unique immutable `files-v/` versions, CAS-updates `files-p/` pointers, and removes pointers for deleted or renamed files. Each batch commits its pointer and checkpoint progress, so a timed-out catch-up resumes from the committed checkpoint on the next sweep. Any script failure, timeout or unverified upload refuses the stop with `guard_busy` and writes no marker; a dry run performs no catch-up and mutates no S3 object.
- A file-delivery stop marker is written only when the default node's catch-up actually ran and succeeded (S3 configured and default node), immediately before `stop_instances`, then bound to EC2's observed stop `StateTransitionReason` timestamp; non-default nodes and a missing bucket skip catch-up and write no marker. Any wake path invalidates the marker first, and a marker whose instance, region or stopped transition does not match is untrusted. A stopped node trusts `files-p/` pointers only with a matching marker; missing or mismatched markers (external stop/start, unparsed transition) fail closed to the EC2 read path.
- `POST /api/file/urls` never starts an instance. Running nodes validate every requested path with one read-only SSH batch stat (plus small-file sha256 under the batch byte budget) before reading pointers or signing URLs; a stat failure on a running node reads no S3 pointer and returns null. Stopped nodes read pointers only with a matching stop marker. No stop state or pointer is cached across requests.
- The shared private bucket's CloudFront policy appends `files-v/*` `s3:GetObject` for the existing distribution with an `AWS:SourceArn` condition and no wildcard principal, reusing the existing OAC, key group, cache policy and CORS response headers policy. Operational requirement: do not add a global 30-day expiration to `files-v/` because current pointer-referenced versions would be deleted; keep the existing lifecycle rules and clean unreferenced old versions from a separate maintenance task with a safety window.
- The initial full backfill of the md/notes mirror roots is an explicit worker action (`file_mirror_backfill`, optional `user_id` and `timeout_seconds`, default 840s), not a schedule; it runs the same chunked catch-up against an empty checkpoint and commits node-local checkpoint progress after each batch, so a rerun resumes where the previous run stopped.

## Out of Scope

- Node-local timers or cron entries for idle stop (retired in favor of the worker sweep).
- Hibernating a node with ambiguous EC2 identity, unknown activity, or a failed/busy probe.
- Replacing hibernation with a normal EC2 stop, or waking a sleeping anchor just to probe it.
- Per-node binary/path overrides or non-EC2 wake provisioning.

## Rollout and Acceptance

1. The maintainer applies the hand-written additive migrations before the new ORM/routine/sweep code runs, grants the worker describe access and stop permission only for enrolled instance ARNs, and confirms wake principals can start those nodes.
2. EC2 hibernation configuration is required for the actual memory size (configured option, guest swap/resume; `/swap` active after boot; runtime identity can log in). Maintainer enrolls EC2 jump nodes with both instance id and region, reading the existing row first and changing only those two fields. Retire the node-local timer and cron entry before the sweep runs. The sweep schedule defaults to enabled so a deploy does not turn it off; disable only to pause.
3. In a quiescent window, run the sweep dry-run and inspect decisions (no stop/wake), then verify EC2 reaches stopped, a chat wakes the same boot (unchanged boot ID), and SSH/launch are ready in under 600s. Do not exercise against an active control host.
