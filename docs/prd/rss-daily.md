---
title: RSS Daily Digest
type: prd
project: y-agent
feature: rss-daily
status: active
---

# RSS Daily Digest

## Motivation

Daily RSS links are hard to triage from titles alone; English titles in particular get few opens. The user asked to spend some tokens turning each day's RSS links into a more readable single-page Chinese digest. Todo 4927; design and plan artifacts live in `assets/4927-rss-daily/`. Implementation detail lives in the link digest storage service, worker step, link API routes, CLI `link digest` commands and the y-module `link` Daily tab.

## Decisions

- Ownership: link-domain data, API and scheduled generation stay in the y-agent host; the y-module `link` surface only adds the Daily tab. Digests live in the tenant-wrapped link S3 prefix under `_digest/daily/<user_id>/` as a Markdown page plus per-entry JSON, with no new table, no migration, and no dependency on or wake-up of the EC2 node. The user id segment stays in the key even when tenant encryption is off, so users sharing the plaintext `lifelog/link` prefix cannot read or overwrite each other's digest; objects written under the old shared path are not migrated.
- Report date D uses `Y_AGENT_TIMEZONE` (default Asia/Shanghai). The window is [D-1 08:00, D 08:00) by RSS ingest time, not article publish time. Items whose original publish date in local time is earlier than D-1 (i.e. `published_at < (D-1) 00:00` local) are treated as new-subscription backfill and skipped (counted in the page header); missing `published_at` is kept.
- Same-day entries whose NFKC + casefold + whitespace-collapsed titles match merge into one primary item while keeping every source label. Bodies are read from S3 only; non-S3, missing or failed reads degrade to title-only and mark content incomplete in the prompt without touching the VM. Bodies over 7000 characters keep the first 6000 and last 1000 with an omission marker.
- Per-entry model calls reuse the user's `inline` bot, concurrency 5, 60s timeout. Output fields: Chinese title <=30 chars, 60-120 char conclusion-first summary, fixed category and controlled tags, importance 1-5. The prompt carries only that article's public title/source/URL/body excerpt and treats the article as untrusted data; it never includes browser history, todos or subscription lists. Invalid output or request failure degrades the entry to the original title plus a missing-summary marker in other news, never dropping it. A missing inline bot degrades the whole page.
- Fixed sections in order: 模型与产品, Agent 与工程, 研究与推理, 投资与商业, 开发与创作, 视频与播客, plus 其他快讯. Controlled tags: `llm`, `agent`, `inference`, `training`, `open-source`, `product`, `research`, `startup`, `investing`, `dev`, `podcast`, `video`.
- Deterministic assembly: 今日看点 is the top 3 entries with importance >=4 (importance descending, created_at descending) and never repeats in sections. Remaining entries with importance >=3 and a category other than 其他 go to their category section; importance <=2, category 其他 and degraded entries go to 其他快讯. Reading time is total rendered summary characters / 300 rounded up, minimum 1 minute. Every deduped entry appears exactly once and its local original publish date shows as `原文 MM-DD` in the entry metadata of highlights, category sections and other news (omitted when `published_at` is missing).
- Scheduled generation runs daily at 08:30 Asia/Shanghai for every user with an active RSS feed; manual generation is queued asynchronously and defaults to no push. Only scheduled generation with at least one deduped entry pushes one gateway notice (message type `link_digest`, <=200 chars: date and coverage window `MM-DD 08:00–MM-DD 08:00`, count, up to 3 highlight titles, pointer to Links -> Daily, failed-count note). Zero entries still writes an empty page and does not push.
- The Daily tab reads through the host API only (S3, no VM), supports date selection, and host i18n owns the tab and digest empty/loading/error/date/refresh labels; the date label states the 08:00 window end (`日期（截至当日 08:00）` / `Date (window ends 08:00)`). The host deploys before the link module publishes.
- All active subscriptions feed the digest. Open-rate downranking and subscription deletion are not automatic.

## Out of Scope

- Weekly/monthly digests, topic pages, event clustering, multi-source heat or double scoring, automatic subscription downranking or deletion, public RSS or a standalone site.
- New database tables or migrations, and backfilling digests for historical RSS entries.
