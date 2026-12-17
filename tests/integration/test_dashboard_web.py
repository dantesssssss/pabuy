"""The admin dashboard over HTTP: the real aiohttp app on a local port, real SQLite."""

import json
import logging
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from aiogram import Bot
from aiogram.methods import SendMessage
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot_harness import RecordingSession
from checklist_bot.application.read_models import ModelUsage
from checklist_bot.domain.entities import (
    Checklist,
    DealRun,
    ListItem,
    ListMember,
    ThankYouPhrase,
    User,
)
from checklist_bot.domain.enums import ListType, PhraseStatus
from checklist_bot.infrastructure.persistence.repositories.checklist_repository import (
    SqlAlchemyChecklistRepository,
    SqlAlchemyItemRepository,
)
from checklist_bot.infrastructure.persistence.repositories.deal_repository import (
    SqlAlchemyDealRepository,
)
from checklist_bot.infrastructure.persistence.repositories.thank_you_phrase_repository import (
    SqlAlchemyThankYouPhraseRepository,
)
from checklist_bot.infrastructure.persistence.repositories.user_repository import (
    SqlAlchemyUserRepository,
)
from checklist_bot.presentation.telegram.health import PollingHealth
from checklist_bot.presentation.web.dashboard import (
    SIGN_IN_AGAIN,
    BotProcess,
    Deployed,
    create_dashboard_app,
    read_deployed,
)
from checklist_bot.presentation.web.problems import RecentProblems
from telegram_init_data import signed_init_data

type SessionFactory = async_sessionmaker[AsyncSession]

TOKEN = "123456:TEST-token"
ADMIN = 42
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def process(**changes: Any) -> BotProcess:
    defaults: dict[str, Any] = {
        "started_at": NOW - timedelta(hours=3),
        "polling": PollingHealth(),
        "problems": RecentProblems(),
        "deployed": None,
        "database_file": None,
    }
    return BotProcess(**(defaults | changes))


def client(
    session_factory: SessionFactory,
    bot: BotProcess | None = None,
    telegram: RecordingSession | None = None,
) -> TestClient[web.Request, web.Application]:
    app = create_dashboard_app(
        session_factory=session_factory,
        bot=Bot(TOKEN, session=telegram or RecordingSession()),
        admin_telegram_id=ADMIN,
        process=bot or process(),
        clock=lambda: NOW,
    )
    return TestClient(TestServer(app))


def signed_in(user_id: int) -> dict[str, str]:
    init_data = signed_init_data(TOKEN, user_id=user_id, opened=NOW - timedelta(minutes=1))
    return {"Authorization": f"tma {init_data}"}


async def test_the_page_loads_for_anyone_and_holds_no_data(
    session_factory: SessionFactory,
) -> None:
    async with client(session_factory) as http:
        page = await http.get("/")
        script = await http.get("/dashboard.js")
        style = await http.get("/dashboard.css")

        assert page.status == 200
        assert "telegram-web-app.js" in await page.text()
        assert "script-src 'self' https://telegram.org" in page.headers["Content-Security-Policy"]
        assert page.headers["Cache-Control"] == "no-store"
        assert page.headers["X-Content-Type-Options"] == "nosniff"
        assert script.status == 200
        assert "javascript" in script.headers["Content-Type"]
        assert style.status == 200
        assert (await http.get("/static/../auth.py")).status == 404


async def test_the_overview_needs_init_data_telegram_signed_for_this_bot(
    session_factory: SessionFactory,
) -> None:
    another_bot = signed_init_data("654321:OTHER-bot", user_id=ADMIN, opened=NOW)
    stale = signed_init_data(TOKEN, user_id=ADMIN, opened=NOW - timedelta(hours=2))
    async with client(session_factory) as http:
        for headers in (
            {},
            {"Authorization": f"tma {another_bot}"},
            {"Authorization": f"tma {stale}"},
        ):
            response = await http.get("/api/overview", headers=headers)

            assert response.status == 401
            assert await response.json() == {"error": SIGN_IN_AGAIN}
            assert response.headers["Cache-Control"] == "no-store"


async def test_only_the_admin_gets_the_overview(session_factory: SessionFactory) -> None:
    async with client(session_factory) as http:
        response = await http.get("/api/overview", headers=signed_in(43))

        assert response.status == 403
        assert await response.json() == {"error": "This is for the bot's admin only."}
        assert (await http.post("/api/overview", headers=signed_in(ADMIN))).status == 405


async def test_the_admin_gets_totals_and_health_but_nothing_people_wrote(
    session_factory: SessionFactory, tmp_path: Path
) -> None:
    async with session_factory() as session, session.begin():
        anna = User.register(telegram_id=7, first_name="Zofia", username="zofia", now=NOW)
        await SqlAlchemyUserRepository(session).add(anna)
        groceries = Checklist.create(
            name="Zwiebelkuchen party", list_type=ListType.SHOPPING, owner_id=anna.id, now=NOW
        )
        await SqlAlchemyChecklistRepository(session).add(
            groceries, ListMember.owner(list_id=groceries.id, user_id=anna.id, now=NOW)
        )
        await SqlAlchemyItemRepository(session).add_many(
            [ListItem.create(list_id=groceries.id, title="Quittengelee", position=1, now=NOW)]
        )
    database = tmp_path / "bot.db"
    database.write_bytes(b"\0" * 2**20)
    polling = PollingHealth()
    polling.heard()
    problems = RecentProblems()
    logger = logging.getLogger("test_dashboard_web")
    logger.addHandler(problems)
    try:
        logger.warning("Could not notify user %d", 7)
    finally:
        logger.removeHandler(problems)
    bot = process(
        polling=polling,
        problems=problems,
        deployed=Deployed(commit="abc1234", subject="feat(bot): x", deployed_at=NOW),
        database_file=database,
    )

    async with client(session_factory, bot) as http:
        response = await http.get("/api/overview", headers=signed_in(ADMIN))
        text = await response.text()

    assert response.status == 200
    body = json.loads(text)
    usage = body["usage"]
    assert (usage["users"], usage["lists"], usage["shopping_lists"], usage["open_items"]) == (
        1,
        1,
        1,
        1,
    )
    health = body["health"]
    assert health["telegram"] is True
    assert health["started_at"] == (NOW - timedelta(hours=3)).isoformat()
    assert health["version"] == {
        "commit": "abc1234",
        "subject": "feat(bot): x",
        "deployed_at": NOW.isoformat(),
    }
    assert health["database_mb"] == 1.0
    assert health["memory_peak_mb"] > 0
    assert [p["message"] for p in health["problems"]] == ["Could not notify user 7"]
    assert body["deals"]["on"] is False  # no Gemini key
    assert body["deals"]["keys"] == []
    for written in ("Zwiebelkuchen", "Quittengelee", "Zofia", "zofia"):
        assert written not in text


def test_the_deployed_version_is_read_from_what_update_sh_wrote(tmp_path: Path) -> None:
    deployed = tmp_path / "DEPLOYED"
    deployed.write_text("abc1234\t2026-12-17T12:00:00Z\tfeat(bot): add x\n", encoding="utf-8")

    assert read_deployed(deployed) == Deployed(
        commit="abc1234", subject="feat(bot): add x", deployed_at=NOW
    )
    assert read_deployed(tmp_path / "missing") is None
    deployed.write_text("abc1234\tyesterday\tfeat(bot): add x\n", encoding="utf-8")
    assert read_deployed(deployed) == Deployed(
        commit="abc1234", subject="feat(bot): add x", deployed_at=None
    )


async def test_the_admin_sees_deal_search_and_gemini_use_by_key_number(
    session_factory: SessionFactory,
) -> None:
    today = date(2026, 12, 17)
    async with session_factory() as session, session.begin():
        await SqlAlchemyDealRepository(session).add_run(
            DealRun.record(
                started_at=NOW - timedelta(hours=1),
                finished_at=NOW - timedelta(minutes=58),
                leaflets_imported=2,
                offers_imported=310,
                leaflets_deleted=1,
                leaflets_postponed=0,
                lists_matched=3,
                lists_postponed=0,
                lists_told=2,
                quota_exhausted=False,
                failures=["HEBE: gazetkowo answered HTTP 503"],
                quota_day=today,
                model_requests={1: 20},
                keys_used_up={},
            )
        )
    bot = process(
        gemini_keys=2,
        gemini_usage=lambda: ModelUsage(day=today, requests={2: 3}, used_up={}),
    )

    async with client(session_factory, bot) as http:
        response = await http.get("/api/overview", headers=signed_in(ADMIN))
        body = await response.json()

    deals = body["deals"]
    assert (deals["on"], deals["overdue"], deals["quota_day"]) == (True, False, "2026-12-17")
    assert deals["keys"] == [
        {"number": 1, "job_requests": 20, "bot_requests": 0, "used_up_at": None},
        {"number": 2, "job_requests": 0, "bot_requests": 3, "used_up_at": None},
    ]
    [run] = deals["runs"]
    assert run["started_at"] == (NOW - timedelta(hours=1)).isoformat()
    assert (run["seconds"], run["offers_imported"], run["lists_told"]) == (120, 310, 2)
    assert (run["failure_count"], run["failures"]) == (1, ["HEBE: gazetkowo answered HTTP 503"])
    assert [store["name"] for store in deals["stores"]] == [
        "Lidl",
        "Biedronka",
        "Auchan",
        "Rossmann",
        "Hebe",
    ]
    assert deals["muted_items"] == 0


async def suggested(session_factory: SessionFactory, text: str = "Gracias amigo") -> UUID:
    """Zofia (Telegram ID 7) suggested ``text``; it waits for the admin."""
    async with session_factory() as session, session.begin():
        zofia = User.register(telegram_id=7, first_name="Zofia", username=None, now=NOW)
        await SqlAlchemyUserRepository(session).add(zofia)
        phrase = ThankYouPhrase.suggest(text=text, by=zofia.id, now=NOW - timedelta(hours=5))
        await SqlAlchemyThankYouPhraseRepository(session).add(phrase)
    return phrase.id


async def status_of(session_factory: SessionFactory, phrase_id: UUID) -> PhraseStatus:
    async with session_factory() as session:
        phrase = await SqlAlchemyThankYouPhraseRepository(session).get(phrase_id)
    assert phrase is not None
    return phrase.status


def sent(telegram: RecordingSession) -> list[tuple[int | str | None, str]]:
    return [
        (method.chat_id, method.text)
        for method in telegram.requests
        if isinstance(method, SendMessage)
    ]


async def test_the_admin_sees_the_phrases_waiting_but_not_who_suggested_them(
    session_factory: SessionFactory,
) -> None:
    phrase_id = await suggested(session_factory, "Gracias amigo")

    async with client(session_factory) as http:
        response = await http.get("/api/overview", headers=signed_in(ADMIN))
        text = await response.text()

    assert json.loads(text)["phrases"] == {
        "waiting": 1,
        "oldest": [
            {
                "id": str(phrase_id),
                "text": "Gracias amigo",
                "suggested_at": (NOW - timedelta(hours=5)).isoformat(),
            }
        ],
    }
    assert "Zofia" not in text


@pytest.mark.parametrize(
    ("approve", "status", "told"),
    [
        (True, PhraseStatus.APPROVED, "💛 Your thank-you «Gracias amigo» was added"),
        (False, PhraseStatus.REJECTED, "Your thank-you «Gracias amigo» was not added."),
    ],
)
async def test_the_admin_decides_on_a_phrase_and_its_suggester_is_told(
    session_factory: SessionFactory,
    tmp_path: Path,
    approve: bool,
    status: PhraseStatus,
    told: str,
) -> None:
    phrase_id = await suggested(session_factory)
    telegram = RecordingSession(database=str(tmp_path / "test.db"))

    async with client(session_factory, telegram=telegram) as http:
        response = await http.post(
            f"/api/phrases/{phrase_id}", json={"approve": approve}, headers=signed_in(ADMIN)
        )
        body = await response.json()

    assert response.status == 200
    assert body == {"status": status.value, "waiting": 0}
    assert await status_of(session_factory, phrase_id) is status
    [(chat, text)] = sent(telegram)
    assert chat == 7
    assert text.startswith(told)
    assert telegram.calls_while_write_locked == []


async def test_a_phrase_decided_before_is_not_decided_again(
    session_factory: SessionFactory,
) -> None:
    """In Telegram, or with a second tap here: the suggester hears once."""
    phrase_id = await suggested(session_factory)
    telegram = RecordingSession()

    async with client(session_factory, telegram=telegram) as http:
        first = await http.post(
            f"/api/phrases/{phrase_id}", json={"approve": True}, headers=signed_in(ADMIN)
        )
        again = await http.post(
            f"/api/phrases/{phrase_id}", json={"approve": False}, headers=signed_in(ADMIN)
        )
        body = await again.json()

    assert (first.status, again.status) == (200, 409)
    assert body == {"error": "This suggestion was already added."}
    assert await status_of(session_factory, phrase_id) is PhraseStatus.APPROVED
    assert len(sent(telegram)) == 1


async def test_only_the_admin_decides_on_phrases(session_factory: SessionFactory) -> None:
    phrase_id = await suggested(session_factory)
    telegram = RecordingSession()
    unsigned = signed_init_data("654321:OTHER-bot", user_id=ADMIN, opened=NOW)

    async with client(session_factory, telegram=telegram) as http:
        url = f"/api/phrases/{phrase_id}"
        nobody = await http.post(url, json={"approve": True})
        forged = await http.post(
            url, json={"approve": True}, headers={"Authorization": f"tma {unsigned}"}
        )
        zofia = await http.post(url, json={"approve": True}, headers=signed_in(7))

    assert (nobody.status, forged.status, zofia.status) == (401, 401, 403)
    assert await status_of(session_factory, phrase_id) is PhraseStatus.PENDING
    assert sent(telegram) == []


@pytest.mark.parametrize(
    ("path", "body", "status"),
    [
        ("/api/phrases/not-a-uuid", {"approve": True}, 404),
        (f"/api/phrases/{UUID(int=1)}", {"approve": True}, 404),
        (None, {"approve": "yes"}, 400),
        (None, {}, 400),
        (None, [True], 400),
        (None, "approve", 400),
    ],
)
async def test_a_decision_the_dashboard_cannot_read_changes_nothing(
    session_factory: SessionFactory, path: str | None, body: object, status: int
) -> None:
    phrase_id = await suggested(session_factory)

    async with client(session_factory) as http:
        response = await http.post(
            path or f"/api/phrases/{phrase_id}", json=body, headers=signed_in(ADMIN)
        )

    assert response.status == status
    assert await status_of(session_factory, phrase_id) is PhraseStatus.PENDING


async def test_a_body_that_is_not_json_is_refused(session_factory: SessionFactory) -> None:
    phrase_id = await suggested(session_factory)

    async with client(session_factory) as http:
        response = await http.post(
            f"/api/phrases/{phrase_id}", data="approve=1", headers=signed_in(ADMIN)
        )

    assert response.status == 400
    assert await status_of(session_factory, phrase_id) is PhraseStatus.PENDING
