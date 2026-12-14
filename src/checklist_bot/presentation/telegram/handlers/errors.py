"""Turning exceptions from handlers into replies.

``DomainError`` messages are meant for users and are shown as they are. Anything else is
logged and answered with a generic message, so a tapped button never keeps spinning.
"""

import logging

from aiogram import Router, html
from aiogram.filters import ExceptionTypeFilter
from aiogram.types import ErrorEvent, Update

from checklist_bot.domain.exceptions import DomainError

logger = logging.getLogger(__name__)

# The change may have been saved before the failure (e.g. only the reply failed), so the
# user is pointed at the list rather than told to repeat it, which could duplicate items.
GENERIC_ERROR = "Something went wrong. Check /lists to see what was saved before trying again."


def create_router() -> Router:
    router = Router(name="errors")
    router.errors.register(handle_domain_error, ExceptionTypeFilter(DomainError))
    router.errors.register(handle_unexpected_error)
    return router


async def handle_domain_error(event: ErrorEvent) -> None:
    await _notify(event.update, str(event.exception))


async def handle_unexpected_error(event: ErrorEvent) -> None:
    logger.error(
        "Unhandled error while processing update %s",
        event.update.update_id,
        exc_info=event.exception,
    )
    await _notify(event.update, GENERIC_ERROR)


async def _notify(update: Update, text: str) -> None:
    try:
        if update.callback_query is not None:
            await update.callback_query.answer(text, show_alert=True)
        elif update.message is not None:
            await update.message.answer(html.quote(text))
    except Exception:
        # Telegram itself may be what failed (it is down, or the button tap is too old to
        # answer). Nothing more can be done for this update.
        logger.warning("Could not tell the user about an error", exc_info=True)
