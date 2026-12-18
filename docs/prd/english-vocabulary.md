---
title: English Vocabulary (v1 scan-and-mark)
type: prd
project: y-agent
feature: english-vocabulary
status: active
---

# English Vocabulary (v1 scan-and-mark)

## Motivation

The user is growing his English vocabulary toward understanding colleagues by ear in meetings and expressing himself without vocabulary limits. He does not know where his gaps are within the core English vocabulary, which of the most common few thousand words he actually doesn't know. Without that baseline inventory, later study work (drills, spaced repetition, proficiency tracking) has nothing to aim at, and an ad-hoc markdown word list would die from hand-editing friction.

## Decisions

- v1 is a baseline inventory over the top-3k / top-5k / top-10k English frequencies: seed a ranked list, read through words in frequency order in short sittings, mark unknown words, and record everything scanned past as known. Output is a durable per-word known/unknown map, per-tier progress, and an unknown-words study queue. It lives inside the existing English product and CLI namespace, not a second silo or markdown tracker.
- Data-backed inside the existing English product (settled 2026-08-30): the per-word state across 10k rows wants a real store, not a new module or pages tracker.
- One ranked source, tiers derived: seed from a single open-licensed, reproducible, redistributable frequency-ranked list of 10k lowercase alphabetic lemmas. Each word stores its frequency rank; tier membership (3k/5k/10k) is computed cumulative from rank, not stored.
- Word state is `unseen` by default; marking sets `unknown` (explicit tap) or `known` (batch confirm of the reviewed batch's unmarked words). Both marks are reversible; unknown to known is the expected long-term transition. The resume point is derived as the first unseen word in rank order, not stored, so resume works across devices.
- Seeding is an idempotent CLI action, not a migration: re-running adds only missing words and preserves marks. Rows are per-user under repo-wide ownership conventions. The vocabulary surface joins the existing English detail as a first-level Vocabulary tab beside Translate and Polish, with a scan view (batch in rank order, tap-to-toggle unknown, one confirm that marks the rest known and advances), tier progress, and an unknown-words list with flip-to-known; CLI parity covers seed, list, mark, stats.
- Ingest addition (todo 4833): Translate and lookup words flow into the same Unknown queue. A normalized key (NFKC, trimmed/collapsed whitespace, straight quotes, outer punctuation stripped, casefolded) is the dedup key while original casing is displayed; no lemma merging; rank is nullable for entries outside the top-10k. Candidate filter accepts English words or short phrases of 1-4 ASCII-letter tokens (letters, apostrophes, hyphens), total length <= 64, no CJK or sentence punctuation; sentences and Chinese selections are rejected.
- Capture semantics: new words insert as unknown; an existing word (including unseen top-10k) is re-queued as unknown and gains context. A capture record stores source (translate/lookup), a source ref, source/result text, and source creation time, unique per owner/source/ref for idempotent replay. Manual removal is a soft ignore that hides the row from list and stats and blocks recapture.
- Sources resolve from the stored inline action first; only an old client with no action falls back to exact preset instruction text, so custom or other actions are never captured by instruction matching. Capture is best-effort and never blocks the reply. History backfill is preview-first and apply only after user confirmation, repeatable with the same idempotency key. The Unknown list with Mark known is the review queue; captured rows show source, selection/result context, and timestamp. No SRS or due schedule is added; definitions and examples remain out of v1.

## Out of Scope

- Know-vs-use proficiency (v1 tracks binary known/unknown only), spare-time exercise items, spaced repetition, due dates, definitions/translations/example sentences on seeded words.
- Grammar-correction history: the feature was retired by todo 4839 and merged into the English module's polish history; this feature owns word-level state only.
- The retired correction history and the study plan as capture sources; no manual single-word add.
- The obsolete full-system interview from 2026-08-30 as a requirements source.
