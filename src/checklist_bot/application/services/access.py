"""Checks shared by the services that work on lists."""

from uuid import UUID

from checklist_bot.application.interfaces.repositories import ChecklistRepository, UserRepository
from checklist_bot.domain.entities import MAX_LISTS_PER_USER, Checklist, ListMember, User
from checklist_bot.domain.exceptions import ListNotFoundError, TooManyListsError


async def require_membership(
    checklists: ChecklistRepository, user: User, list_id: UUID
) -> tuple[Checklist, ListMember]:
    """Return the list and the user's membership, or raise ``ListNotFoundError``.

    A missing list and someone else's list get the same answer, so list IDs reveal nothing.
    """
    member = await checklists.get_member(list_id, user.id)
    checklist = None if member is None else await checklists.get(list_id)
    if member is None or checklist is None:
        raise ListNotFoundError
    return checklist, member


async def ensure_room_for_another_list(checklists: ChecklistRepository, user: User) -> None:
    """Raise ``TooManyListsError`` if the user cannot be in one more list."""
    if len(await checklists.summaries_for_user(user.id)) >= MAX_LISTS_PER_USER:
        raise TooManyListsError(
            f"You can be in at most {MAX_LISTS_PER_USER} lists. "
            "Delete or leave one you no longer need first."
        )


async def other_members(
    checklists: ChecklistRepository, users: UserRepository, list_id: UUID, actor: User
) -> list[User]:
    """The list's members other than ``actor``: who to tell about a change."""
    members = await checklists.members(list_id)
    return await users.get_many([m.user_id for m in members if m.user_id != actor.id])
