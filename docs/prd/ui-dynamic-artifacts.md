---
title: Dynamic UI Artifacts
type: prd
project: y-agent
feature: ui-dynamic-artifacts
status: superseded-in-part
---

# Dynamic UI Artifacts

## Motivation

Every screen in y-agent used to be compiled into the web bundle: panels were a hardcoded list, identifiers a hardcoded union, components build-time imports. Changing any of it, even a personal panel only one person opens, meant editing the repo and running a full web deploy. Iteration stayed slow so small personal tools did not get built, and the shipped bundle accumulated opinionated personal screens (Finance being the clearest case) with no way to say "this screen belongs to this user". The user wanted a UI surface authored, published, switched, and rolled back as data in seconds without deploying the application, while keeping a trustworthy story for what code may run.

## Decisions

- Todo 3020 supersedes this PRD's identity, source-layout, storage, lifecycle, and command-surface requirements: the current unit is a module authored under the standalone module repo and managed through the module CLI, whose version may include API and UI halves. [module-system](module-system.md) owns module data, hand-applied migrations and publish preflight, trusted-maintainer backend execution, lazy CLI registration, `common` vendoring, routine VM commands, and rollback/deletion semantics.
- This PRD remains authoritative for the **browser runtime contract**: `@y/host`, integrity-checked bundle loading, artifact error boundaries, and the UI surfaces (required `panel`, optional `detail`, optional one-claimant `shell`). `@y/host` is versioned with a stability obligation; version details live in the module-system ledger and code.
- Artifacts are real code imported directly as React components sharing the host's React instance, SWR cache, authenticated fetch, and theme. A declarative JSON schema and an origin-null iframe sandbox were both rejected: declarative caps expressiveness; iframe defeats native integration and forces data through a bridge. The security boundary is authorship and integrity, not runtime containment: the publisher is the owner and their own agents, already able to ship code through deploy. Residual risk is mitigated by ownership scoping, hash verification, and an immutable version audit trail.
- Source lives on the user's VM, not in the repo and not in a DB column, so it stays editable by file tools and agents. The trusted build step compiles with esbuild: React, SWR, the charting library, and `@y/host` are shared externals so hooks work, caches dedupe, and large libraries are not re-shipped per publish; the artifact build runs Tailwind with preflight disabled, with the injectable scoped stylesheet removed on unmount so artifact styles cannot restyle host chrome. No source crosses the wire and nothing compiles in the browser.
- Transport fetches the built bundle with authenticated fetch, verifies its content hash before import (tampered or corrupted bytes never run), then imports the blob. Hash mismatch, fetch failure, and host-version incompatibility produce distinct messages. Bundles are cached by content hash for the session (versions are immutable, so cached bytes never revalidate).
- Host-to-artifact navigation uses a retained (latched) intent per slug rather than a fire-and-forget event, because artifact mounts are asynchronous and a first focus would be lost; the artifact can request opening its own detail tab, but host setters/openers are not exported on `@y/host` so one artifact cannot hijack another. Intent payloads are artifact-defined and generic on the host side.
- Versions are immutable; the active version is a single pointer and rollback/activate are pointer moves that cannot fail and need no rebuild. Selection is ownership in v1 (no sharing, no separate selection table). Each artifact mounts inside a per-panel error boundary that names the artifact and failed version and offers one-click rollback; a bad artifact never white-screens the host. There is no automatic rollback on error.
- A publish takes an optional single free-form description (write-once, no post-publish edit), composed with the trace env to auto-tag a version with its originating todo; the server rejects overlong descriptions and passes them through.
- Delete is a hard delete: version rows first, then the artifact, then best-effort bundle-object cleanup; orphaned bytes are acceptable but a surviving row pointing at deleted bytes is not. Deleting never touches the VM authoring source, and the CLI prints remaining local paths as a hint.
- No dedicated artifact URL: a detail surface becomes an ordinary persisted workspace tab; `/ui/<slug>` bookmarks redirect to root (retired story 15 because the URL must stay at the site root). Contract bumps must merge and deploy the host web bundle together, because publish stamps the local contract floor and a publish in the gap strands artifacts on an older host.
- Mobile content drawers: below 768px content sidebars fill the available width and dynamic viewport height with box-border safe-area padding (saved desktop widths/caps do not apply); drawers have no outside backdrop, left always shows Close, right keeps header Close, opening one closes the other and the launcher. While open, background is scroll- and interaction-locked and focus moves to Close; Escape dismisses and returns focus; lockdown clears on close/unmount/crossing 768px. Opening/closing never resets query/sort/scroll or saved preferences; the 640-767px desktop right pane stays in layout but inert.

## Out of Scope

- Dynamically loaded CLI commands and backend code (superseded by [module-system](module-system.md), which folds the UI command into the module command; this PRD keeps the browser runtime contract).
- Adding new shared modules without a deploy; extending `@y/host` or adding a shared library is a normal application release.
- Sharing artifacts between users, a marketplace, or a selection mapping distinct from ownership.
- Sandboxed execution for untrusted third-party artifacts; v1 assumes owner-authored code.
- Chat-inline dynamic widgets: the artifact fence renderer was removed (todo 4772); mermaid, vega-lite, and artifact-svg fences are ordinary code blocks in chat and chat visualizations use HTML. That removal is chat-inline only: Markdown fileviewer surfaces render `mermaid` `flowchart`/`graph` fences through the host `MarkdownMermaidBlock` leaf (todo 5070), while other mermaid diagram types, parse failures and HTML/PDF exports keep the code block.
- Replacing built-in panels wholesale; server-side or headless rendering; a visual/no-code builder; automatic rollback on error.
