"""ORM models for ``lists``, ``list_members`` and ``list_items``."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, Enum, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from checklist_bot.domain.enums import ListType, MemberRole
from checklist_bot.infrastructure.persistence.models.base import Base
from checklist_bot.infrastructure.persistence.models.types import UtcDateTime


class ChecklistModel(Base):
    __tablename__ = "lists"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    list_type: Mapped[ListType] = mapped_column(
        "type",
        Enum(ListType, name="list_type", native_enum=False, create_constraint=True, length=16),
    )
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime)
    # Deal search: when the list's items were last matched with offers; NULL when they never
    # were since its stores were chosen.
    deals_matched_at: Mapped[datetime | None] = mapped_column(UtcDateTime)


_OWNER_ROLE = text("role = 'OWNER'")


class ListMemberModel(Base):
    __tablename__ = "list_members"
    __table_args__ = (
        # Exactly one owner per list (partial unique index; SQLite and PostgreSQL).
        Index(
            "uq_list_members_one_owner",
            "list_id",
            unique=True,
            sqlite_where=_OWNER_ROLE,
            postgresql_where=_OWNER_ROLE,
        ),
    )

    list_id: Mapped[UUID] = mapped_column(
        ForeignKey("lists.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[MemberRole] = mapped_column(
        Enum(MemberRole, name="member_role", native_enum=False, create_constraint=True, length=16)
    )
    joined_at: Mapped[datetime] = mapped_column(UtcDateTime)


class ListItemModel(Base):
    __tablename__ = "list_items"
    __table_args__ = (
        CheckConstraint(
            "(is_completed AND completed_at IS NOT NULL)"
            " OR (NOT is_completed AND completed_at IS NULL AND completed_by IS NULL)",
            name="completion_consistent",
        ),
        Index("ix_list_items_list_id_position", "list_id", "position"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    list_id: Mapped[UUID] = mapped_column(ForeignKey("lists.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(200))
    position: Mapped[int]
    is_completed: Mapped[bool]
    completed_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    completed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime)
