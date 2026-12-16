"""Enumerations shared across the domain.

Each value equals its member name, so the stored representation is the same whether a
persistence layer writes enum names or values.
"""

from enum import StrEnum


class ListType(StrEnum):
    TODO = "TODO"
    SHOPPING = "SHOPPING"


class MemberRole(StrEnum):
    """A user's role in a list. Only owners may delete a list or manage its members."""

    OWNER = "OWNER"
    EDITOR = "EDITOR"


class Store(StrEnum):
    """A chain whose leaflets deal search reads."""

    LIDL = "LIDL"
    BIEDRONKA = "BIEDRONKA"
    AUCHAN = "AUCHAN"
    ROSSMANN = "ROSSMANN"
    HEBE = "HEBE"


class PhraseStatus(StrEnum):
    """Where a suggested thank-you phrase stands: waiting for the admin, or decided."""

    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


__all__ = ["ListType", "MemberRole", "PhraseStatus", "Store"]
