"""Totals for the admin's dashboard, counted in the database in one query."""

from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, ScalarSelect, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from checklist_bot.application.read_models import UsageTotals
from checklist_bot.domain.enums import ListType
from checklist_bot.infrastructure.persistence.models import (
    ChecklistModel,
    ListItemModel,
    ListMemberModel,
    UserModel,
)


class SqlAlchemyDashboardRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def usage_totals(self, *, day_ago: datetime, week_ago: datetime) -> UsageTotals:
        shared = (
            select(ListMemberModel.list_id)
            .group_by(ListMemberModel.list_id)
            .having(func.count() > 1)
            .subquery()
        )
        row = (
            await self._session.execute(
                select(
                    _count(UserModel),
                    _count(UserModel, UserModel.created_at >= week_ago),
                    _count(UserModel, UserModel.last_seen_at >= day_ago),
                    _count(UserModel, UserModel.last_seen_at >= week_ago),
                    _count(ChecklistModel),
                    _count(ChecklistModel, ChecklistModel.list_type == ListType.SHOPPING),
                    select(func.count()).select_from(shared).scalar_subquery(),
                    _count(ChecklistModel, ChecklistModel.updated_at >= week_ago),
                    _count(ListItemModel, ListItemModel.is_completed.is_(False)),
                    _count(ListItemModel, ListItemModel.is_completed.is_(True)),
                )
            )
        ).one()
        return UsageTotals(
            users=row[0],
            users_joined_this_week=row[1],
            users_active_today=row[2],
            users_active_this_week=row[3],
            lists=row[4],
            shopping_lists=row[5],
            shared_lists=row[6],
            lists_changed_this_week=row[7],
            open_items=row[8],
            completed_items=row[9],
        )


def _count(model: Any, *where: ColumnElement[bool]) -> ScalarSelect[int]:
    return select(func.count()).select_from(model).where(*where).scalar_subquery()
