import logging

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SetChatMenuButton
from aiogram.types import MenuButtonDefault, MenuButtonWebApp

from bot_harness import RecordingSession
from checklist_bot.application.read_models import SettingsView
from checklist_bot.presentation.telegram.dispatcher import set_admin_menu_button
from checklist_bot.presentation.telegram.keyboards.settings import settings_keyboard

URL = "https://admin.example.com/"


def test_only_the_admins_settings_open_the_dashboard() -> None:
    admin = settings_keyboard(SettingsView(can_suggest=True, pending=0), URL)
    assert admin is not None
    [first, *_] = [button for row in admin.inline_keyboard for button in row]
    assert first.text == "📊 Dashboard"
    assert first.web_app is not None
    assert first.web_app.url == URL

    member = settings_keyboard(SettingsView(can_suggest=True), URL)
    assert member is not None
    assert all(button.web_app is None for row in member.inline_keyboard for button in row)

    dashboard_off = settings_keyboard(SettingsView(can_suggest=True, pending=0), None)
    assert dashboard_off is not None
    assert all(b.web_app is None for row in dashboard_off.inline_keyboard for b in row)


async def test_the_admins_menu_button_opens_the_dashboard_or_the_commands_again() -> None:
    telegram = RecordingSession()
    bot = Bot("123456:TEST", session=telegram)

    await set_admin_menu_button(bot, 42, URL)
    await set_admin_menu_button(bot, 42, None)

    first, second = [r for r in telegram.requests if isinstance(r, SetChatMenuButton)]
    assert first.chat_id == 42
    assert isinstance(first.menu_button, MenuButtonWebApp)
    assert first.menu_button.web_app.url == URL
    assert isinstance(second.menu_button, MenuButtonDefault)


async def test_a_menu_button_telegram_refuses_is_only_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    telegram = RecordingSession()
    # The admin never started the bot.
    telegram.errors[SetChatMenuButton] = [
        TelegramBadRequest(method=SetChatMenuButton(chat_id=42), message="chat not found")
    ]
    bot = Bot("123456:TEST", session=telegram)

    with caplog.at_level(logging.WARNING):
        await set_admin_menu_button(bot, 42, URL)

    assert "Could not set the admin's menu button" in caplog.text
