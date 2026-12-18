---
title: Public Homepage Admission
type: prd
project: y-agent
feature: public-homepage-admission
status: active
---

# Public Homepage Admission

## Motivation

The y-agent homepage is publicly reachable but presented no sign-in and decided access in two weak ways: a new email was checked against an environment allowlist, while any email that already had a user row was admitted automatically. The environment value was not queryable, auditable, or durable; the user-row rule confused "seen before" with "approved". The operator could not open the homepage to a controlled group without admitting every historical account, a token issued before enforcement remained usable against the API, and an unapproved account could still reach the agent through Telegram. There was also no way to request access or a reliable operator signal on first application.

## Decisions

- Admission is a durable per-verified-email record and the single authority for access. Google identity remains the only sign-in mechanism; the verified email from the ID token is the identity key, trimmed and lowercased. The token must carry verified email or the request is unauthenticated. Approval binds the verified email, not a Google subject, so a changed email is a new identity.
- There is no denied status and no deletion in v1: a pending row is the waitlist, an approved row is a durable grant, and rows are never removed by the application so the record stays auditable. Admission precedence: the configured maintainer is always admitted (break-glass; if unset or unresolvable, maintainer-only actions are refused for everyone); an approved row admits; everything else is refused (pending produces the pending state, absent produces request-access). Approval is idempotent and recorded with deciding identity and time. Historical user rows are never admission records; no migration, login, or job infers approval from row existence.
- The configured maintainer and the explicitly named account internal user 59 (`roy.luo@alphavantage.co`) are the only pre-admitted identities, seeded explicitly with rollout source and decision time. `SIGNUP_ALLOWLIST` is retired as an authority.
- Enforcement is server-side at both boundaries: login issues no token unless admission passes, and every protected API request re-checks admission in authentication middleware using the token's verified email claim (falling back to the user row email for legacy tokens); missing/unresolvable identity is refused and lookup errors fail closed. Refusal is 403 (401 stays reserved for invalid tokens). The login endpoint creates no user row for a refused identity. Public routes keep their status: auth endpoints, Telegram webhook transport, health, docs, public share GET routes, and the launch-scoped MCP runtime grant route; module routes are covered by the same middleware. The web client treats admission refusal on any protected request as terminal: clears stored token/email, drops the authenticated shell, and renders the access screen with pending or request-access state, never retrying in a loop.
- The Telegram surface is not a side door: `/bind` accepts only admitted identities, dispatch for a bound account re-checks admission, and an unapproved bound account gets a short refusal with no agent run. Public share reads stay anonymous.
- Waitlist application accepts only a Google ID token (same verification as login), never a client-supplied email. A first request creates a pending row and attempts one private gateway notice to the maintainer containing the applicant email, request time, and approval command, with no secret. A repeat request returns the existing status, updates last-requested time/count, and creates neither a second row nor a second notice; an already-approved identity returns approved; the endpoint never creates a user row and reveals nothing about other emails.
- Notice delivery is attempt-once-then-outbox: the application commits first, a single atomically claimed sender handles delivery, failures return to pending with sanitized error and attempt count, and retries run at a bounded cadence (every five minutes, ten attempts max, stale claims reclaimable, visible as failed in the list). Approving a row whose notice is still pending marks it skipped; an in-flight send may still arrive once. The response never fails because notification failed.
- Maintainer approval is CLI/API only (no web approval panel); non-maintainers, including approved users, are refused. Approval requires an existing application row. The CLI group lists applications, approves by email, and returns a read-only inventory joined to admission state for rollout audit.
- Public homepage keeps its existing content and gains visible Sign in and Request access actions using the existing Google flow; copy reflects approval-based access. States cover approved, pending, no-application, and failed verification; no token is stored on failure. Request-access keeps the credential only in component memory for follow-up and never persists it. The UI works in both themes and existing breakpoints.
- Rollout is inventory-first: read-only inventory of every non-deleted user row with admission status archived as audit baseline; review against the intended list (only maintainer and user 59 pre-approved); apply additive schema and explicit seed (never derived from a user SELECT); deploy web then API with enforcement; verify the acceptance scenarios; rollback is redeploying previous builds (additive data ignored, nothing deleted, pending notices stop retrying). Server logs record denied logins/refusals and approval changes with reason/decider, never Google tokens, JWTs, or Telegram credentials.

## Out of Scope

- Self-serve sign-up, invite codes/links, email/password login, or any identity provider other than the existing Google flow.
- Applicant-facing email or Telegram notifications; waitlist ordering, capacity, positions, or automatic promotion.
- A denial status, revocation workflow, approval reason field, or web approval panel; token expiry or session revocation beyond the per-request admission check.
- Anti-abuse beyond verified-email deduplication (IP rate limits, captchas, automated review).
- Changing tenant isolation, encryption eligibility, classification, or activation (owned by [hosted-tenant-confidentiality](hosted-tenant-confidentiality.md)); both preserve the same named accounts through explicit inventory discipline.
- Backfilling, modifying, or deleting existing user rows, chats, or data; the migration is additive and the inventory read-only.
- Unrelated bot routing, todo, chat, or module behavior.
