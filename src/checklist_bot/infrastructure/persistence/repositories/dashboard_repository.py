"""Totals for the admin's dashboard, counted in the database."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import ColumnElement, ScalarSelect, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from checklist_bot.application.read_models import StoreDeals, UsageTotals
from checklist_bot.domain.entities import DealRun, ThankYouPhrase
from checklist_bot.domain.enums import ListType, PhraseStatus, Store
from checklist_bot.infrastructure.persistence.models import (
    ChecklistModel,
    DealRunModel,
    LeafletModel,
    ListDealStoreModel,
    ListItemModel,
    ListMemberModel,
    MutedDealItemModel,
    OfferModel,
    ThankYouPhraseModel,
    UserModel,
)
from checklist_bot.infrastructure.persistence.repositories.thank_you_phrase_repository import (
    to_phrase,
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

    async def recent_runs(self, limit: int) -> list[DealRun]:
        runs = await self._session.scalars(
            select(DealRunModel).order_by(DealRunModel.started_at.desc()).limit(limit)
        )
        return [_run(model) for model in runs]

    async def runs_on_quota_day(self, day: date) -> list[DealRun]:
        runs = await self._session.scalars(
            select(DealRunModel)
            .where(DealRunModel.quota_day == day)
            .order_by(DealRunModel.started_at)
        )
        return [_run(model) for model in runs]

    async def store_deals(self, today: date) -> list[StoreDeals]:
        leaflets = await self._per_store(LeafletModel.store, LeafletModel.valid_until >= today)
        offers = await self._per_store(OfferModel.store, OfferModel.valid_until >= today)
        lists = await self._per_store(ListDealStoreModel.store)
        return [
            StoreDeals(
                store=store,
                leaflets=leaflets.get(store, 0),
                offers=offers.get(store, 0),
                lists=lists.get(store, 0),
            )
            for store in Store
        ]

    async def muted_item_count(self) -> int:
        count: int = (
            await self._session.scalar(select(func.count()).select_from(MutedDealItemModel)) or 0
        )
        return count

    async def pending_phrases(self, limit: int) -> list[ThankYouPhrase]:
        phrases = await self._session.scalars(
            select(ThankYouPhraseModel)
            .where(ThankYouPhraseModel.status == PhraseStatus.PENDING)
            .order_by(ThankYouPhraseModel.created_at, ThankYouPhraseModel.id)
            .limit(limit)
        )
        return [to_phrase(model) for model in phrases]

    async def pending_phrase_count(self) -> int:
        count: int = (
            await self._session.scalar(
                select(func.count()).where(ThankYouPhraseModel.status == PhraseStatus.PENDING)
            )
            or 0
        )
        return count

    async def _per_store(self, store: Any, *where: ColumnElement[bool]) -> dict[Store, int]:
        rows = await self._session.execute(
            select(store, func.count()).where(*where).group_by(store)
        )
        return dict(rows.all())


def _run(model: DealRunModel) -> DealRun:
    return DealRun(
        id=model.id,
        started_at=model.started_at,
        finished_at=model.finished_at,
        leaflets_imported=model.leaflets_imported,
        offers_imported=model.offers_imported,
        leaflets_deleted=model.leaflets_deleted,
        leaflets_postponed=model.leaflets_postponed,
        lists_matched=model.lists_matched,
        lists_postponed=model.lists_postponed,
        lists_told=model.lists_told,
        quota_exhausted=model.quota_exhausted,
        failure_count=model.failure_count,
        failures=list(model.failures),
        quota_day=model.quota_day,
        model_requests={int(key): count for key, count in model.model_requests.items()},
        keys_used_up={
            int(key): datetime.fromisoformat(at) for key, at in model.keys_used_up.items()
        },
    )


def _count(model: Any, *where: ColumnElement[bool]) -> ScalarSelect[int]:
    return select(func.count()).select_from(model).where(*where).scalar_subquery()
