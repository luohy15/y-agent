from sqlalchemy import (
    BigInteger,
    Column,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from .base import Base, BaseEntity


class EnglishWordCaptureEntity(Base, BaseEntity):
    __tablename__ = "english_word_capture"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    word_pk = Column(Integer, ForeignKey("english_word.id", ondelete="CASCADE"), nullable=False, index=True)

    source = Column(String, nullable=False)
    source_ref = Column(String, nullable=False)
    source_text = Column(Text, nullable=True)
    result_text = Column(Text, nullable=True)
    source_created_at_unix = Column(BigInteger, nullable=True)

    __table_args__ = (
        UniqueConstraint("user_id", "source", "source_ref"),
    )
