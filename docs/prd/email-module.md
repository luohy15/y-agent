---
title: Email Module
type: prd
project: y-agent
feature: email-module
status: active
---

# Email Module

## Motivation

Email was one of the last first-class domains hard-wired into the host application while other domains ship as versioned modules. Four costs followed: every reader change cost a full host deploy with no per-version rollback for the email surface; selecting a thread opened a reserved pseudo-file workspace tab unlike every migrated domain's panel + detail pair; the host owned the domain's thread selection state; and email's data could not simply follow Finance because the host tag projection treats `email` as a direct carrier and resolves titles in process, while modules may not be read by the host. A Finance-style table move would degrade tag drill-down to bare ids.

## Decisions

- An `email` module owns the domain's presentation and local-source CLI: the Email panel as its `panel` surface and the thread reader as its `detail` surface publish and roll back independently of the host. The CLI resolves lazily from the module and calls existing host routes.
- Email is a UI + CLI module over host-owned domain state, not a data move. The host keeps the email tables, HTTP surface, app-password custody, per-account sync, and the tag carrier and resolver. A module API half would only re-expose queries the host already serves owner-scoped, so none is added. Credential custody stays host-side: the browsing surface never reaches credentials and published artifacts never embed credentials; disabling or rolling back the UI leaves sync and CLI working.
- Explicit per-account sync stays host-owned and synchronous. Browser code never calls credential routes or speaks IMAP/SMTP. The route validates the caller's registered address, refuses when the VM is asleep (never starting the instance), runs the existing per-account Gmail sync under an owner-and-account exclusive lock (60s TTL backstop) with a command timeout of 26 seconds under CloudFront's 30s origin timeout, and returns a bounded status envelope without credentials, internal ids, or command logs. It is an explicit manual action, not scheduled or automatic. If a later measured run exceeds that budget, replace it with an asynchronous job rather than raising the timeout past CloudFront.
- The legacy surface retires in stages: host deploy A (contract additions, navigation adapter, seams) while the legacy surface works; publish the email module; parity check; host deploy B removes the legacy panel, reader, helpers, selection state, and reserved tab and adds the retired-tab and activity-key migrations. Legacy selection state is seeded once into module-owned persisted state so an in-flight selection survives cutover. Tag drill-down keeps its lookup and panel fallback retargeted at the module panel.
- HTML sanitization stays a host export (modules cannot import third-party npm packages; dependencies are host-owned) with its existing configuration; shadow-root, forced-light-background wrapping and style isolation stay in the module. The "me" recipient label derives the signed-in address from the existing token claim, replacing a host-only helper.
- Reading stays read-only: reply, overflow, and star affordances are decorative and add no mailbox mutation. Plain-text sending is module CLI only (no send UI, API route, or contract change): without a matching confirmation fingerprint (or with dry-run) it only previews; a send is attempted once and never retried; a per-machine ledger under the OS user's home (no bodies or passwords) refuses an identical resend unless allowed; a lock protects the duplicate check; passwords are never echoed.
- Email is personal correspondence: no public demo surface and no anonymous path.

## Out of Scope

- Moving the email tables to module ownership (blocked by the host tag resolver; requires a deliberate host capability design).
- A module API half or module-specific backend capabilities.
- Any mailbox mutation beyond plain sending: reply, forward, archive, star, label, mark read, delete, HTML/reply/scheduled send, web compose UI.
- Broadening Gmail ingestion: still IMAP with app passwords over starred threads; no Gmail API, OAuth mailbox scopes, or additional folders.
- Scheduled or automatic sync, background schedules, all-account UI sync, progress streaming, or cancellation.
- Real read/unread or starred state, notification surface, or public/anonymous access.
- Treating every registered account address as "me"; an email deep-link route; reading attachments, richer threading than Gmail's thread id, or search-ranking improvements.
- Module-system mechanics and browser runtime contract (owned by [module-system](module-system.md) and [ui-dynamic-artifacts](ui-dynamic-artifacts.md)); other reserved host tabs.
