"""SQLAlchemy implementations of ``ChecklistRepository`` and ``ItemRepository``."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import CursorResult, case, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from checklist_bot.application.read_models import ChecklistSummary
from checklist_bot.domain.entities import Checklist, ListItem, ListMember
from checklist_bot.domain.enums import MemberRole, Store
from checklist_bot.infrastructure.persistence.models import (
    ChecklistModel,
    ListDealStoreModel,
    ListItemModel,
    ListMemberModel,
)


class SqlAlchemyChecklistRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, checklist: Checklist, owner: ListMember) -> None:
        self._session.add(
            ChecklistModel(
                id=checklist.id,
                name=checklist.name,
                list_type=checklist.list_type,
                owner_id=checklist.owner_id,
                created_at=checklist.created_at,
                updated_at=checklist.updated_at,
            )
        )
        self._session.add_all(_deal_store_models(checklist))
        # One flush suffices: SQLAlchemy orders the INSERTs by foreign key.
        await self.add_member(owner)

    async def update(self, checklist: Checklist) -> None:
        await self._session.execute(
            update(ChecklistModel)
            .where(ChecklistModel.id == checklist.id)
            .values(name=checklist.name, updated_at=checklist.updated_at)
        )
        # Only the stores added or dropped: a kept store keeps when its news was last told.
        await self._session.execute(
            delete(ListDealStoreModel).where(
                ListDealStoreModel.list_id == checklist.id,
                ListDealStoreModel.store.not_in(checklist.deal_stores),
            )
        )
        kept = set(
            await self._session.scalars(
                select(ListDealStoreModel.store).where(ListDealStoreModel.list_id == checklist.id)
            )
        )
        if added := checklist.deal_stores - kept:
            await self._session.execute(
                insert(ListDealStoreModel),
                [{"list_id": checklist.id, "store": store} for store in added],
            )
        await self._session.flush()

    async def add_member(self, member: ListMember) -> None:
        self._session.add(
            ListMemberModel(
                list_id=member.list_id,
                user_id=member.user_id,
                role=member.role,
                joined_at=member.joined_at,
            )
        )
        await self._session.flush()

    async def remove_member(self, list_id: UUID, user_id: UUID) -> None:
        await self._session.execute(
            delete(ListMemberModel).where(
                ListMemberModel.list_id == list_id, ListMemberModel.user_id == user_id
            )
        )

    async def get(self, list_id: UUID) -> Checklist | None:
        model = await self._session.get(ChecklistModel, list_id, populate_existing=True)
        if model is None:
            return None
        stores = await self._session.scalars(
            select(ListDealStoreModel.store).where(ListDealStoreModel.list_id == list_id)
        )
        return _checklist(model, frozenset(stores))

    async def get_member(self, list_id: UUID, user_id: UUID) -> ListMember | None:
        model = await self._session.get(ListMemberModel, (list_id, user_id), populate_existing=True)
        return None if model is None else _member(model)

    async def members(self, list_id: UUID) -> list[ListMember]:
        models = await self._session.scalars(
            select(ListMemberModel)
            .where(ListMemberModel.list_id == list_id)
            .order_by(ListMemberModel.role != MemberRole.OWNER, ListMemberModel.joined_at)
        )
        return [_member(model) for model in models]

    async def summaries_for_user(self, user_id: UUID) -> list[ChecklistSummary]:
        done = func.coalesce(func.sum(case((ListItemModel.is_completed.is_(True), 1), else_=0)), 0)
        rows = await self._session.execute(
            select(
                ChecklistModel,
                ListMemberModel.role,
                func.count(ListItemModel.id),
                done,
            )
            .join(ListMemberModel, ListMemberModel.list_id == ChecklistModel.id)
            .outerjoin(ListItemModel, ListItemModel.list_id == ChecklistModel.id)
            .where(ListMemberModel.user_id == user_id)
            .group_by(ChecklistModel.id, ListMemberModel.role)
            .order_by(ChecklistModel.updated_at.desc(), ChecklistModel.name)
        )
        return [
            ChecklistSummary(
                id=model.id,
                name=model.name,
                list_type=model.list_type,
                role=role,
                total_items=total,
                done_items=done_count,
            )
            for model, role, total, done_count in rows
        ]

    async def lock(self, list_id: UUID) -> None:
        # Any write statement takes SQLite's database-wide write lock, so a no-op update is
        # enough. On PostgreSQL this would be SELECT ... FOR UPDATE on the list's row.
        await self._session.execute(
            update(ChecklistModel)
            .where(ChecklistModel.id == list_id)
            .values(name=ChecklistModel.name)
        )

    async def touch(self, list_id: UUID, now: datetime) -> None:
        await self._session.execute(
            update(ChecklistModel).where(ChecklistModel.id == list_id).values(updated_at=now)
        )

    async def delete(self, list_id: UUID) -> None:
        # Members and items go with it through ON DELETE CASCADE.
        await self._session.execute(delete(ChecklistModel).where(ChecklistModel.id == list_id))


class SqlAlchemyItemRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_many(self, items: Sequence[ListItem]) -> None:
        self._session.add_all(
            ListItemModel(
                id=item.id,
                list_id=item.list_id,
                title=item.title,
                position=item.position,
                is_completed=item.is_completed,
                completed_by=item.completed_by,
                completed_at=item.completed_at,
                created_at=item.created_at,
                updated_at=item.updated_at,
            )
            for item in items
        )
        await self._session.flush()

    async def get(self, item_id: UUID) -> ListItem | None:
        model = await self._session.get(ListItemModel, item_id, populate_existing=True)
        return None if model is None else _item(model)

    async def for_list(self, list_id: UUID) -> list[ListItem]:
        models = await self._session.scalars(
            select(ListItemModel)
            .where(ListItemModel.list_id == list_id)
            .order_by(ListItemModel.position, ListItemModel.created_at)
        )
        return [_item(model) for model in models]

    async def count_active(self, list_id: UUID) -> int:
        count = await self._session.scalar(
            select(func.count())
            .select_from(ListItemModel)
            .where(ListItemModel.list_id == list_id, ListItemModel.is_completed.is_(False))
        )
        return count or 0

    async def max_position(self, list_id: UUID) -> int:
        position = await self._session.scalar(
            select(func.max(ListItemModel.position)).where(ListItemModel.list_id == list_id)
        )
        return position or 0

    async def update(self, item: ListItem) -> None:
        model = await self._session.get_one(ListItemModel, item.id)
        model.is_completed = item.is_completed
        model.completed_by = item.completed_by
        model.completed_at = item.completed_at
        model.updated_at = item.updated_at
        await self._session.flush()

    async def delete(self, item_id: UUID) -> None:
        await self._session.execute(delete(ListItemModel).where(ListItemModel.id == item_id))

    async def delete_completed(self, list_id: UUID) -> int:
        result = await self._session.execute(
            delete(ListItemModel).where(
                ListItemModel.list_id == list_id, ListItemModel.is_completed.is_(True)
            )
        )
        return cast(CursorResult[Any], result).rowcount


def _checklist(model: ChecklistModel, deal_stores: frozenset[Store]) -> Checklist:
    return Checklist(
        id=model.id,
        name=model.name,
        list_type=model.list_type,
        owner_id=model.owner_id,
        created_at=model.created_at,
        updated_at=model.updated_at,
        deal_stores=deal_stores,
    )


def _deal_store_models(checklist: Checklist) -> list[ListDealStoreModel]:
    return [ListDealStoreModel(list_id=checklist.id, store=s) for s in checklist.deal_stores]


def _member(model: ListMemberModel) -> ListMember:
    return ListMember(
        list_id=model.list_id,
        user_id=model.user_id,
        role=model.role,
        joined_at=model.joined_at,
    )


def _item(model: ListItemModel) -> ListItem:
    return ListItem(
        id=model.id,
        list_id=model.list_id,
        title=model.title,
        position=model.position,
        is_completed=model.is_completed,
        completed_by=model.completed_by,
        completed_at=model.completed_at,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )
