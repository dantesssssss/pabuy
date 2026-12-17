"""The admin dashboard: a Telegram Mini App the bot serves on 127.0.0.1.

A web server in front (Caddy on the server, docs/DEPLOYMENT.md §3) gives it the https://
address Telegram requires. The page holds no data: it asks ``/api/overview``, sending the
init data Telegram signed (``auth.py``), and only the admin gets an answer. It shows counts,
deal search and Gemini use, and the bot's health, never what people wrote in lists, besides
the thank-you phrases waiting for the admin, which ``POST /api/phrases/{id}`` decides on.
One database session per request, as ``DatabaseMiddleware`` opens one per update.
"""

import asyncio
import dataclasses
import json
import resource
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from aiogram import Bot
from aiohttp import web
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.application.read_models import DealSearchView, ModelUsage, PhraseQueue
from checklist_bot.application.services.dashboard_service import DashboardService
from checklist_bot.application.services.thanks_service import ThanksService
from checklist_bot.application.services.user_service import UserService
from checklist_bot.domain.exceptions import (
    NotAdminError,
    PhraseAlreadyDecidedError,
    PhraseNotFoundError,
)
from checklist_bot.infrastructure.persistence.repositories.checklist_repository import (
    SqlAlchemyChecklistRepository,
)
from checklist_bot.infrastructure.persistence.repositories.dashboard_repository import (
    SqlAlchemyDashboardRepository,
)
from checklist_bot.infrastructure.persistence.repositories.thank_you_phrase_repository import (
    SqlAlchemyThankYouPhraseRepository,
)
from checklist_bot.infrastructure.persistence.repositories.user_repository import (
    SqlAlchemyUserRepository,
)
from checklist_bot.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from checklist_bot.presentation.telegram.health import PollingHealth
from checklist_bot.presentation.telegram.messaging import notify
from checklist_bot.presentation.telegram.texts import STORE_NAMES, decided_text
from checklist_bot.presentation.web.auth import signed_in_user
from checklist_bot.presentation.web.problems import RecentProblems

DASHBOARD_HOST = "127.0.0.1"
STATIC = Path(__file__).with_name("static")
FILES = {"/": "index.html", "/dashboard.js": "dashboard.js", "/dashboard.css": "dashboard.css"}
# Scripts from this server and Telegram's telegram-web-app.js only; no inline code.
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self' https://telegram.org; style-src 'self'; "
    "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'"
)
SIGN_IN_AGAIN = "Close the dashboard and open it again from the bot."
CHOOSE = "Choose ✅ Add or ❌ Reject."

type Clock = Callable[[], datetime]


@dataclass(frozen=True, slots=True)
class Deployed:
    """The version running, as ``deploy/update.sh`` wrote it in the ``DEPLOYED`` file."""

    commit: str
    subject: str
    deployed_at: datetime | None


def read_deployed(path: Path) -> Deployed | None:
    """``<commit>\\t<deployed at, ISO 8601>\\t<subject>``; None without the file (a computer
    the bot was not deployed to). Blocking: call it in a thread."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    commit, _, rest = text.strip().partition("\t")
    when, _, subject = rest.partition("\t")
    if not commit:
        return None
    try:
        deployed_at: datetime | None = datetime.fromisoformat(when)
    except ValueError:
        deployed_at = None
    return Deployed(commit=commit[:12], subject=subject[:200], deployed_at=deployed_at)


@dataclass(frozen=True, slots=True, kw_only=True)
class BotProcess:
    """What the dashboard tells about the running bot, beyond the database."""

    started_at: datetime
    polling: PollingHealth
    problems: RecentProblems
    deployed: Deployed | None
    database_file: Path | None
    gemini_keys: int = 0
    # The bot's own requests to Gemini (matching when members open Deals); None: no count.
    gemini_usage: Callable[[], ModelUsage | None] = lambda: None


def create_dashboard_app(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    bot: Bot,
    admin_telegram_id: int,
    process: BotProcess,
    clock: Clock = lambda: datetime.now(UTC),
) -> web.Application:
    """``bot`` tells suggesters what the admin decided; its token checks the sign-in."""
    bot_token = bot.token

    async def overview(request: web.Request) -> web.Response:
        signed_in = signed_in_user(
            request.headers.get("Authorization"), bot_token=bot_token, now=clock()
        )
        if signed_in is None:
            return _error(401, SIGN_IN_AGAIN)
        telegram_id = signed_in.id
        async with session_factory() as session:
            service = DashboardService(
                SqlAlchemyDashboardRepository(session),
                admin_telegram_id=admin_telegram_id,
                clock=clock,
            )
            try:
                usage = await service.usage(telegram_id=telegram_id)
                deals = await service.deal_search(
                    telegram_id=telegram_id,
                    api_keys=process.gemini_keys,
                    bot_usage=process.gemini_usage(),
                )
                phrases = await service.phrase_queue(telegram_id=telegram_id)
            except NotAdminError as error:
                return _error(403, str(error))
        return web.json_response(
            {
                "usage": dataclasses.asdict(usage),
                "deals": _deal_search(deals),
                "phrases": _phrase_queue(phrases),
                "health": await _health(process),
            },
            dumps=_dumps,
        )

    async def decide_phrase(request: web.Request) -> web.Response:
        """``{"approve": true}`` adds the suggested phrase, ``false`` rejects it; the
        suggester is told, as when the admin decides in Telegram."""
        signed_in = signed_in_user(
            request.headers.get("Authorization"), bot_token=bot_token, now=clock()
        )
        if signed_in is None:
            return _error(401, SIGN_IN_AGAIN)
        async with session_factory() as session:
            try:
                DashboardService(
                    SqlAlchemyDashboardRepository(session), admin_telegram_id=admin_telegram_id
                ).require_admin(signed_in.id)
            except NotAdminError as error:
                return _error(403, str(error))
            try:
                phrase_id = UUID(request.match_info["phrase_id"])
            except ValueError:
                return _error(404, PhraseNotFoundError.default_message)
            approve = await _approve(request)
            if approve is None:
                return _error(400, CHOOSE)
            users = SqlAlchemyUserRepository(session)
            uow = SqlAlchemyUnitOfWork(session)
            # As UserMiddleware does for every update: the admin, as Telegram signed them.
            actor = await UserService(users, uow, clock).ensure_registered(
                telegram_id=signed_in.id,
                first_name=signed_in.first_name,
                username=signed_in.username,
            )
            thanks = ThanksService(
                SqlAlchemyChecklistRepository(session),
                users,
                SqlAlchemyThankYouPhraseRepository(session),
                uow,
                admin_telegram_id=admin_telegram_id,
                clock=clock,
            )
            try:
                decision = await thanks.decide(actor=actor, phrase_id=phrase_id, approve=approve)
            except PhraseNotFoundError as error:
                return _error(404, str(error))
            except PhraseAlreadyDecidedError as error:
                return _error(409, str(error))
        # Committed and the session closed: Telegram is never called inside a transaction.
        await notify(bot, [decision.suggester], decided_text(decision.phrase))
        return web.json_response(
            {"status": decision.phrase.status.value, "waiting": decision.pending}
        )

    app = web.Application(middlewares=[_security_headers])
    for route, name in FILES.items():
        app.router.add_get(route, _file(STATIC / name))
    app.router.add_get("/api/overview", overview)
    app.router.add_post("/api/phrases/{phrase_id}", decide_phrase)
    return app


async def start_dashboard(app: web.Application, port: int) -> web.AppRunner:
    """Serve ``app`` on 127.0.0.1 at ``port``; clean the returned runner up to stop.

    Raises ``OSError`` when the port cannot be used.
    """
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, DASHBOARD_HOST, port).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner


async def _approve(request: web.Request) -> bool | None:
    """The body's ``approve``: True or False, or None if it is not one of them."""
    try:
        body = await request.json()
    except ValueError:
        return None
    approve = body.get("approve") if isinstance(body, dict) else None
    return approve if isinstance(approve, bool) else None


def _phrase_queue(queue: PhraseQueue) -> dict[str, Any]:
    return {
        "waiting": queue.waiting,
        "oldest": [
            {"id": str(phrase.id), "text": phrase.text, "suggested_at": phrase.created_at}
            for phrase in queue.oldest
        ],
    }


def _deal_search(view: DealSearchView) -> dict[str, Any]:
    return {
        "on": view.on,
        "overdue": view.overdue,
        "runs": [
            {
                "started_at": run.started_at,
                "seconds": round((run.finished_at - run.started_at).total_seconds()),
                "leaflets_imported": run.leaflets_imported,
                "offers_imported": run.offers_imported,
                "leaflets_deleted": run.leaflets_deleted,
                "leaflets_postponed": run.leaflets_postponed,
                "lists_matched": run.lists_matched,
                "lists_postponed": run.lists_postponed,
                "lists_told": run.lists_told,
                "quota_exhausted": run.quota_exhausted,
                "failure_count": run.failure_count,
                "failures": run.failures,
            }
            for run in view.runs
        ],
        "stores": [
            {
                "name": STORE_NAMES[store.store],
                "leaflets": store.leaflets,
                "offers": store.offers,
                "lists": store.lists,
            }
            for store in view.stores
        ],
        "muted_items": view.muted_items,
        "quota_day": view.quota_day.isoformat(),
        "keys": [dataclasses.asdict(key) for key in view.keys],
    }


async def _health(process: BotProcess) -> dict[str, Any]:
    deployed = process.deployed
    return {
        "telegram": process.polling.healthy,
        "started_at": process.started_at,
        "version": None if deployed is None else dataclasses.asdict(deployed),
        "memory_peak_mb": _peak_memory_mb(),
        "database_mb": None
        if process.database_file is None
        else await asyncio.to_thread(_size_mb, process.database_file),
        "problems": [dataclasses.asdict(problem) for problem in process.problems.recent()],
    }


def _peak_memory_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Kilobytes on Linux, bytes on macOS.
    return round(peak / (2**20 if sys.platform == "darwin" else 2**10), 1)


def _size_mb(database: Path) -> float | None:
    """The database file with its write-ahead log; None if it cannot be read."""
    total = 0
    for path in (database, database.with_name(f"{database.name}-wal")):
        try:
            total += path.stat().st_size
        except FileNotFoundError:
            continue
        except OSError:
            return None
    return round(total / 2**20, 1)


def _file(path: Path) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
    async def serve(request: web.Request) -> web.StreamResponse:
        return web.FileResponse(path)

    return serve


def _error(status: int, message: str) -> web.Response:
    return web.json_response({"error": message}, status=status)


def _dumps(value: Any) -> str:
    return json.dumps(value, default=_json_default)


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    msg = f"{type(value).__name__} is not JSON"
    raise TypeError(msg)


@web.middleware
async def _security_headers(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
) -> web.StreamResponse:
    response = await handler(request)
    response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    # Nothing to keep: the data changes, and a new deploy's page must load at once.
    response.headers["Cache-Control"] = "no-store"
    return response
