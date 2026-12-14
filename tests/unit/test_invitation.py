import re
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from checklist_bot.domain.entities import Invitation
from checklist_bot.domain.entities.invitation import INVITATION_LIFETIME, hash_token
from checklist_bot.domain.exceptions import InvalidInvitationError

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def new_invitation() -> tuple[Invitation, str]:
    return Invitation.create(list_id=uuid4(), created_by=uuid4(), now=NOW)


def test_token_fits_a_telegram_start_payload_and_only_its_hash_is_kept() -> None:
    invitation, token = new_invitation()

    assert re.fullmatch(r"[A-Za-z0-9_-]{1,64}", token)
    assert token not in repr(invitation)
    assert invitation.token_hash == hash_token(token)


def test_tokens_are_not_reused() -> None:
    assert len({new_invitation()[1] for _ in range(100)}) == 100


def test_invitation_expires_after_its_lifetime() -> None:
    invitation, _ = new_invitation()

    invitation.ensure_usable(NOW + INVITATION_LIFETIME - INVITATION_LIFETIME / 1000)
    with pytest.raises(InvalidInvitationError, match="expired"):
        invitation.ensure_usable(NOW + INVITATION_LIFETIME)


def test_invitation_admits_one_person() -> None:
    invitation, _ = new_invitation()
    first, second = uuid4(), uuid4()

    invitation.accept(by=first, now=NOW)

    assert (invitation.accepted_by, invitation.accepted_at) == (first, NOW)
    with pytest.raises(InvalidInvitationError, match="already been used"):
        invitation.accept(by=second, now=NOW)
