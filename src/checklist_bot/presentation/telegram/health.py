"""A health page for the server's monitoring: whether the bot hears from Telegram.

Azure's Application Health extension (version 1.0, binary health states) asks
``http://localhost:<port>/health`` every few seconds and shows the VM as unhealthy unless
the answer is 200. Version 2.0 would want a JSON body instead. The page answers 200 while
long polling gets answers from Telegram, and 503 once the last one is older than
``HEALTHY_FOR``: Telegram out of reach, or a revoked token, while the process still runs. A
stuck event loop answers nothing, which counts as unhealthy too. The page listens on
127.0.0.1 only and says nothing but its verdict.
"""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from aiogram.client.session.middlewares.base import (
    BaseRequestMiddleware,
    NextRequestMiddlewareType,
)
from aiogram.methods import GetUpdates, TelegramMethod
from aiogram.methods.base import Response, TelegramType
from aiohttp import web

if TYPE_CHECKING:
    from aiogram import Bot

HEALTH_HOST = "127.0.0.1"
# aiogram's long polls wait up to 30 seconds for updates: four of them.
HEALTHY_FOR = 120.0


class PollingHealth:
    """When long polling last got an answer from Telegram."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._heard_at: float | None = None

    def heard(self) -> None:
        self._heard_at = self._clock()

    @property
    def healthy(self) -> bool:
        """Telegram answered a poll within ``HEALTHY_FOR``; not before the first answer."""
        return self._heard_at is not None and self._clock() - self._heard_at <= HEALTHY_FOR


class HeardFromTelegram(BaseRequestMiddleware):
    """Records every poll Telegram answered. A failed request raises before it is recorded."""

    def __init__(self, health: PollingHealth) -> None:
        self._health = health

    async def __call__(
        self,
        make_request: NextRequestMiddlewareType[TelegramType],
        bot: "Bot",
        method: TelegramMethod[TelegramType],
    ) -> Response[TelegramType]:
        response = await make_request(bot, method)
        if isinstance(method, GetUpdates):
            self._health.heard()
        return response


async def start_health_page(health: PollingHealth, port: int) -> web.AppRunner:
    """Serve ``/health`` on 127.0.0.1 at ``port``; clean the returned runner up to stop.

    Raises ``OSError`` when the port cannot be used.
    """

    async def page(request: web.Request) -> web.Response:
        if health.healthy:
            return web.Response(text="ok\n")
        return web.Response(status=503, text="no answer from Telegram\n")

    app = web.Application()
    app.router.add_get("/health", page)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, HEALTH_HOST, port).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner
