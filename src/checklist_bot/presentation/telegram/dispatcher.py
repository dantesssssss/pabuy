"""Factory for the aiogram ``Dispatcher``, where routers and middlewares are registered."""

import logging

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllPrivateChats,
    MenuButtonDefault,
    MenuButtonWebApp,
    WebAppInfo,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.application.interfaces.deals import ItemMatcher
from checklist_bot.application.services.deal_service import MatchBudget
from checklist_bot.presentation.telegram.digests import ChangeDigests
from checklist_bot.presentation.telegram.handlers import (
    deals,
    errors,
    invitations,
    items,
    lists,
    members,
    settings,
    start,
    thanks,
)
from checklist_bot.presentation.telegram.middlewares.database import DatabaseMiddleware
from checklist_bot.presentation.telegram.middlewares.pending_input import abandon_pending_input
from checklist_bot.presentation.telegram.middlewares.user import UserMiddleware

BOT_COMMANDS = [
    BotCommand(command="lists", description="Your lists"),
    BotCommand(command="newlist", description="Create a list"),
    BotCommand(command="settings", description="Settings"),
]


# How long pending change digests may take to go out when the bot stops.
SHUTDOWN_GRACE_SECONDS = 5.0


logger = logging.getLogger(__name__)


def create_dispatcher(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    change_digests: ChangeDigests | None = None,
    item_matcher: ItemMatcher | None = None,
    match_budget: MatchBudget | None = None,
    admin_telegram_id: int | None = None,
    dashboard_url: str | None = None,
) -> Dispatcher:
    """Create the dispatcher with its middlewares and routers.

    Without an ``item_matcher`` (no Gemini key) the server has no deal search. Tests pass a
    ``match_budget`` to change how many matches a user may ask for per day. Without an
    ``admin_telegram_id`` (``ALERT_CHAT_ID``) nobody can suggest thank-you phrases. With a
    ``dashboard_url``, the admin's /settings and menu button open the admin dashboard.

    ``SimpleEventIsolation`` handles updates from the same user in the same chat one at a
    time, so a double tap or a repeated ``/start`` cannot race. Its lock is taken by aiogram's
    built-in middlewares, which run before the ones registered here.
    """
    # Workflow data: aiogram passes `change_digests` to every handler that asks for it.
    digests = change_digests or ChangeDigests()
    dispatcher = Dispatcher(
        events_isolation=SimpleEventIsolation(),
        change_digests=digests,
        dashboard_url=dashboard_url,
    )

    async def deliver_pending_digests() -> None:
        # Runs before aiogram closes the bot's HTTP session.
        await digests.flush(grace=SHUTDOWN_GRACE_SECONDS)

    dispatcher.shutdown.register(deliver_pending_digests)

    # Update-level middlewares run before event-level ones, so the session exists before the
    # user is registered. Users are registered only from their own messages and button taps:
    # other private-chat updates (e.g. business messages from a connected account's customers)
    # can come from people who never started the bot.
    user_middleware = UserMiddleware()
    dispatcher.update.outer_middleware(
        DatabaseMiddleware(
            session_factory, item_matcher, match_budget, admin_telegram_id=admin_telegram_id
        )
    )
    dispatcher.message.outer_middleware(user_middleware)
    dispatcher.callback_query.outer_middleware(user_middleware)
    dispatcher.callback_query.middleware(abandon_pending_input)

    # Routers are built per dispatcher: an aiogram router can only be attached once.
    # Order matters: the first matching handler wins. `invitations` handles "/start <token>",
    # which `start` would also match, and `items` takes any plain text.
    dispatcher.include_routers(
        errors.create_router(),
        invitations.create_router(),
        start.create_router(),
        lists.create_router(),
        members.create_router(),
        deals.create_router(),
        thanks.create_router(),
        settings.create_router(),
        items.create_router(),
    )
    dispatcher.startup.register(set_bot_commands)
    if admin_telegram_id is not None:
        admin = admin_telegram_id

        async def admin_menu_button(bot: Bot) -> None:
            await set_admin_menu_button(bot, admin, dashboard_url)

        dispatcher.startup.register(admin_menu_button)
    return dispatcher


async def set_admin_menu_button(
    bot: Bot, admin_telegram_id: int, dashboard_url: str | None
) -> None:
    """The button next to the admin's message field opens the dashboard, or the command list
    again once the dashboard is off. Only the admin's chat changes. Best effort: the admin
    may never have started the bot."""
    button: MenuButtonDefault | MenuButtonWebApp = (
        MenuButtonDefault()
        if dashboard_url is None
        else MenuButtonWebApp(text="Dashboard", web_app=WebAppInfo(url=dashboard_url))
    )
    try:
        await bot.set_chat_menu_button(chat_id=admin_telegram_id, menu_button=button)
    except TelegramAPIError as error:
        logger.warning("Could not set the admin's menu button: %s", error)


async def set_bot_commands(bot: Bot) -> None:
    """Fill the command menu Telegram shows next to the message field."""
    await bot.set_my_commands(BOT_COMMANDS, scope=BotCommandScopeAllPrivateChats())
