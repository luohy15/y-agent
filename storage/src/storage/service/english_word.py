"""English vocabulary service: capture, spaced review, stats.

Todo 4833 adds vocabulary capture from translate / yovy lookup: normalization,
candidate filtering, soft ignore, per-source context, and the inline history
preview/apply over host `chat` rows with `skill="inline"`.
Todo 5036 replaces the scan flow with spaced review over the Unknown queue.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Dict, List, Optional, Sequence, Tuple

from storage.dto.english_word import EnglishWord
from storage.repository import english_word as word_repo
from storage.repository.english_word import VALID_CAPTURE_SOURCES, VALID_STATUSES
from storage.util import get_unix_timestamp

DEFAULT_LIMIT = 50
MAX_LIMIT = 500
# Millisecond offsets matching the host-wide `*_unix` convention.
REVIEW_OFFSETS = (
    600_000, 86_400_000, 259_200_000, 604_800_000, 1_209_600_000, 2_592_000_000, 5_184_000_000,
)
REVIEW_GRADES = ("again", "good", "easy", "known")
DEFINITION_MAX_LENGTH = 500
DEFINITION_SYSTEM_PROMPT = (
    "You are an English vocabulary tutor. Given an English word or short phrase and "
    "the context where it was captured, write a concise English definition and its "
    "Simplified Chinese explanation. Return ONLY a JSON object with exactly two "
    'non-empty string fields: {"en": "...", "zh": "..."}. The "en" value must be '
    'written in English; the "zh" value must be written in Simplified Chinese. '
    "No markdown fences, no extra text."
)
_MARKDOWN_FENCE_RE = re.compile(r"^```[^\n]*\n?(.*?)\n?```$", re.DOTALL)

# yovy/dictate action presets (Sources/DictateCore/ActionManifest.swift). The
# translate preset expands {{target}} before posting to /api/inline, so both
# English and Chinese targets are matched; there is no stored action id.
TRANSLATE_INSTRUCTIONS = frozenset({
    "Translate into Chinese. Keep the meaning and tone. Return only the text.",
    "Translate into English. Keep the meaning and tone. Return only the text.",
})
LOOKUP_INSTRUCTION = "Give the part of speech and a one-line gloss, plus one example sentence."

_SELECTION_RE = re.compile(r"<selection>\n?(.*?)\n?</selection>", re.DOTALL)
_INSTRUCTION_RE = re.compile(r"<instruction>\n?(.*?)\n?</instruction>", re.DOTALL)

_QUOTE_TRANSLATION = str.maketrans({
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
})
_OUTER_PUNCT = "\"'()[]{}<>.,;:!?…，。！？；：、（）【】《》“”‘’"
_SENTENCE_PUNCT_RE = re.compile(r"[.,;:!?。，；：！？…]")
_CANDIDATE_RE = re.compile(r"^[a-z]+(?:['-][a-z]+)*(?:\s+[a-z]+(?:['-][a-z]+)*){0,3}$")
MAX_CANDIDATE_LENGTH = 64


def next_review_state(step: int, grade: str, now_unix: int) -> Dict:
    """Return the schedule after grading one Unknown card.

    `again` restarts at step 0 (+10m), `good` advances one step, `easy` two
    (both capped at the last step), and `known` leaves the Unknown queue.
    `now_unix` is a 13-digit unix millisecond timestamp.
    """
    if grade not in REVIEW_GRADES:
        raise ValueError(f"invalid grade: {grade}")
    max_step = len(REVIEW_OFFSETS) - 1
    step = max(0, min(int(step or 0), max_step))
    if grade == "known":
        return {"status": "known"}
    if grade == "again":
        next_step = 0
    elif grade == "good":
        next_step = min(step + 1, max_step)
    else:
        next_step = min(step + 2, max_step)
    return {
        "status": "unknown",
        "review_step": next_step,
        "review_due_unix": int(now_unix) + REVIEW_OFFSETS[next_step],
    }


def _prepared_text(raw: str) -> str:
    text = unicodedata.normalize("NFKC", raw or "").translate(_QUOTE_TRANSLATION)
    return " ".join(text.split())


def normalize_display(raw: str) -> str:
    """Normalized spelling that keeps original casing for display."""
    return _prepared_text(raw).strip(_OUTER_PUNCT)


def normalize_word_key(raw: str) -> str:
    """Dedup key: NFKC, whitespace, quotes, outer punctuation, casefold."""
    return normalize_display(raw).casefold()


def is_candidate_word(raw: str) -> bool:
    """Accept an English word or short phrase (1-4 tokens, <=64 chars).

    Rejects CJK text, sentence punctuation, and over-long text.
    """
    prepared = _prepared_text(raw)
    if not prepared or len(prepared) > MAX_CANDIDATE_LENGTH:
        return False
    if _SENTENCE_PUNCT_RE.search(prepared):
        return False
    key = prepared.strip(_OUTER_PUNCT).casefold()
    if not key or len(key) > MAX_CANDIDATE_LENGTH:
        return False
    return bool(_CANDIDATE_RE.fullmatch(key))


INLINE_ACTION_CAPTURE_SOURCES = {
    "translate": "translate",
    "lookup": "lookup",
}


def classify_inline_instruction(instruction: Optional[str]) -> Optional[str]:
    if not isinstance(instruction, str):
        return None
    text = instruction.strip()
    if text in TRANSLATE_INSTRUCTIONS:
        return "translate"
    if text == LOOKUP_INSTRUCTION:
        return "lookup"
    return None


def classify_inline_action(action: Optional[str], instruction: Optional[str] = None) -> Optional[str]:
    """Capture source for an inline request: an explicit action manifest id wins.

    Only old clients (no action) fall back to the preset instruction text, so a
    custom action with an empty or preset-looking instruction is never captured.
    """
    if isinstance(action, str) and action.strip():
        return INLINE_ACTION_CAPTURE_SOURCES.get(action.strip())
    return classify_inline_instruction(instruction)


def parse_inline_user_text(content: str) -> Tuple[Optional[str], Optional[str]]:
    """Return (selection, instruction) parsed from one /api/inline user message."""
    if not isinstance(content, str):
        return None, None
    instruction_match = _INSTRUCTION_RE.search(content)
    if instruction_match is None:
        return None, None
    selection_match = _SELECTION_RE.search(content)
    selection = selection_match.group(1) if selection_match else ""
    return selection, instruction_match.group(1).strip()


def capture_word(
    user_id: int,
    *,
    source: str,
    source_ref: str,
    source_text: str,
    result_text: str = "",
    source_created_at_unix: Optional[int] = None,
    dry_run: bool = False,
) -> Dict:
    """Capture one translate/lookup candidate into the Unknown study queue."""
    if source not in VALID_CAPTURE_SOURCES:
        raise ValueError(f"invalid source: {source}")
    if not isinstance(source_ref, str) or not source_ref.strip():
        raise ValueError("source_ref is required")
    ref = source_ref.strip()
    if not is_candidate_word(source_text):
        return {"captured": False, "candidate": False, "reason": "not_candidate"}
    key = normalize_word_key(source_text)
    display = normalize_display(source_text)
    if dry_run:
        preview = word_repo.preview_capture(user_id, word=key, source=source, source_ref=ref)
        return {
            "captured": False,
            "candidate": True,
            "dry_run": True,
            "reason": preview["state"],
            "state": preview["state"],
            "word": key,
            "display_word": display,
            "word_id": preview.get("word_id"),
        }
    result = word_repo.capture_word(
        user_id,
        word=key,
        display_word=display,
        source=source,
        source_ref=ref,
        source_text=source_text,
        result_text=result_text or "",
        source_created_at_unix=source_created_at_unix,
    )
    result.setdefault("display_word", display)
    return result


def list_words(
    user_id: int,
    status: Optional[str] = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    created_on: Optional[str] = None,
    created_from: Optional[str] = None,
    created_to: Optional[str] = None,
    updated_on: Optional[str] = None,
    updated_from: Optional[str] = None,
    updated_to: Optional[str] = None,
) -> List[EnglishWord]:
    if status is not None and status not in VALID_STATUSES:
        raise ValueError(f"invalid status: {status}")
    limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    offset = max(0, int(offset or 0))
    return word_repo.list_words(
        user_id,
        status=status,
        limit=limit,
        offset=offset,
        on=on,
        from_=from_,
        to=to,
        created_on=created_on,
        created_from=created_from,
        created_to=created_to,
        updated_on=updated_on,
        updated_from=updated_from,
        updated_to=updated_to,
    )


def mark_words(
    user_id: int,
    status: str,
    word_ids: Optional[Sequence[str]] = None,
    words: Optional[Sequence[str]] = None,
) -> List[EnglishWord]:
    if status not in VALID_STATUSES:
        raise ValueError(f"invalid status: {status}")
    ids = [w for w in (word_ids or []) if w]
    word_values = [w for w in (words or []) if w]
    if not ids and not word_values:
        raise ValueError("word_ids or words is required")
    return word_repo.mark_words(user_id, status, word_ids=ids, words=word_values)


def ignore_words(
    user_id: int,
    words: Optional[Sequence[str]] = None,
    word_ids: Optional[Sequence[str]] = None,
) -> List[EnglishWord]:
    ids = [w for w in (word_ids or []) if w]
    keys = []
    for raw in words or []:
        key = normalize_word_key(raw)
        if key:
            keys.append(key)
    if not ids and not keys:
        raise ValueError("word_ids or words is required")
    return word_repo.ignore_words(user_id, words=keys, word_ids=ids)


def list_due_words(user_id: int, limit: int = DEFAULT_LIMIT, now_unix: Optional[int] = None) -> List[EnglishWord]:
    limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    now = int(now_unix) if now_unix is not None else get_unix_timestamp()
    return word_repo.list_due_words(user_id, now, limit=limit)


def grade_word(
    user_id: int,
    word_id: str,
    grade: str,
    now_unix: Optional[int] = None,
) -> Optional[EnglishWord]:
    if grade not in REVIEW_GRADES:
        raise ValueError(f"invalid grade: {grade}")
    if not isinstance(word_id, str) or not word_id.strip():
        return None
    row = word_repo.get_unknown_word(user_id, word_id.strip())
    if row is None:
        return None
    now = int(now_unix) if now_unix is not None else get_unix_timestamp()
    state = next_review_state(row.review_step, grade, now)
    return word_repo.apply_review_grade(user_id, word_id.strip(), grade, state, now)


def parse_definition_json(text: str) -> Dict[str, str]:
    """Parse the inline bot reply into non-empty `en` / `zh` definitions."""
    if not isinstance(text, str):
        raise ValueError("definition response must be text")
    body = text.strip()
    fence = _MARKDOWN_FENCE_RE.match(body)
    if fence:
        body = fence.group(1).strip()
    try:
        data = json.loads(body)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"definition response is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("definition response must be a JSON object")
    parsed: Dict[str, str] = {}
    for key in ("en", "zh"):
        value = data.get(key)
        if not isinstance(value, str):
            raise ValueError(f"definition {key} must be a non-empty string")
        value = value.strip()
        if not value:
            raise ValueError(f"definition {key} must be a non-empty string")
        if len(value) > DEFINITION_MAX_LENGTH:
            raise ValueError(f"definition {key} exceeds {DEFINITION_MAX_LENGTH} characters")
        parsed[key] = value
    return {"en": parsed["en"], "zh": parsed["zh"]}


def definition_messages(word: EnglishWord) -> List[Dict[str, str]]:
    """Build the definition prompt context from the word and latest capture."""
    lines = [f"Word: {word.display_word or word.word}"]
    capture = word.capture or {}
    source_text = (capture.get("source_text") or "").strip()
    result_text = (capture.get("result_text") or "").strip()
    if source_text:
        lines.append(f"Captured context: {source_text}")
    if result_text:
        lines.append(f"Captured reply: {result_text}")
    return [{"role": "user", "content": "\n".join(lines)}]


def get_word(user_id: int, word_id: str) -> Optional[EnglishWord]:
    if not isinstance(word_id, str) or not word_id.strip():
        return None
    return word_repo.get_word(user_id, word_id.strip())


def save_definition(
    user_id: int,
    word_id: str,
    definition_en: str,
    definition_zh: str,
    generated_at_unix: Optional[int] = None,
) -> Optional[EnglishWord]:
    if not isinstance(word_id, str) or not word_id.strip():
        return None
    en = (definition_en or "").strip()
    zh = (definition_zh or "").strip()
    if not en or not zh:
        raise ValueError("definition en and zh must be non-empty")
    if len(en) > DEFINITION_MAX_LENGTH or len(zh) > DEFINITION_MAX_LENGTH:
        raise ValueError(f"definition exceeds {DEFINITION_MAX_LENGTH} characters")
    generated_at = int(generated_at_unix) if generated_at_unix is not None else get_unix_timestamp()
    return word_repo.save_definition(user_id, word_id.strip(), en, zh, generated_at)


def stats(user_id: int) -> Dict:
    return word_repo.stats(user_id)


def _message_text(message: object) -> str:
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif hasattr(part, "text") and isinstance(part.text, str):
                parts.append(part.text)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "".join(parts)
    if isinstance(content, dict):
        text = content.get("text")
        return text if isinstance(text, str) else ""
    return ""


def _inline_record(chat) -> Optional[Dict]:
    messages = getattr(chat, "messages", None) or []
    if len(messages) < 2:
        return None
    user_message, assistant_message = messages[0], messages[1]
    if getattr(user_message, "role", None) != "user":
        return None
    if getattr(assistant_message, "role", None) != "assistant":
        return None
    selection, instruction = parse_inline_user_text(_message_text(user_message))
    source = classify_inline_action(getattr(chat, "inline_action", None), instruction)
    if source is None:
        return None
    created_at = getattr(user_message, "unix_timestamp", None)
    if type(created_at) is not int:
        created_at = None
    return {
        "source": source,
        "source_ref": f"chat:{chat.id}",
        "source_text": (selection or "").strip(),
        "result_text": _message_text(assistant_message).strip(),
        "source_created_at_unix": created_at,
    }


async def _load_inline_records(user_id: int) -> List[Dict]:
    from storage.service import chat as chat_service

    records: List[Dict] = []
    offset = 0
    while True:
        chats = await chat_service.list_chats(
            user_id,
            skill="inline",
            limit=100,
            offset=offset,
            sort_by="created_at",
            sort_order="asc",
        )
        if not chats:
            break
        for summary in chats:
            chat = await chat_service.get_chat(user_id, summary.chat_id)
            if chat is None:
                continue
            record = _inline_record(chat)
            if record is not None:
                records.append(record)
        if len(chats) < 100:
            break
        offset += 100
    records.sort(key=lambda r: (r.get("source_created_at_unix") or 0, r["source_ref"]))
    return records


def _build_inline_preview(user_id: int, records: List[Dict]) -> Dict:
    excluded_items: List[Dict] = []
    candidates_by_word: Dict[str, Dict] = {}
    candidate_records = 0
    by_source: Dict[str, Dict] = {
        source: {"records": 0, "candidate_records": 0, "excluded": 0, "unique": 0}
        for source in VALID_CAPTURE_SOURCES
    }
    by_source_keys: Dict[str, set] = {source: set() for source in VALID_CAPTURE_SOURCES}
    refs: List[Tuple[str, str]] = []
    for record in records:
        source = record["source"]
        by_source.setdefault(source, {"records": 0, "candidate_records": 0, "excluded": 0, "unique": 0})
        by_source_keys.setdefault(source, set())
        by_source[source]["records"] += 1
        if not is_candidate_word(record["source_text"]):
            by_source[source]["excluded"] += 1
            excluded_items.append({
                "source": source,
                "source_ref": record["source_ref"],
                "source_text": record["source_text"],
            })
            continue
        key = normalize_word_key(record["source_text"])
        display = normalize_display(record["source_text"])
        candidate_records += 1
        by_source[source]["candidate_records"] += 1
        by_source_keys[source].add(key)
        refs.append((source, record["source_ref"]))
        item = candidates_by_word.get(key)
        if item is None:
            candidates_by_word[key] = {
                "word": key,
                "display_word": display,
                "source": source,
                "source_ref": record["source_ref"],
                "source_text": record["source_text"],
                "result_text": record["result_text"],
                "source_created_at_unix": record["source_created_at_unix"],
                "occurrences": 1,
                "sources": [source],
                "all_refs": [(source, record["source_ref"])],
            }
        else:
            item["occurrences"] += 1
            item["all_refs"].append((source, record["source_ref"]))
            if source not in item["sources"]:
                item["sources"].append(source)
            prev_ts = item["source_created_at_unix"] or 0
            cur_ts = record["source_created_at_unix"] or 0
            if cur_ts >= prev_ts:
                item.update({
                    "word": key,
                    "display_word": display,
                    "source": source,
                    "source_ref": record["source_ref"],
                    "source_text": record["source_text"],
                    "result_text": record["result_text"],
                    "source_created_at_unix": record["source_created_at_unix"],
                })
    for source in by_source:
        by_source[source]["unique"] = len(by_source_keys[source])

    states = word_repo.word_states(user_id, list(candidates_by_word.keys()))
    captured_refs = word_repo.existing_capture_refs(user_id, refs)
    counts = {"existing": 0, "new": 0, "ignored": 0}
    items: List[Dict] = []
    for key, item in candidates_by_word.items():
        state_info = states.get(key)
        if state_info and state_info["ignored"]:
            state = "ignored"
        elif state_info:
            state = "existing"
        else:
            state = "new"
        counts[state] += 1
        item["state"] = state
        item["already_captured"] = any(ref in captured_refs for ref in item["all_refs"])
        item.pop("all_refs", None)
        items.append(item)

    return {
        "source": "inline",
        "records": len(records),
        "candidate_records": candidate_records,
        "candidates": len(candidates_by_word),
        "existing": counts["existing"],
        "new": counts["new"],
        "ignored": counts["ignored"],
        "excluded": len(excluded_items),
        "already_captured": sum(1 for ref in refs if ref in captured_refs),
        "by_source": by_source,
        "items": items,
        "excluded_items": excluded_items,
    }


async def preview_inline_history(user_id: int) -> Dict:
    records = await _load_inline_records(user_id)
    return _build_inline_preview(user_id, records)


async def apply_inline_history(user_id: int) -> Dict:
    records = await _load_inline_records(user_id)
    preview = _build_inline_preview(user_id, records)
    applied = {
        "captures_created": 0,
        "words_created": 0,
        "words_existing": 0,
        "skipped_ignored": 0,
        "skipped_duplicate": 0,
        "not_candidate": 0,
    }
    for record in records:
        result = capture_word(
            user_id,
            source=record["source"],
            source_ref=record["source_ref"],
            source_text=record["source_text"],
            result_text=record["result_text"],
            source_created_at_unix=record["source_created_at_unix"],
        )
        if result.get("captured"):
            applied["captures_created"] += 1
            if result.get("created"):
                applied["words_created"] += 1
            else:
                applied["words_existing"] += 1
        else:
            reason = result.get("reason")
            if reason == "ignored":
                applied["skipped_ignored"] += 1
            elif reason == "duplicate":
                applied["skipped_duplicate"] += 1
            elif reason == "not_candidate":
                applied["not_candidate"] += 1
    preview["applied"] = applied
    return preview
