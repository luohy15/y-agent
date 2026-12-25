from sqlalchemy import Column, Index, Integer, String, ForeignKey, UniqueConstraint, SmallInteger
from .base import Base, BaseEntity


class TagVocabularyEntity(Base, BaseEntity):
    """Durable, owner-scoped canonical tag registry (todo 3290).

    Unlike entity_tag (a usage projection over carriers), a row here can exist
    with zero entity_tag uses: creating a tag is a first-class action, not
    something inferred only from tagging a carrier. Membership writes require
    existing vocabulary under the owner lock (see storage.repository.entity_tag).
    Only explicit creation and coordinated rename register new spellings, so
    membership writes cannot introduce unknown tags.
    """

    __tablename__ = "tag_vocabulary"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    tag = Column(String, nullable=False)
    tag_bidx = Column(String, nullable=True)
    enc_version = Column(SmallInteger, nullable=False, server_default="0", default=0)
    # Single-parent hierarchy (todo 5048): internal parent vocabulary row id
    # for the same owner, NULL for a root tag. Identity stays stable across
    # rename because the link is by row id, not by tag text (and encrypted
    # tenants keep the link outside the blind index).
    parent_id = Column(Integer, ForeignKey('tag_vocabulary.id'), nullable=True)

    __table_args__ = (
        UniqueConstraint("user_id", "tag"),
        Index("ix_tag_vocabulary_user_parent", "user_id", "parent_id"),
    )
