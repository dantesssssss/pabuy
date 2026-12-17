"""Domain exceptions.

Messages are written for the end user: the presentation layer shows ``str(error)`` as-is.
"""


class DomainError(Exception):
    """Base class for business rule violations.

    The presentation layer catches ``DomainError`` and shows its message to the user;
    anything else is an unexpected failure and is logged.
    """

    default_message = "That is not possible."

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.default_message)


class InvalidListNameError(DomainError):
    default_message = "That list name is not valid."


class InvalidItemTitleError(DomainError):
    default_message = "That item is not valid."


class ListNotFoundError(DomainError):
    """Raised both for missing lists and for lists the user is not a member of."""

    default_message = "This list no longer exists, or you are not a member of it."


class ItemNotFoundError(DomainError):
    """Raised both for missing items and for items in lists the user is not a member of."""

    default_message = "This item no longer exists."


class PermissionDeniedError(DomainError):
    default_message = "You are not allowed to do that."


class ListFullError(DomainError):
    default_message = "This list is full."


class TooManyListsError(DomainError):
    default_message = "You have too many lists."


class TooManyMembersError(DomainError):
    default_message = "This list has too many members."


class InvalidInvitationError(DomainError):
    """Unknown, expired or used invitation. The token itself is never part of the message."""

    default_message = "This invitation link is not valid. Ask for a new one."


class MemberNotFoundError(DomainError):
    default_message = "They are no longer a member of this list."


class InvalidThanksMessageError(DomainError):
    default_message = "That message is not valid."


class ThanksOutOfDateError(DomainError):
    """A thank-you shown before the phrases changed, in a deploy."""

    default_message = "This thank-you is out of date: tap 🙏 Thank you again."


class InvalidPhraseError(DomainError):
    default_message = "That thank-you is not valid."


class TooManySuggestionsError(DomainError):
    default_message = "You have too many suggestions waiting."


class NotAdminError(DomainError):
    default_message = "This is for the bot's admin only."


class SuggestionsOffError(DomainError):
    default_message = "Suggesting thank-yous is not available on this bot."


class PhraseNotFoundError(DomainError):
    """Raised both for missing suggestions and to anyone but the admin."""

    default_message = "This suggestion no longer exists."


class PhraseAlreadyDecidedError(DomainError):
    default_message = "This suggestion was already decided."


class DealsNotAvailableError(DomainError):
    default_message = "Deal search is for shopping lists."


class DealSearchUnavailableError(DomainError):
    default_message = "Deal search isn't available right now."


class InvalidLeafletDataError(DomainError):
    """A leaflet or offer read from a store's leaflet that cannot be stored."""

    default_message = "This leaflet data is not valid."


__all__ = [
    "DealSearchUnavailableError",
    "DealsNotAvailableError",
    "DomainError",
    "InvalidInvitationError",
    "InvalidItemTitleError",
    "InvalidLeafletDataError",
    "InvalidListNameError",
    "InvalidPhraseError",
    "InvalidThanksMessageError",
    "ItemNotFoundError",
    "ListFullError",
    "ListNotFoundError",
    "MemberNotFoundError",
    "NotAdminError",
    "PermissionDeniedError",
    "PhraseAlreadyDecidedError",
    "PhraseNotFoundError",
    "SuggestionsOffError",
    "ThanksOutOfDateError",
    "TooManyListsError",
    "TooManyMembersError",
    "TooManySuggestionsError",
]
