---
title: English Vocabulary (v2 unknown review)
type: prd
project: y-agent
feature: english-vocabulary
status: active
---

# English Vocabulary (v2 unknown review)

## Motivation

The user is growing his English vocabulary toward understanding colleagues by ear in meetings and expressing himself without vocabulary limits. The v1 top-10k baseline scan proved low-yield (566 of 10014 rows scanned, 25 Unknown almost all from real capture), so the product now reviews the words that actually blocked him: the Unknown queue captured by Translate and lookup. Later study work still needs a durable queue with spaced repetition rather than an ad-hoc markdown list.

## Decisions

- v2 (todo 5036) makes the captured Unknown queue a module-internal Anki-style spaced review. Review object is `unknown` words that are not ignored; `known` and `unseen` rows never enter the review queue. Review lives inside the existing English product and CLI namespace, not a second silo or external app.
- Schedule (todo 5036): a seven-step ladder `[10m, 1d, 3d, 7d, 14d, 30d, 60d]` (steps 0..6). A new or never-scheduled card is due immediately at step 0. `again` restarts at step 0 and schedules +10m; `good` advances one step; `easy` advances two steps, capped at the last step; each advance schedules by the new step's offset. `known` leaves the queue through the existing Mark known transition. Re-entering the queue (a new capture or marking `unknown`) resets the schedule to step 0 due immediately; marking `known` or ignoring keeps stored schedule values but takes the word out of the queue.
- Queue order and summary: due cards are returned oldest-due first with never-scheduled cards first, then frequency rank, then insertion order. The Unknown view keeps Mark known and Remove (soft ignore), and shows due or next-due times; the review summary reports unknown count, due count and next due time.
- The review UI (y-module) has a default Review view and an Unknown view: a card shows the word, flips on click or Enter to the latest capture's source text and result text with source and time, and offers Again / Good / Easy / Known; the footer shows due count and next due, and an empty queue reads "all caught up". CLI parity covers due listing and grading.
- Scan (v1, superseded by v2): the top-10k seed-and-scan flow, its 3k/5k/10k tiers, scan view, seed command and scan routes are retired from UI, CLI and API. Historical `unseen`/`known` rows, the status enum and historical captures stay in the database unchanged, and the packaged frequency data remains.
- Definitions (todo 5036, follow-up): each word caches a bilingual definition (`en` in English, `zh` in Simplified Chinese) on its word row. The host generates it lazily on first review flip or explicit request through the owner's `inline` bot, using the word and its latest capture context as input; capture never calls the model. Both languages are produced together and stored only when both are non-empty after trimming, each at most 500 characters; a missing bot, model failure or malformed reply writes nothing and returns an error that can be retried. Cached definitions never expire, are not regenerated for later context, and the generated-at timestamp follows the host-wide 13-digit unix millisecond convention.
- Review definitions (todo 5036): flipping a review card defaults to the English definition only, with a separate Show Chinese / Hide Chinese control toggling the Chinese definition (hidden by default, reset when the card changes, is graded or flips again). The Unknown list does not show definitions.
- y-desktop parity (todo 5036): the Mac desktop client reuses the same host review, stats and definition routes, adds a "Review Vocabulary…" menu entry, and mirrors the web review flow: default English definition, separate Show Chinese control, Again / Good / Easy / Known grading, an empty-queue state, and theme following the existing ThemeManager.
- Ingest (todo 4833, still active): Translate and lookup words flow into the same Unknown queue. A normalized key (NFKC, trimmed/collapsed whitespace, straight quotes, outer punctuation stripped, casefolded) is the dedup key while original casing is displayed; no lemma merging; rank is nullable for entries outside the top-10k. Candidate filter accepts English words or short phrases of 1-4 ASCII-letter tokens (letters, apostrophes, hyphens), total length <= 64, no CJK or sentence punctuation; sentences and Chinese selections are rejected.
- Capture semantics: new words insert as unknown; an existing word (including an unseen top-10k row) is re-queued as unknown and gains context. A capture record stores source (translate/lookup), a source ref, source/result text, and source creation time, unique per owner/source/ref for idempotent replay. Manual removal is a soft ignore that hides the row from list and stats and blocks recapture.
- Sources resolve from the stored inline action first; only an old client with no action falls back to exact preset instruction text, so custom or other actions are never captured by instruction matching. Capture is best-effort and never blocks the reply. History backfill is preview-first and apply only after user confirmation, repeatable with the same idempotency key.
- Word state is `unseen` by default; marking sets `unknown` or `known`, both reversible. Rows are per-user. Data lives inside the existing English product (settled 2026-08-30), not a new module or pages tracker.

## Out of Scope

- Know-vs-use proficiency (binary known/unknown only), spare-time exercise items, example sentences, phonetics or pronunciation audio on captured words, listening/speaking drills.
- External Anki clients or AnkiConnect, export/import, SM-2 ease factors, decks and tags.
- Deleting or migrating historical `unseen`/`known` rows, changing historical captures, or reactivating the retired scan/tier flow.
- Grammar-correction history: the feature was retired by todo 4839 and merged into the English module's polish history; this feature owns word-level state only.
- The retired correction history and the study plan as capture sources; no manual single-word add.
- The obsolete full-system interview from 2026-08-30 as a requirements source.
