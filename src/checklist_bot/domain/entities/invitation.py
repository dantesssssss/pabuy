"""Invitation: a single-use, expiring link that makes whoever accepts it an editor."""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Self
from uuid import UUID, uuid4

from checklist_bot.domain.exceptions import InvalidInvitationError

INVITATION_LIFETIME = timedelta(hours=24)


def hash_token(token: str) -> str:
    """The stored form of a token. Only the hash is kept, so a leaked database cannot be
    used to join lists; the token itself exists only in the link."""
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(slots=True, kw_only=True)
class Invitation:
    id: UUID
    list_id: UUID
    token_hash: str
    created_by: UUID
    created_at: datetime
    expires_at: datetime
    accepted_at: datetime | None = None
    accepted_by: UUID | None = None

    @classmethod
    def create(cls, *, list_id: UUID, created_by: UUID, now: datetime) -> tuple[Self, str]:
        """Return a new invitation and its token, for the deep link.

        ``token_urlsafe(32)`` gives 43 characters from ``A-Z a-z 0-9 _ -``, which is what a
        Telegram ``/start`` payload allows (at most 64 characters).
        """
        token = secrets.token_urlsafe(32)
        invitation = cls(
            id=uuid4(),
            list_id=list_id,
            token_hash=hash_token(token),
            created_by=created_by,
            created_at=now,
            expires_at=now + INVITATION_LIFETIME,
        )
        return invitation, token

    def ensure_usable(self, now: datetime) -> None:
        if self.accepted_at is not None:
            raise InvalidInvitationError(
                "This invitation has already been used. Ask for a new one."
            )
        if now >= self.expires_at:
            raise InvalidInvitationError("This invitation has expired. Ask for a new one.")

    def accept(self, *, by: UUID, now: datetime) -> None:
        self.ensure_usable(now)
        self.accepted_at = now
        self.accepted_by = by
