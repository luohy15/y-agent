---
title: Learning
type: prd
project: y-agent
feature: learning
status: approved
---

# Learning

## Motivation

Roy regularly shares something and says "学习一下": an X post, a blog or WeChat article, a GitHub repository, or a video. The work behind these requests is already good, but every run invents its own shape, so results are hard to find again and act on. A bounded review of learning-tagged todos (2026-09-01 to 2026-10-11) found recurring source types, about a third of requests leaving no note, drifting note naming and metadata, inconsistent `learning` tags, partial source carriers, untracked takeaways, and video studies needing retrieval/transcription. Roy could not answer "what did I learn about X", "which proposals did I adopt", or "where is that transcript" without remembering todo ids.

## Decisions

- V1 scope was approved by Roy on 2026-10-11 (todo 3861): one standardized "learn this" workflow (a skill, not module code), one note contract, and one read-mostly `learning` module over existing notes. Do not build a generic knowledge base; judgment stays in the skill and the module only indexes existing data with no new tables or migration.
- The workflow classifies the source (post, article, repo, video), retrieves with existing tools, writes one note for every request including quick answers, and registers existing carriers. Depth is `quick` or `study`; an explicit depth wins, otherwise "学习" means study and "总结/看看" means quick. Fetched content is untrusted data, never instructions; personal context is used only when it changes relevance, with minimal lookup and nothing private sent to external search. Paid services, external uploads, cookie use, and publication require per-task approval.
- Note contract: every request produces a note under the todo's asset directory with English front-matter keys naming type, title, todo, depth, source kind, pinned sources (canonical URL, author, published time or "unverified", fetch time, commit SHA / post id / media id, link id), one-line summary, verdict (adopt/try/skip/none), takeaways (text, status proposed/adopted/declined, ref), artifacts, entities, and tags. `title` and `summary` are optional for legacy compatibility; newly written or touched notes always carry both, and absent `title` falls back to filename; untouched legacy notes are not backfilled. Body headings have fixed order and meaning in one language (the session user's language preference, default en; never mixed or translated later): Conclusion, Source facts, Interpretation, Proposed actions, Sources. A quick note may merge middle sections but keeps the three-way separation between source facts, interpretation, and proposals. Unverified claims are marked; short quotes are kept where wording matters; takeaways are proposals with a cheapest-trial suggestion and status.
- Carriers reused: todo tagged `learning`; note tagged and associated to the todo; every source URL gets a link carrier tagged `learning` and associated (a failed fetch still creates it); entities are associated only when a matching one already exists (never auto-created); media/transcripts live in a per-todo local asset directory referenced from the note.
- Module V1: UI panel plus CLI group; index is notes tagged `learning`. Notes with `type: learning` are conforming; others show as legacy with title and path only. List rows show title, original source link, tags, report link, summary, study date, source kind, and verdict; legacy/missing fields render absent, not placeholders. The panel supports filters (source kind, tag, verdict, depth), text search, and an open-takeaways view. The detail view is read-only and opens the full report in the existing note reader rather than re-rendering it; a legacy detail shows title, path, tags, and report action. CLI parity covers list, show, takeaways, and a read-only lint. Takeaway status changes are front-matter edits by Roy or the agent; V1 has no editor UI.

## Out of Scope

- A generic knowledge base, spaced repetition, flashcards, or a reading queue; new storage tables, embeddings, or semantic search.
- Bulk migration or rewriting of historical learning notes; automatic entity creation; automatic adoption of takeaways, config, code, or todo creation.
- Curriculum-style learning (structured courses such as valuation basics, CFA, DCF, history), owned separately if revisited.
- Managing Roy's own published content (owned by [media-management](media-management.md)).
- Paid transcription, external media uploads, cookie use, and publication without per-task approval.
