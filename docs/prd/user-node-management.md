---
title: User node management
type: prd
project: y-agent
feature: user-node-management
status: active
---

# User node management

## Motivation

Each user's default EC2 execution node has been provisioned by hand: instance, security groups, RDS rules, SSH key, environment, file service, and `vm_config` row. Two onboardings exposed the failure modes. On Wu's node (user 126, todo 4490) an RSA key failed under `paramiko.Ed25519Key`, and two security-group drift incidents later broke file-service database access and the idle-stop probe's control-plane SSH 22 path (todos 5100 and 5115). On user 59's node (todo 5115) the `vm_config.default` row was registered with an empty `api_token` envelope, so handoff failed with an unparseable OPENSSH private key; that node also ran with the shared database URL and JWT secret, reading tenant-encrypted rows directly. The confirmed design (2026-12-27) turns the node lifecycle into one idempotent, auditable, maintainer-controlled host capability instead of per-node manual operations. A separate `y-module` was rejected: execution-node access, `vm_config`, and the kernel tables are host-owned, and the module contract has no SSH or AWS control.

## Decisions

### Ownership and execution model

- Node lifecycle is a host-side capability in `y-agent`, not a `y-module`; `vm_config` remains the single node registry with no parallel registry. AWS resource ownership is expressed by resource tags and the lifecycle audit table, not by new registry fields unless a long-lived need appears. A future Web management view reaches this capability through a host route.
- The lifecycle runs as idempotent maintainer-run scripts with `y node` entry points plus a scheduled read-only health sweep, and every provisioning or upgrade action supports `--dry-run` that prints the planned resources and writes nothing to AWS or the database. A broader maintainer API and an optional Web management view are deferred.
- v1 executes under the maintainer's AWS profile. The control-plane instance role keeps its describe/start/stop scope; a dedicated least-privilege provisioning role (scoped to management-tagged resources in this account, never wildcard EC2) is evaluated later and is not granted now.
- Every AWS write requires separate named authorization. Instance destruction never runs automatically.

### Scope, defaults, and provisioning

- v1 manages one `default` EC2 node per user; additional EC2 instances require approval. Non-default, jump, and Mac nodes stay manually registered under [multi-machine-execution](multi-machine-execution.md).
- Default template: t3.small, AL2023 from the latest SSM AMI, 32 GiB gp3 encrypted root volume, hibernation enabled, IMDSv2 required, no instance profile, no public IP or EIP. Per-user size or network exceptions require confirmation.
- Resources carry cost and ownership tags (`y-agent:managed`, user, node, template version); quota and cost threshold alerts reconcile against those tags.
- Provisioning is idempotent and re-entrant: a rerun reuses the existing instance, security group, key, and rules instead of creating duplicates, and a failed step preserves state and can be resumed. The checklist covers creating or importing an ed25519 key, SSH verification, `/Users/roy/luohy15` symlinked to the node home, checkout of a pinned SHA, mode-0600 node `.env`, `uv sync --locked`, file-service install, sleep hook, workspace, CLI, kernel-skill readiness, and NOPASSWD sudo for the node user.
- Each node gets a dedicated security group: TCP 8080 and 22 open only to the control-plane security group, with jump nodes also allowing the default-node source on 22. Tenant nodes have no TCP 5432 egress to RDS and no matching RDS ingress rule. A developer default node keeps the RDS path only when it uses direct DB mode. Existing template manual rules converge to this checklist.
- A provisioned node must satisfy the full [vm-wake-lifecycle](vm-wake-lifecycle.md) enrollment checklist so idle-stop and wake work without manual repair.

### Data plane, isolation, and trust boundary

- Tenant default nodes have no database credentials and no network path to RDS: their environment and unit contain no `DATABASE_URL` or `JWT_SECRET_KEY`, and their security group has no 5432 or RDS rule. Authentication, user admission, metadata access, and default-node/instance binding happen through the control-plane API and file relay; the control plane signs an internal request context that the node verifies, and the node file service performs only local filesystem work plus signature-context and local-instance-id validation. Database-backed file operations (note rename guard and delete cleanup, `list-notes-at-path`, upload job lease and state, photo admission and binding) move to control-plane APIs.
- A developer (maintainer) default node may retain direct database access as a confirmed exception, and the direct-DB file-service mode stays available there. Tenant nodes no longer need per-tenant database roles or RLS. The exact signing contract and file-service migration surface belong to implementation, not this PRD.
- Node login allows sudo, implemented as NOPASSWD for the non-interactive SSH path. The node user can obtain root. Tenant isolation does not depend on OS permission restriction; that root-capable node account is a known trust boundary, and [hosted-tenant-confidentiality](hosted-tenant-confidentiality.md) records the matching plaintext-access limitation.

### Registry, registration gate, and keys

- Writing a `default` row's EC2 fields and provisioning a user's default node are maintainer-only; ordinary users read their own node information without keys. Encrypted `vm_config` columns are written through the API and service layer, never raw SQL.
- Each user's default node has its own ed25519 key. The private key is stored encrypted in `vm_config.api_token`; registration and health checks reject an empty key or any key not parseable as Ed25519 (RSA keys are rejected) with a clear error. Rotation writes and verifies the new key before removing the old one. Keys never appear in lists, responses, logs, or audit rows.
- Registering a default EC2 node requires the instance to belong to this account and VPC, carry the management tags, and match the configured endpoint. Another user's or a fabricated instance id is rejected without writing the database.

### Upgrade, health, bot config, and destruction

- Node code version comes from the control plane's `REVISION` or a fixed SHA. The control plane pushes and restarts the file service on one or more nodes, verifies version readback and health, records each node's current version, and supports rollback to the previous release.
- A read-only health check runs every five minutes through the existing scheduler and reuses existing node liveness fields: EC2 state, SSH reachability, file-service `/health`, node `REVISION` against the target, and recent idle-stop decisions. It never wakes a hibernating node, adds no node-local cron, and reports an anomaly once through the existing gateway.
- Default bot and relay configuration is generated from a template bound to per-user credentials: model and routing configuration may be copied, maintainer provider keys never are, and the template version is recorded.
- Destruction is maintainer-only and irreversible. It first disables new entry to the node and refuses while any chat or process is running there, then terminates the instance (no snapshot retained unless explicitly requested) and removes the security group, key, RDS rules, and `vm_config` row. `--dry-run` lists every resource that would be deleted. An append-only lifecycle audit table records action, actor, user id, node, AWS resource ids, template version, result, and time for every provision, register, upgrade, disable, and destroy; it never records keys or credentials.

## Out of Scope

- Implementing node lifecycle as a `y-module` or in a parallel registry.
- Automatic extra-EC2 provisioning, autoscaling or automatic resizing, a billing system, automatic admission revocation, or rewriting chat routing, idle-stop, or hibernation algorithms (owned by [multi-machine-execution](multi-machine-execution.md) and [vm-wake-lifecycle](vm-wake-lifecycle.md)).
- Provisioning or destroying non-default, jump, or Mac nodes; they remain manually registered.
- Repairing the live user 59 empty-key incident operationally (trace 5115).
- Per-tenant database roles or RLS for tenant default nodes.
- A dedicated control-plane least-privilege provisioning IAM role, a broader maintainer API, and a Web management view (not yet designed).
