from dataclasses import dataclass
from typing import Dict, Optional


@dataclass
class EnglishWord:
    word_id: str
    word: str
    rank: Optional[int]
    status: str = "unseen"
    display_word: Optional[str] = None
    marked_at: Optional[str] = None
    marked_at_unix: Optional[int] = None
    ignored_at: Optional[str] = None
    ignored_at_unix: Optional[int] = None
    review_due_unix: Optional[int] = None
    review_step: int = 0
    reviewed_at_unix: Optional[int] = None
    definition_en: Optional[str] = None
    definition_zh: Optional[str] = None
    definition_generated_at_unix: Optional[int] = None
    capture: Optional[Dict] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    created_at_unix: Optional[int] = None
    updated_at_unix: Optional[int] = None

    @classmethod
    def from_dict(cls, data: Dict) -> "EnglishWord":
        marked_unix = data.get("marked_at_unix")
        ignored_unix = data.get("ignored_at_unix")
        review_due = data.get("review_due_unix")
        review_step = data.get("review_step")
        reviewed_unix = data.get("reviewed_at_unix")
        definition_generated = data.get("definition_generated_at_unix")
        rank = data.get("rank")
        return cls(
            word_id=data["word_id"],
            word=data["word"],
            rank=int(rank) if rank is not None else None,
            status=data.get("status") or "unseen",
            display_word=data.get("display_word"),
            marked_at=data.get("marked_at"),
            marked_at_unix=int(marked_unix) if marked_unix is not None else None,
            ignored_at=data.get("ignored_at"),
            ignored_at_unix=int(ignored_unix) if ignored_unix is not None else None,
            review_due_unix=int(review_due) if review_due is not None else None,
            review_step=int(review_step) if review_step is not None else 0,
            reviewed_at_unix=int(reviewed_unix) if reviewed_unix is not None else None,
            definition_en=data.get("definition_en"),
            definition_zh=data.get("definition_zh"),
            definition_generated_at_unix=(
                int(definition_generated) if definition_generated is not None else None
            ),
            capture=data.get("capture"),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
            created_at_unix=data.get("created_at_unix"),
            updated_at_unix=data.get("updated_at_unix"),
        )

    def to_dict(self) -> Dict:
        result = {
            "word_id": self.word_id,
            "word": self.word,
            "display_word": self.display_word,
            "rank": self.rank,
            "status": self.status,
            "marked_at": self.marked_at,
            "marked_at_unix": self.marked_at_unix,
            "ignored_at": self.ignored_at,
            "ignored_at_unix": self.ignored_at_unix,
            "review_due_unix": self.review_due_unix,
            "review_step": self.review_step,
            "reviewed_at_unix": self.reviewed_at_unix,
            "definition_en": self.definition_en,
            "definition_zh": self.definition_zh,
            "definition_generated_at_unix": self.definition_generated_at_unix,
            "capture": self.capture,
        }
        if self.created_at is not None:
            result["created_at"] = self.created_at
        if self.updated_at is not None:
            result["updated_at"] = self.updated_at
        if self.created_at_unix is not None:
            result["created_at_unix"] = self.created_at_unix
        if self.updated_at_unix is not None:
            result["updated_at_unix"] = self.updated_at_unix
        return result
