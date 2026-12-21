"""Daily RSS digest: pure assembly helpers plus S3/queue glue.

Pure functions (window, old-item skip, dedupe, model output validation,
content truncation, deterministic markdown assembly, push text) stay free of
DB/S3/LLM so they can be exercised directly. S3 reads/writes reuse the link
content storage service; LLM orchestration lives in the worker step.
"""

import json
import os
import unicodedata
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from dateutil import tz as dateutil_tz

from storage.service import link as link_service
from storage.service import link_content as link_content_service


CATEGORIES = (
    "模型与产品",
    "Agent 与工程",
    "研究与推理",
    "投资与商业",
    "开发与创作",
    "视频与播客",
)
OTHER_CATEGORY = "其他"
ALL_CATEGORIES = CATEGORIES + (OTHER_CATEGORY,)
TAG_VOCAB = (
    "llm",
    "agent",
    "inference",
    "training",
    "open-source",
    "product",
    "research",
    "startup",
    "investing",
    "dev",
    "podcast",
    "video",
)

DEFAULT_TIMEZONE = "Asia/Shanghai"
WINDOW_END_HOUR = 8
CONTENT_MAX_CHARS = 7000
CONTENT_HEAD_CHARS = 6000
CONTENT_TAIL_CHARS = 1000
OMISSION_MARKER = "\n…\n"
FALLBACK_SUMMARY = "摘要暂缺"
ZH_TITLE_MAX_CHARS = 30
PUSH_MAX_CHARS = 200
DIGEST_DAILY_SUFFIX = "/_digest/daily/"

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def parse_report_date(report_date: str) -> date:
    """Parse a strict YYYY-MM-DD report date."""
    if not isinstance(report_date, str) or len(report_date) != 10:
        raise ValueError("date must be YYYY-MM-DD")
    parsed = date.fromisoformat(report_date)
    if parsed.isoformat() != report_date:
        raise ValueError("date must be YYYY-MM-DD")
    return parsed


def resolve_tz_name(tz_name: Optional[str] = None) -> str:
    return tz_name or os.environ.get("Y_AGENT_TIMEZONE") or DEFAULT_TIMEZONE


def _tzinfo(tz_name: Optional[str] = None):
    name = resolve_tz_name(tz_name)
    tz = dateutil_tz.gettz(name)
    if tz is None:
        name = DEFAULT_TIMEZONE
        tz = dateutil_tz.gettz(name)
    return name, tz


def today_report_date(tz_name: Optional[str] = None) -> str:
    _, tz = _tzinfo(tz_name)
    return datetime.now(tz).date().isoformat()


def window_bounds(report_date: str, tz_name: Optional[str] = None) -> Tuple[int, int]:
    """Half-open [D-1 08:00, D 08:00) window in the configured timezone, in ms."""
    day = parse_report_date(report_date)
    _, tz = _tzinfo(tz_name)
    end_dt = datetime(day.year, day.month, day.day, WINDOW_END_HOUR, tzinfo=tz)
    start_dt = end_dt - timedelta(days=1)
    return int(start_dt.timestamp() * 1000), int(end_dt.timestamp() * 1000)


def skip_old(item: dict, report_date: str, tz_name: Optional[str] = None) -> bool:
    """True when published_at is before D-1 00:00 in the configured timezone."""
    published_at = item.get("published_at")
    if published_at is None:
        return False
    day = parse_report_date(report_date)
    _, tz = _tzinfo(tz_name)
    cutoff_dt = datetime(day.year, day.month, day.day, tzinfo=tz) - timedelta(days=1)
    return int(published_at) < int(cutoff_dt.timestamp() * 1000)


def normalize_title(title: Optional[str]) -> str:
    text = unicodedata.normalize("NFKC", title or "")
    return " ".join(text.casefold().split())


def entry_sources(item: dict) -> List[str]:
    labels = item.get("sources")
    if labels:
        return [str(label) for label in labels if label]
    source = item.get("source") or item.get("source_feed_id")
    return [str(source)] if source else []


def dedupe_entries(entries: List[dict]) -> List[dict]:
    """Merge same-day entries whose normalized title matches, keeping sources."""
    merged: List[dict] = []
    by_key: Dict[str, dict] = {}
    for raw in entries:
        item = dict(raw)
        labels = entry_sources(item)
        key = normalize_title(item.get("title"))
        if not key:
            key = item.get("url") or item.get("activity_id") or ""
        if key and key in by_key:
            primary = by_key[key]
            existing = primary.setdefault("sources", entry_sources(primary))
            for label in labels:
                if label and label not in existing:
                    existing.append(label)
            primary["duplicate_count"] = int(primary.get("duplicate_count") or 1) + 1
            continue
        item["sources"] = labels
        if key:
            by_key[key] = item
        merged.append(item)
    return merged


def truncate_content(text: str) -> str:
    """Keep head 6000 + omission marker + tail 1000 when longer than 7000."""
    if len(text) <= CONTENT_MAX_CHARS:
        return text
    return text[:CONTENT_HEAD_CHARS] + OMISSION_MARKER + text[-CONTENT_TAIL_CHARS:]


def _load_json(raw: str):
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


def parse_model_output(raw: Optional[str]) -> Optional[dict]:
    """Validate one entry's strict JSON model output; None means fallback."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    data = _load_json(text)
    if data is None:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return None
        data = _load_json(text[start:end + 1])
    if not isinstance(data, dict):
        return None
    zh_title = data.get("zh_title")
    summary = data.get("summary")
    category = data.get("category")
    tags = data.get("tags")
    importance = data.get("importance")
    if not isinstance(zh_title, str) or not zh_title.strip():
        return None
    if not isinstance(summary, str) or not summary.strip():
        return None
    if not isinstance(category, str):
        return None
    category = category.strip()
    if category not in ALL_CATEGORIES:
        return None
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        return None
    if isinstance(importance, bool) or not isinstance(importance, int):
        return None
    if importance < 1 or importance > 5:
        return None
    clean_title = " ".join(zh_title.split())
    if len(clean_title) > ZH_TITLE_MAX_CHARS:
        clean_title = clean_title[:ZH_TITLE_MAX_CHARS]
    clean_tags: List[str] = []
    for tag in tags:
        normalized = tag.strip().lower()
        if normalized in TAG_VOCAB and normalized not in clean_tags:
            clean_tags.append(normalized)
    return {
        "zh_title": clean_title,
        "summary": " ".join(summary.split()),
        "category": category,
        "tags": clean_tags,
        "importance": importance,
    }


def fallback_entry(item: dict) -> dict:
    """Degraded entry: original title + missing-summary marker, other news."""
    title = (item.get("title") or "").strip() or item.get("url") or ""
    return {
        "activity_id": item.get("activity_id"),
        "url": item.get("url") or item.get("base_url") or "",
        "original_title": item.get("title") or "",
        "zh_title": title,
        "summary": FALLBACK_SUMMARY,
        "category": OTHER_CATEGORY,
        "tags": [],
        "importance": 1,
        "sources": entry_sources(item),
        "published_at": item.get("published_at"),
        "created_at_unix": int(item.get("created_at_unix") or 0),
        "degraded": True,
    }


def finalize_entry(item: dict, parsed: Optional[dict]) -> dict:
    """Combine a deduped input item with its validated model output."""
    entry = fallback_entry(item)
    if parsed is None:
        return entry
    entry.update({
        "zh_title": parsed["zh_title"],
        "summary": parsed["summary"],
        "category": parsed["category"],
        "tags": list(parsed.get("tags") or []),
        "importance": parsed["importance"],
        "degraded": False,
    })
    return entry


def _sort_key(entry: dict):
    return (
        -int(entry.get("importance") or 0),
        -int(entry.get("created_at_unix") or 0),
        str(entry.get("zh_title") or ""),
    )


def select_highlights(entries: List[dict]) -> List[dict]:
    candidates = [
        entry for entry in entries
        if not entry.get("degraded") and int(entry.get("importance") or 0) >= 4
    ]
    candidates.sort(key=_sort_key)
    return candidates[:3]


def _format_sources(entry: dict) -> str:
    labels = entry_sources(entry)
    return "、".join(labels)


def _format_original_date(entry: dict, tz_name: Optional[str] = None) -> str:
    published_at = entry.get("published_at")
    if published_at is None:
        return ""
    _, tz = _tzinfo(tz_name)
    published_dt = datetime.fromtimestamp(int(published_at) / 1000, tz=tz)
    return f"原文 {published_dt.strftime('%m-%d')}"


def _render_highlights(highlights: List[dict], tz_name: Optional[str] = None) -> List[str]:
    lines = ["## 今日看点"]
    for index, entry in enumerate(highlights, start=1):
        source = _format_sources(entry)
        original = _format_original_date(entry, tz_name)
        meta_parts = [part for part in (source, entry.get("category"), original) if part]
        meta = " · ".join(str(part) for part in meta_parts)
        lines.append(f"{index}. **{entry.get('zh_title')}**（{meta}）")
        lines.append(f"   {entry.get('summary')}")
        lines.append(f"   [原文]({entry.get('url')})")
    return lines


def _render_section(category: str, entries: List[dict], tz_name: Optional[str] = None) -> List[str]:
    lines = [f"## {category}"]
    for entry in entries:
        source = _format_sources(entry)
        original = _format_original_date(entry, tz_name)
        meta_parts = [part for part in (source, original) if part]
        prefix = f"- **{entry.get('zh_title')}**"
        if meta_parts:
            prefix += f"（{' · '.join(meta_parts)}）"
        line = f"{prefix} {entry.get('summary')} [原文]({entry.get('url')})"
        tags = entry.get("tags") or []
        if tags:
            line += " · " + " ".join(f"`{tag}`" for tag in tags)
        lines.append(line)
    return lines


def _render_other(entries: List[dict], tz_name: Optional[str] = None) -> List[str]:
    lines = ["## 其他快讯"]
    for entry in entries:
        source = _format_sources(entry)
        original = _format_original_date(entry, tz_name)
        meta_parts = [part for part in (source, original) if part]
        line = f"- {entry.get('zh_title')}"
        if meta_parts:
            line += f"（{' · '.join(meta_parts)}）"
        line += f"[原文]({entry.get('url')})"
        lines.append(line)
    return lines


def _digest_entry_count(digest: Dict[str, Any]) -> int:
    total = len(digest.get("highlights") or [])
    for section in digest.get("sections") or []:
        total += len(section.get("entries") or [])
    total += len(digest.get("other") or [])
    return total


def assemble_digest(
    entries: List[dict],
    *,
    report_date: str,
    raw_count: Optional[int] = None,
    skipped_old: int = 0,
    generated_at: Optional[str] = None,
    model_name: Optional[str] = None,
    tz_name: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Deterministically lay out final entries into markdown + JSON payload."""
    day = parse_report_date(report_date)
    tz_label, _tz = _tzinfo(tz_name)
    start_ms, end_ms = window_bounds(report_date, tz_name)
    generated = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    model_label = model_name or "-"
    total = len(entries)
    raw_total = total if raw_count is None else int(raw_count)

    highlights = select_highlights(entries)
    highlight_ids = {id(entry) for entry in highlights}
    sections_map: Dict[str, List[dict]] = {category: [] for category in CATEGORIES}
    other: List[dict] = []
    for entry in entries:
        if id(entry) in highlight_ids:
            continue
        importance = int(entry.get("importance") or 0)
        category = entry.get("category")
        if not entry.get("degraded") and importance >= 3 and category in CATEGORIES:
            sections_map[category].append(entry)
        else:
            other.append(entry)

    highlights.sort(key=_sort_key)
    for category in CATEGORIES:
        sections_map[category].sort(key=_sort_key)
    other.sort(key=_sort_key)

    sections = [
        {"category": category, "entries": sections_map[category]}
        for category in CATEGORIES
        if sections_map[category]
    ]
    rendered_entries = list(highlights)
    for section in sections:
        rendered_entries.extend(section["entries"])
    summary_chars = sum(len(str(entry.get("summary") or "")) for entry in rendered_entries)
    reading_minutes = max(1, (summary_chars + 299) // 300)
    failed = sum(1 for entry in entries if entry.get("degraded"))
    source_labels: List[str] = []
    for entry in entries:
        for label in entry_sources(entry):
            if label not in source_labels:
                source_labels.append(label)
    source_count = len(source_labels)

    prev_day = day - timedelta(days=1)
    weekday = _WEEKDAYS[day.weekday()]
    lines = [
        f"# RSS 日报 · {report_date} {weekday}",
        (
            f"覆盖 {prev_day.strftime('%m-%d')} 08:00 至 {day.strftime('%m-%d')} 08:00"
            f"（{tz_label}） · {total} 条 · {source_count} 个来源 · 约 {reading_minutes} 分钟"
        ),
        f"原始 {raw_total} 条 · 去重后 {total} 条 · 跳过旧文 {int(skipped_old)} 条",
    ]
    if total == 0:
        lines.extend(["", "今日没有新的 RSS 条目。"])
    if highlights:
        lines.extend([""] + _render_highlights(highlights, tz_name))
    for section in sections:
        lines.extend([""] + _render_section(section["category"], section["entries"], tz_name))
    if other:
        lines.extend([""] + _render_other(other, tz_name))
    lines.extend([
        "",
        "---",
        (
            f"生成时间：{generated} · 模型：{model_label} · 失败 {failed} 条"
            f" · 原始 {raw_total} 条 / 去重后 {total} 条"
        ),
    ])
    markdown = "\n".join(lines) + "\n"

    payload: Dict[str, Any] = {
        "date": report_date,
        "window": {"start_ms": start_ms, "end_ms": end_ms, "tz": tz_label},
        "generated_at": generated,
        "model": model_name or "",
        "stats": {
            "raw": raw_total,
            "deduped": total,
            "skipped_old": int(skipped_old),
            "failed": failed,
            "sources": source_count,
            "reading_minutes": reading_minutes,
        },
        "highlights": highlights,
        "sections": sections,
        "other": other,
    }
    return markdown, payload


def build_push_text(digest: Dict[str, Any]) -> str:
    """Short Chinese gateway notice (<=200 chars): date, window, count, top highlights."""
    report_date = str(digest.get("date") or "")
    total = _digest_entry_count(digest)
    failed = int((digest.get("stats") or {}).get("failed") or 0)
    window_label = ""
    try:
        day = parse_report_date(report_date)
    except ValueError:
        day = None
    if day is not None:
        prev_day = day - timedelta(days=1)
        window_label = (
            f"（{prev_day.strftime('%m-%d')} 08:00"
            f"–{day.strftime('%m-%d')} 08:00）"
        )
    prefix = f"RSS 日报 {report_date}{window_label}：共 {total} 条"
    if failed:
        prefix += f"（{failed} 条摘要暂缺）"
    suffix = "。到 Links → 日报查看。"
    marker = "，看点："
    titles = [
        str(entry.get("zh_title") or "").strip()
        for entry in (digest.get("highlights") or [])[:3]
    ]
    titles = [title for title in titles if title]
    while titles:
        separator = "；"
        room = (
            PUSH_MAX_CHARS - len(prefix) - len(marker) - len(suffix)
            - len(separator) * (len(titles) - 1)
        )
        per_title = room // len(titles)
        if per_title < 4:
            titles.pop()
            continue
        parts = [title[:per_title] for title in titles]
        text = prefix + marker + separator.join(parts) + suffix
        if len(text) <= PUSH_MAX_CHARS:
            return text
        titles.pop()
    text = prefix + suffix
    return text[:PUSH_MAX_CHARS]


def _digest_prefix(user_id: int) -> str:
    return f"{link_service.link_prefix(user_id)}{DIGEST_DAILY_SUFFIX}{int(user_id)}/"


def digest_markdown_key(user_id: int, report_date: str) -> str:
    parse_report_date(report_date)
    return f"{_digest_prefix(user_id)}{report_date}.md"


def digest_json_key(user_id: int, report_date: str) -> str:
    parse_report_date(report_date)
    return f"{_digest_prefix(user_id)}{report_date}.json"


def list_digest_days(user_id: int) -> List[str]:
    prefix = _digest_prefix(user_id)
    keys = link_content_service.list_s3_keys(prefix)
    days: List[str] = []
    for key in keys:
        name = key[len(prefix):]
        if not name.endswith(".md") or "/" in name:
            continue
        candidate = name[:-3]
        try:
            parse_report_date(candidate)
        except ValueError:
            continue
        if candidate not in days:
            days.append(candidate)
    return sorted(days, reverse=True)


def get_digest_markdown(user_id: int, report_date: str) -> Optional[str]:
    key = digest_markdown_key(user_id, report_date)
    try:
        return link_content_service.read_s3_text(key)
    except link_content_service.LinkObjectMissing:
        return None


def write_digest(user_id: int, report_date: str, markdown: str, payload: Dict[str, Any]) -> None:
    markdown_key = digest_markdown_key(user_id, report_date)
    json_key = digest_json_key(user_id, report_date)
    link_content_service.put_link_object(markdown_key, markdown)
    link_content_service.put_link_object(
        json_key,
        json.dumps(payload, ensure_ascii=False, indent=2),
        content_type="application/json; charset=utf-8",
    )


def trigger_generate_link_digest(
    user_id: int, date_str: Optional[str] = None, notify: bool = False,
) -> None:
    """Queue one digest generation (SQS in Lambda, Celery locally)."""
    payload: Dict[str, Any] = {
        "task_type": "generate_link_digest",
        "user_id": int(user_id),
        "notify": bool(notify),
    }
    if date_str:
        parse_report_date(date_str)
        payload["date"] = date_str
    queue_url = os.environ.get("SQS_QUEUE_URL")
    if queue_url:
        from storage.service.chat import _get_sqs_client
        _get_sqs_client().send_message(
            QueueUrl=queue_url,
            MessageBody=json.dumps(payload),
        )
        return
    from storage.service.chat import _get_celery_app
    _get_celery_app().send_task(
        "worker.tasks.generate_link_digest",
        kwargs={
            "user_id": int(user_id),
            "date": date_str,
            "notify": bool(notify),
        },
    )
