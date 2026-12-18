---
title: File Tree Navigation State
type: prd
project: y-agent
feature: filetree-navigation-state
status: active
---

# File Tree Navigation State

## Motivation

The Files sidebar is a working context, not a disposable directory listing. Losing expanded directories, selections, loaded branches, and scroll position when switching activities, refreshing, restarting the browser, or using another device forces the user to reconstruct their place and repeats directory requests. The first delivery kept context only in browser memory; the accepted requirement extends it across refresh, restart, and devices. Persisting paths also raises privacy (never crossing authenticated user boundaries) and staleness (filesystem entries are observations, not durable truth) constraints.

## Decisions

- Persist each authenticated user's File tree navigation snapshots in the existing owner-scoped backend preference store. The File module owns the snapshot schema, versioning, validation, context identity, path transforms, reconciliation, hydration, coalescing, and UI behavior; the host owns the generic preference transport and authenticated storage. No new table, migration, module API endpoint, or host capability is added.
- A snapshot is isolated by the full tree context: panel location (left or right), VM, and work directory. It stores expanded paths, selected paths and range anchor, loaded directory branches, and vertical scroll position; transient state (loading/errors/dialogs/drag/clipboard/upload progress/one-shot reveal) is never persisted. The payload is bounded and validated before use; eviction removes least-recently-used cached contexts or branches and never mixes contexts or drops the active context merely to satisfy the bound. Unknown future document versions fail safely to empty for the affected context only.
- The local in-memory snapshot is the synchronous render and interaction authority; the backend document is the durable authenticated replica used to hydrate it. A valid persisted context renders its cached root, expanded children, and scroll without first re-listing every branch; uncached directories fetch on demand. Hydration must not overwrite interaction that occurred after the read began (dirty/revision guard).
- Persisted directory entries are cached observations. Only a successful, well-formed directory listing may establish that an entry disappeared or changed type; non-2xx, permission, malformed, timeout, and network failures retain prior navigation state. Successful create, rename, move, delete, upload, refresh, and reveal update the snapshot only after the filesystem action succeeds. Rename and move remap exact-or-descendant prefixes; delete prunes them; create and upload refresh the destination; explicit Refresh re-lists root and expanded directories while keeping expansion and scroll; Collapse All clears expansion but retains loaded branches.
- Persistence is best-effort, asynchronous, and coalesced so interaction and scrolling never wait on a round trip. Before writing, the client merges its changed context into the latest known document so sibling contexts are preserved. Same-context concurrent edits are last-write-wins; there is no live multi-device merge. A failed write does not roll back local UI or replace state with an empty document.
- Persisted paths and entries are account-private: never included in module metadata, public demos, public shares, trace payloads, or unauthenticated routes, and nothing is fetched or written when signed out.
- File workspace persistence (open file tabs, active/preview tab, file descriptors) is separate state with its own keys and schema; neither embeds or rewrites the other.
- Reveal from chat and todo artifacts: clicking a directory path in an authenticated chat asks the host to show it in the left Files tree; the todo artifact list asks for the right Files panel (todo 4787). Callers send a one-shot reveal with path, optional location (default left), and optional work directory; the host gives each call a new nonce, keeps untouched location contexts, and switches/opens the target sidebar without changing the other panel or activity-bar pins. Whether the path is a directory and how ancestors expand stay with the File panel; the reveal is not a second expansion authority and not part of the persisted snapshot. Public and snapshot viewers get no file-reference resolver. A chat whose VM is not the default still reveals against the left panel's default-VM root. A reveal with no mounted Files artifact does nothing.

## Out of Scope

- Live synchronization of an already-mounted tree when another device writes; conflict dialogs, locks, per-field merges, CRDTs, or collaborative navigation.
- Treating persisted directory listings as authoritative filesystem state, filesystem watchers, or push invalidation; automatically re-listing every persisted branch on mount.
- Persisting transient dialogs, loading/error state, drag state, clipboard feedback, upload progress, or reveal commands.
- Unauthenticated tree persistence, sharing tree snapshots, public demo data, or exposing path state in trace/share payloads.
- Combining tree navigation with the host-owned open-file workspace document.
- Adding a File-owned persistence table, File-specific endpoint, module-host preference capability, or migration while the existing preference store satisfies the requirement.
- Hardening unrelated File operation contracts.
- When web data is automatically re-read, and the centre tab's refresh chrome: owned by [web-refresh-policy](web-refresh-policy.md); this PRD's Refresh is the tree's own re-list action.
