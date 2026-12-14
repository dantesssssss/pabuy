"""SQLAlchemy implementation of ``InvitationRepository``."""

from typing import Any, cast

from sqlalchemy import CursorResult, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from checklist_bot.domain.entities import Invitation
from checklist_bot.infrastructure.persistence.models import InvitationModel


class SqlAlchemyInvitationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, invitation: Invitation) -> None:
        self._session.add(
            InvitationModel(
                id=invitation.id,
                list_id=invitation.list_id,
                token_hash=invitation.token_hash,
                created_by=invitation.created_by,
                created_at=invitation.created_at,
                expires_at=invitation.expires_at,
                accepted_at=invitation.accepted_at,
                accepted_by=invitation.accepted_by,
            )
        )
        await self._session.flush()

    async def get_by_token_hash(self, token_hash: str) -> Invitation | None:
        model = await self._session.scalar(
            select(InvitationModel).where(InvitationModel.token_hash == token_hash)
        )
        return None if model is None else _invitation(model)

    async def mark_accepted(self, invitation: Invitation) -> bool:
        # Conditional UPDATE: of two simultaneous acceptances, only one matches the row.
        result = await self._session.execute(
            update(InvitationModel)
            .where(InvitationModel.id == invitation.id, InvitationModel.accepted_at.is_(None))
            .values(accepted_at=invitation.accepted_at, accepted_by=invitation.accepted_by)
        )
        return cast(CursorResult[Any], result).rowcount == 1


def _invitation(model: InvitationModel) -> Invitation:
    return Invitation(
        id=model.id,
        list_id=model.list_id,
        token_hash=model.token_hash,
        created_by=model.created_by,
        created_at=model.created_at,
        expires_at=model.expires_at,
        accepted_at=model.accepted_at,
        accepted_by=model.accepted_by,
    )
