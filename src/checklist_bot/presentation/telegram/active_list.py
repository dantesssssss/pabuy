"""The list a user last opened: plain text messages add items to it.

Kept in aiogram's FSM data (in memory), so it is forgotten when the bot restarts; the user
then opens a list again with /lists.
"""

from uuid import UUID

from aiogram.fsm.context import FSMContext

_KEY = "active_list_id"


async def remember_active_list(state: FSMContext, list_id: UUID) -> None:
    await state.update_data({_KEY: str(list_id)})


async def get_active_list(state: FSMContext) -> UUID | None:
    value = (await state.get_data()).get(_KEY)
    return UUID(value) if value else None


async def forget_active_list(state: FSMContext, list_id: UUID) -> None:
    """Forget the active list if it is ``list_id`` (e.g. after the list was deleted)."""
    if await get_active_list(state) == list_id:
        await state.update_data({_KEY: None})
