from collections.abc import AsyncIterator
from typing import Any

import aiohttp
import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import GetUpdates, SendMessage, TelegramMethod

from checklist_bot.presentation.telegram.health import (
    HEALTHY_FOR,
    HeardFromTelegram,
    PollingHealth,
    start_health_page,
)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def health(clock: Clock) -> PollingHealth:
    return PollingHealth(clock)


def test_healthy_only_while_telegram_answers_polls(clock: Clock, health: PollingHealth) -> None:
    assert not health.healthy  # started, but Telegram has not answered yet

    health.heard()
    clock.now += HEALTHY_FOR
    assert health.healthy

    clock.now += 1
    assert not health.healthy

    health.heard()
    assert health.healthy


async def answered(bot: Bot, method: TelegramMethod[Any]) -> Any:
    return []


async def unreachable(bot: Bot, method: TelegramMethod[Any]) -> Any:
    raise TelegramNetworkError(method=method, message="Request timeout error")


async def test_only_polls_telegram_answered_count(health: PollingHealth) -> None:
    heard = HeardFromTelegram(health)
    bot = Bot("123456:TEST")

    await heard(answered, bot, SendMessage(chat_id=1, text="hi"))
    assert not health.healthy  # sending works, but is not polling

    with pytest.raises(TelegramNetworkError):
        await heard(unreachable, bot, GetUpdates(timeout=30))
    assert not health.healthy

    await heard(answered, bot, GetUpdates(timeout=30))
    assert health.healthy


@pytest.fixture
async def page_url(health: PollingHealth) -> AsyncIterator[str]:
    runner = await start_health_page(health, 0)  # any free port
    try:
        [(host, port)] = runner.addresses
        assert host == "127.0.0.1"  # never reachable from outside the server
        yield f"http://127.0.0.1:{port}"
    finally:
        await runner.cleanup()


async def test_the_page_answers_200_only_while_healthy(
    page_url: str, health: PollingHealth
) -> None:
    async with aiohttp.ClientSession() as http:
        async with http.get(f"{page_url}/health") as response:
            assert response.status == 503

        health.heard()
        async with http.get(f"{page_url}/health") as response:
            assert response.status == 200
            assert await response.text() == "ok\n"

        async with http.get(f"{page_url}/") as response:
            assert response.status == 404
