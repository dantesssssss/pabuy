"""Messages to members about new deals, sent by the daily job (``checklist-bot deals``)."""

from collections.abc import Sequence

from aiogram import Bot

from checklist_bot.application.read_models import DealNotice
from checklist_bot.presentation.telegram.keyboards.deals import notice_keyboard
from checklist_bot.presentation.telegram.messaging import notify
from checklist_bot.presentation.telegram.texts import new_deals_text


async def send_deal_notices(bot: Bot, notices: Sequence[DealNotice]) -> int:
    """Message each list's members, best effort. Returns how many messages were tried."""
    tried = 0
    for notice in notices:
        await notify(
            bot, notice.notify, new_deals_text(notice), notice_keyboard(notice.checklist.id)
        )
        tried += len(notice.notify)
    return tried
