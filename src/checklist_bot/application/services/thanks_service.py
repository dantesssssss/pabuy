"""Members thanking whoever ticked items off: a thank-you in a random language, or a
message of their own.

Nothing is stored. The buttons carry a list ID and the recipient's Telegram ID, which a
modified client can forge, so both people are checked against the database on every step:
a thank-you only ever reaches someone who shares a list with its sender.
"""

import secrets
from collections.abc import Callable
from uuid import UUID

from checklist_bot.application.interfaces.repositories import ChecklistRepository, UserRepository
from checklist_bot.application.read_models import Thanks
from checklist_bot.application.services.access import require_membership
from checklist_bot.domain.entities import Checklist, User
from checklist_bot.domain.entities.thanks import thanks_message
from checklist_bot.domain.exceptions import MemberNotFoundError, ThanksOutOfDateError
from checklist_bot.domain.thank_you_phrases import THANK_YOU_PHRASES


class ThanksService:
    def __init__(
        self,
        checklists: ChecklistRepository,
        users: UserRepository,
        *,
        pick: Callable[[int], int] = secrets.randbelow,
    ) -> None:
        """``pick(n)`` returns a number from 0 to n - 1: which phrase to suggest."""
        self._checklists = checklists
        self._users = users
        self._pick = pick

    async def preview(
        self, *, actor: User, list_id: UUID, telegram_id: int, instead_of: int | None = None
    ) -> Thanks:
        """A thank-you in a random language, for the actor to see before sending it; with
        ``instead_of``, one other than that phrase."""
        checklist, recipient = await self.recipient(
            actor=actor, list_id=list_id, telegram_id=telegram_id
        )
        phrases = THANK_YOU_PHRASES
        if instead_of is not None and 0 <= instead_of < len(phrases) and len(phrases) > 1:
            index = self._pick(len(phrases) - 1)
            index += index >= instead_of  # every phrase but that one, equally likely
        else:
            index = self._pick(len(phrases))
        return Thanks(checklist=checklist, recipient=recipient, text=phrases[index], index=index)

    async def thank(self, *, actor: User, list_id: UUID, telegram_id: int, index: int) -> Thanks:
        """The thank-you the actor was shown, to send now."""
        checklist, recipient = await self.recipient(
            actor=actor, list_id=list_id, telegram_id=telegram_id
        )
        phrases = THANK_YOU_PHRASES
        if not 0 <= index < len(phrases):
            raise ThanksOutOfDateError
        return Thanks(checklist=checklist, recipient=recipient, text=phrases[index], index=index)

    async def message(self, *, actor: User, list_id: UUID, telegram_id: int, text: str) -> Thanks:
        """The actor's own message, to send now. Raises ``InvalidThanksMessageError`` for an
        empty or overlong one."""
        checklist, recipient = await self.recipient(
            actor=actor, list_id=list_id, telegram_id=telegram_id
        )
        return Thanks(checklist=checklist, recipient=recipient, text=thanks_message(text))

    async def recipient(
        self, *, actor: User, list_id: UUID, telegram_id: int
    ) -> tuple[Checklist, User]:
        """The list, and the member the actor wants to thank: another member of that list.

        ``telegram_id`` comes from callback data, so it may name anyone, or no one.
        """
        checklist, _ = await require_membership(self._checklists, actor, list_id)
        recipient = await self._users.get_by_telegram_id(telegram_id)
        if (
            recipient is None
            or recipient.id == actor.id
            or await self._checklists.get_member(list_id, recipient.id) is None
        ):
            raise MemberNotFoundError
        return checklist, recipient
