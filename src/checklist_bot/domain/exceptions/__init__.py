"""Domain exceptions."""


class DomainError(Exception):
    """Base class for business rule violations.

    Specific errors (e.g. a missing list, an expired invitation, a forbidden action) subclass it.
    The presentation layer catches ``DomainError`` and turns it into a user-facing message;
    anything else is an unexpected failure and is logged.
    """


__all__ = ["DomainError"]
