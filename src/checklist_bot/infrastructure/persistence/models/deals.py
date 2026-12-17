"""ORM models for deal search: ``leaflets``, ``offers``, ``list_deal_stores``,
``item_deals`` and ``item_search_words``.

Validity dates are ``DATE`` columns holding Polish calendar dates, as leaflets print them,
not UTC instants (see docs/DATABASE.md §1). SQLite stores them as ISO text, which compares
in date order.
"""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from checklist_bot.domain.enums import Store
from checklist_bot.infrastructure.persistence.models.base import Base
from checklist_bot.infrastructure.persistence.models.types import UtcDateTime


def _store_column() -> Mapped[Store]:
    return mapped_column(
        Enum(Store, name="store", native_enum=False, create_constraint=True, length=16)
    )


class LeafletModel(Base):
    __tablename__ = "leaflets"
    __table_args__ = (
        CheckConstraint("valid_from <= valid_until", name="valid_range"),
        CheckConstraint("pages_read >= 0", name="pages_read_not_negative"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    store: Mapped[Store] = _store_column()
    source_id: Mapped[str] = mapped_column(String(64), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    source_url: Mapped[str] = mapped_column(String(500))
    valid_from: Mapped[date] = mapped_column(Date)
    valid_until: Mapped[date] = mapped_column(Date)
    imported_at: Mapped[datetime] = mapped_column(UtcDateTime)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime)
    pages_read: Mapped[int] = mapped_column(Integer)
    finished: Mapped[bool] = mapped_column(Boolean)


class OfferModel(Base):
    __tablename__ = "offers"
    __table_args__ = (
        CheckConstraint("valid_from <= valid_until", name="valid_range"),
        CheckConstraint("price_grosze IS NOT NULL OR promo IS NOT NULL", name="price_or_promo"),
        # Deal search reads a store's offers that are still running.
        Index("ix_offers_store_valid_until", "store", "valid_until"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    # Indexed: deleting an ended leaflet cascades through it.
    leaflet_id: Mapped[UUID] = mapped_column(
        ForeignKey("leaflets.id", ondelete="CASCADE"), index=True
    )
    store: Mapped[Store] = _store_column()
    product: Mapped[str] = mapped_column(String(200))
    price_grosze: Mapped[int | None] = mapped_column(Integer)
    regular_price_grosze: Mapped[int | None] = mapped_column(Integer)
    promo: Mapped[str | None] = mapped_column(String(200))
    conditions: Mapped[str | None] = mapped_column(String(200))
    valid_from: Mapped[date] = mapped_column(Date)
    valid_until: Mapped[date] = mapped_column(Date)
    page: Mapped[int] = mapped_column(Integer)
    # When the import saved it: its leaflet's ``updated_at`` then. New-deal messages are
    # about offers saved since a list's members were last told.
    imported_at: Mapped[datetime] = mapped_column(UtcDateTime)


class ListDealStoreModel(Base):
    """A store whose deals a shopping list looks for."""

    __tablename__ = "list_deal_stores"

    list_id: Mapped[UUID] = mapped_column(
        ForeignKey("lists.id", ondelete="CASCADE"), primary_key=True
    )
    store: Mapped[Store] = mapped_column(
        Enum(Store, name="store", native_enum=False, create_constraint=True, length=16),
        primary_key=True,
    )
    # The list's members were told about deals in this store's offers saved up to then. Set
    # when the store is chosen, and by every morning's new-deal messages.
    notified_at: Mapped[datetime | None] = mapped_column(UtcDateTime)


class ItemDealModel(Base):
    """An offer the AI model matched with a list item."""

    __tablename__ = "item_deals"

    item_id: Mapped[UUID] = mapped_column(
        ForeignKey("list_items.id", ondelete="CASCADE"), primary_key=True
    )
    # Indexed: deleting an ended leaflet's offers deletes their matches.
    offer_id: Mapped[UUID] = mapped_column(
        ForeignKey("offers.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class ItemSearchWordsModel(Base):
    """The search words the AI model gave for a list item, which find its candidate offers.
    Kept per item, never shared: the prompt held the list's other item names too."""

    __tablename__ = "item_search_words"

    item_id: Mapped[UUID] = mapped_column(
        ForeignKey("list_items.id", ondelete="CASCADE"), primary_key=True
    )
    # Folded words; an empty list when the model had none worth keeping.
    words: Mapped[list[str]] = mapped_column(JSON)


class MutedDealItemModel(Base):
    """A list item its list's members get no new-deal messages about. It keeps its 🏷 price
    and its offers on the Deals screen. Goes when the item does."""

    __tablename__ = "muted_deal_items"

    item_id: Mapped[UUID] = mapped_column(
        ForeignKey("list_items.id", ondelete="CASCADE"), primary_key=True
    )
    muted_at: Mapped[datetime] = mapped_column(UtcDateTime)


class DealRunModel(Base):
    """What a run of the deals job did, for the admin's dashboard; kept for 30 days."""

    __tablename__ = "deal_runs"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    # Indexed: the dashboard reads the latest runs, and old ones are deleted by it.
    started_at: Mapped[datetime] = mapped_column(UtcDateTime, index=True)
    finished_at: Mapped[datetime] = mapped_column(UtcDateTime)
    leaflets_imported: Mapped[int] = mapped_column(Integer)
    offers_imported: Mapped[int] = mapped_column(Integer)
    leaflets_deleted: Mapped[int] = mapped_column(Integer)
    leaflets_postponed: Mapped[int] = mapped_column(Integer)
    lists_matched: Mapped[int] = mapped_column(Integer)
    lists_postponed: Mapped[int] = mapped_column(Integer)
    # NULL: a run before noon, which tells no one (deal_notices_due).
    lists_told: Mapped[int | None] = mapped_column(Integer)
    quota_exhausted: Mapped[bool] = mapped_column(Boolean)
    failure_count: Mapped[int] = mapped_column(Integer)
    # The first few failures, cut short (DealRun.record).
    failures: Mapped[list[str]] = mapped_column(JSON)
    quota_day: Mapped[date] = mapped_column(Date, index=True)
    # By API key number as a string (JSON object keys): requests, and ISO 8601 times.
    model_requests: Mapped[dict[str, int]] = mapped_column(JSON)
    keys_used_up: Mapped[dict[str, str]] = mapped_column(JSON)
