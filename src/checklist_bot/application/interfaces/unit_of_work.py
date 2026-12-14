"""Transaction boundary for use cases."""

from typing import Protocol


class UnitOfWork(Protocol):
    """Commits the changes made through repositories.

    A service calls ``commit()`` once its changes are complete, before anything is sent to
    Telegram, so a failed reply never undoes saved data. Changes that are never committed are
    discarded when the update ends.
    """

    async def commit(self) -> None: ...
