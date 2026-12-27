---
title: Hosted tenant confidentiality (L1)
type: prd
project: y-agent
feature: second-user-confidentiality
status: active
---

# Hosted tenant confidentiality (L1)

## Motivation

A future hosted tenant's classified content must be protected from ordinary Postgres dump/backup and S3 access without the server-held key. This is server-managed application-layer encryption, not E2EE, and it does not make the operator unable to read data. This PRD records the durable boundary, guarantee, custody, lifecycle, and migration decisions for L1.

## Decisions

### Boundary and guarantee

- The sole named existing-account migration exception is internal user 59 (`roy.luo@alphavantage.co`): 46 chats, 5 preferences, and 1 VM configuration (52 rows), possibly sealed by the separately approved migration. Every other existing account, including operator `luohycs@gmail.com` (85), stays plaintext (`enc_version=0`), ineligible, and without tenant keys. The API enable operation stays refused for every account; future activation remains gated by todo 4371 owner-scoped reads and remaining rollout checks. This code activates no node or provider, copies no operator credentials, and proves no tenant node usable.
- Module-owned tables (including IM, finance, food, vault) are outside L1 v1. Photos and upload bytes are outside L1 (they live in the default node's local photo-store and filesystem behind signed file-service routes, not application-layer encryption); photos remain maintainer-restricted. Voice objects are open to every admitted owner (todo 4484) but stay outside L1: the module's transcript columns are not in the registry, while voice originals and part uploads use application envelopes when their owner is encryption-active, with part identities authenticated before final assembly. No audited target photo/upload rows need migration.
- Homepage admission is separate (owned by [public-homepage-admission](public-homepage-admission.md)); it does not change encryption eligibility or activation.
- Classified encrypted content is unreadable from database or S3 copies alone; ids, metadata, enums, timestamps, counters, and blind-index equality remain visible. Legacy global links remain shared and plaintext; enabled-tenant links are per-user. Anyone with the master key, process memory, execution node, relay, provider access, or ability to replace running code can obtain plaintext. Tenant default execution nodes hold no database credentials and no network path to RDS; authentication, admission, and metadata go through the signed control-plane API path, while a developer (maintainer) default node may retain direct DB access. Node login allows NOPASSWD sudo, so the node user can obtain root; that is a known trust boundary owned by [user-node-management](user-node-management.md). Pre-migration plaintext remains in 7-day backups, snapshots, and existing logs until retention expires; log retention (30 days) is a separate operational change.

### Keys, custody, and rotation

- A self-managed 32-byte AES-256-GCM master key wraps a per-tenant 32-byte DEK and a separate blind-index key; no customer-managed KMS key or paid key service is created. Runtime resolution order is environment override, then the private file, then an explicitly targeted SSM parameter; any present invalid value fails closed and does not fall through. Empty targeting means dormant and no SSM call. Successful file/SSM reads cache in-process for 300 seconds; absence and errors are not cached. Missing/unknown keys, malformed config, and failed auth are closed errors; a missing key row never makes an encrypted value plaintext. Only unwrapped DEK material caches (bounded 10 minutes); every encrypted read re-queries the key row before reuse and there is no positive or negative tenant-state cache. Shred or rewrap reaches other processes on their next read; already-returned plaintext is not revoked.
- The canonical private key file lives outside the checkout, owned by the deployment user, mode 0600, with one off-machine recovery copy whose SHA-256 fingerprint is checked over exact bytes. Key material never goes in git, shell history, logs, CI output, or database rows; creating or placing keys needs named rollout authorization and the repository generates no master key. Losing every copy makes encrypted data unrecoverable.
- No tenant key material or GitHub secret passes to CloudFormation templates or CI; the template exposes no tenant-key parameter and deployment does not carry the key. The control-plane runtime reads the key parameter name from `/etc/y-agent/control-plane.env` (authoritative, root-owned mode 0600) and resolves the map from SSM. Production SSM copying (`/y-agent/tenant/master-key`) is a separate confirmed action that refuses dropping a key id or replacing existing id bytes and is not part of deploy. The shared-role SSM/KMS grant has one script owner, is not applied by deploy/CI, refuses without confirmation, and cannot be removed by stack rollback; the AWS-managed key policy still grants decrypt broadly in the account. The fail-closed pre-deploy guard rejects invalid config and checks schema and referenced master ids; CI does not run it. The control plane never receives the raw key map inline.
- Rotation puts old and new ids in file and SSM together with the new current id, rewraps DEK and blind-index keys, verifies all live references, then removes the old id; content envelopes do not change. A warm process may keep a master-key read for up to 300s; removing a referenced id fails closed including warm caches. Historical KEKs stay in protected custody for backups. A recovery drill restores the private file from the independent copy, checks its fingerprint, and unwraps a row without printing keys or plaintext.

### Lifecycle and migration

- DEK rotation retires the old row and creates an active key; old content stays readable through its envelope key id. Disable returns new writes to plaintext but still decrypts old content. Shred deletes live tenant key rows and clears the local cache; other processes check row existence on their next encrypted read. The operator cannot be shredded. Snapshots containing wrapped DEKs stay readable while the shared KEK exists; shred is not immediate erasure nor tenant isolation. Exact filters use a blind index; free text has no server index for enabled tenants, tag prefix search becomes exact, RSS alias rewrites stay owner-scoped, and set-based classified writes are refused. Invalid version-1 content fails closed; voice metadata selects decryption even after disable/shred.
- Schema changes are additive and never backfill. The tenant migration is an explicit, separately approved command, never a startup or deploy hook: it requires an available pre-migration snapshot, exact account confirmation, configured keys, quiesced production writers, and an operator checkpoint that account 59 is idle. It verifies inventory and fingerprints, seals only the three named tables, sets user 59 eligible, verifies zero remaining plaintext and read-back equality, and aborts on any inventory mismatch without automatic baseline refresh.
- Quiescence is an execution gate: stop the control-plane worker and scheduler (or otherwise drain their in-flight actions) before the migration, then restart them afterward. Required locks and a short lock timeout remain the hard guard; a delayed write re-reads key state and seals.
- Before commit, failure rolls back the entire migration. After commit, recovery requires the approved snapshot restore; no inverse plaintext migration or rollback to a reader lacking version-1 support is permitted. Deploy guards refuse unread databases, missing schema/key rows, or unconfigured referenced master ids. Snapshot/retention changes and live verification remain separate rollout gates.

## Out of Scope

- Tenant activation, node/provider provisioning (owned by [user-node-management](user-node-management.md)), operator credential copying, and proving tenant node usability (gated by todo 4371 and named rollout authorization).
- Per-tenant database roles or RLS for tenant default nodes; tenant nodes have no database credentials or network path to RDS.
- Module-owned tables, photos, upload bytes, and module transcript columns; covering them requires a module-side change.
- Customer-managed KMS keys, paid key services, E2EE, and any claim the operator cannot read content.
- Automatic migration hooks, backfills, inverse plaintext migration, or rollback to a pre-version-1 reader.
- Changing homepage admission rules; it preserves the same named accounts through its own explicit inventory.
