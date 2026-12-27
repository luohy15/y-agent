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
- Every five minutes the worker considers Linux endpoints with one unambiguous EC2 identity: an address matching the AWS-described instance on port 22, or the operator-managed endpoint tag. A non-EC2 alias on its own owner's EC2 anchor shares the anchor wake path. An alias with no wake path, conflicting identity, unsupported platform, unknown activity, or failed probe prevents a stop.
- A scheduled routine command is not user activity: it never renews activity, so a frequent monitor cannot keep a node awake. Each routine command holds an instance-scoped lock for its run plus a minute and refuses to start while the idle-stop lock is live; the sweep holds the idle-stop lock and refuses while any routine lock on that instance is live, so a command is never hibernated mid-run and never starts under a stop. A routine created with `wake_vm=false` skips a stopped node and records `skipped: node asleep` instead of starting it; `wake_vm=true` (default) keeps the previous behavior.
- An optional per-node idle guard command runs over SSH on the same connection as the connection probe, with the node's own login and a 5s timeout. Exit 0 confirms no work of its own; non-zero, timeout, or error yields `guard_busy` and blocks hibernation. A dry run executes the guard too.
- The worker requires 900 seconds of inactivity, no running SQL chat or DynamoDB process on the target or through the anchor, and no other established SSH session. It locks the physical instance, probes without waking, and rechecks registry and activity before requesting hibernation. A launch touches activity before checking the same lock and waits through an in-flight stop. EC2 must reach `stopped` before starting; a jump node must accept SSH through its anchor before launch. A normal stop is never substituted for hibernation.
- The sweep checks enrolled Linux jump instances before their anchors and keeps an anchor up if any dependent cannot be confirmed stopped; a dry run uses the same order without changing power state. If an anchor is already asleep, the sweep never wakes it for a probe. It can use an existing direct default registration of the same endpoint; otherwise it retries after the next normal anchor wake. A failed probe never authorizes hibernation.
- File delivery requests (`/api/module/file/*`) go from CloudFront to the control plane's nginx and the file relay, which verifies the caller credential, checks admission and default-node/instance binding, signs a short-lived internal request context, and forwards to the default EC2 node's file service on port 8080; node port 8080 is reachable only from the control-plane security group ([control-plane-ec2](control-plane-ec2.md), [user-node-management](user-node-management.md)). Photo objects and pins live in the default node's local store (`Y_AGENT_PHOTO_STORE_DIR`, default `$Y_AGENT_HOME/assets/photo-store`), and uploads targeting that node place bytes in its local filesystem; the S3 photo bucket, upload staging bucket, and upload queue are retired. Hibernating the node needs no file-mirror catch-up, S3 pointer updates, or stop marker, so the sweep stops the idle node directly.
- When the default node is hibernating, CloudFront answers file requests with 502/503/504; the web client calls the lightweight authenticated `POST /api/vm/wake`, which only starts the caller's default node and returns status with `retry_after`, then retries within a 120s cap. Non-idempotent requests never retry a 504. Host-side photo signing and upload authorization also wake the default node through the same launch path before returning signed URLs or upload routes, and wake failure surfaces as an unavailable error the client can retry. Uploads targeting another node use the control-plane temporary upload route and SSH/SFTP placement, waking a jump node through its anchor as needed. The wake endpoint never serves file bytes and never starts another user's or node's instance. The public static site is served by the always-on control plane's nginx (`/opt/y-agent/web`) through the CloudFront default behavior targeting `ControlPlaneOrigin`, not from the hibernating default node or the retired S3 website origin (`WebBucket`/`S3Origin`); static HTML and asset requests therefore need no wake path and do not fail while the default node hibernates. Web releases are deployed from the default node by `scripts/deploy-web.sh` (shared hashed assets, staged release, atomic `current` symlink, local checks, CloudFront invalidation, `--rollback`), and the single control-plane failure window covers both the static site and the API.
- Default EC2 node provisioning and its hibernation enrollment checklist (hibernation configuration, sleep hook, control-plane-only SSH 22 and file-service 8080 security-group rules, IMDSv2, encrypted volume, no public IP) are owned by [user-node-management](user-node-management.md). The sweep, wake path, and probes in this PRD are unchanged, and the scheduled read-only node health check never wakes a hibernating node.

## Out of Scope

- Node-local timers or cron entries for idle stop (retired in favor of the worker sweep).
- Hibernating a node with ambiguous EC2 identity, unknown activity, or a failed/busy probe.
- Replacing hibernation with a normal EC2 stop, or waking a sleeping anchor just to probe it.
- Per-node binary/path overrides; provisioning default EC2 nodes or converging their enrollment checklist ([user-node-management](user-node-management.md)); non-EC2 wake provisioning.

## Rollout and Acceptance

1. The maintainer applies the hand-written additive migrations before the new ORM/routine/sweep code runs, grants the worker describe access and stop permission only for enrolled instance ARNs, and confirms wake principals can start those nodes.
2. EC2 hibernation configuration is required for the actual memory size (configured option, guest swap/resume; `/swap` active after boot; runtime identity can log in). Maintainer enrolls EC2 jump nodes with both instance id and region, reading the existing row first and changing only those two fields. Retire the node-local timer and cron entry before the sweep runs. The sweep schedule defaults to enabled so a deploy does not turn it off; disable only to pause.
3. In a quiescent window, run the sweep dry-run and inspect decisions (no stop/wake), then verify EC2 reaches stopped, a chat wakes the same boot (unchanged boot ID), and SSH/launch are ready in under 600s. Do not exercise against an active control host.
