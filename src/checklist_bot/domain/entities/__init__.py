"""Domain entities as plain dataclasses.

Implemented: User, Checklist, ListMember, ListItem, Invitation, Leaflet and Offer for deal
search, and ThankYouPhrase; see docs/DATABASE.md.
"""

from checklist_bot.domain.entities.checklist import (
    MAX_ACTIVE_ITEMS,
    MAX_LISTS_PER_USER,
    MAX_MEMBERS_PER_LIST,
    Checklist,
)
from checklist_bot.domain.entities.deal_run import DealRun
from checklist_bot.domain.entities.deals import Leaflet, Offer
from checklist_bot.domain.entities.invitation import Invitation
from checklist_bot.domain.entities.list_item import ListItem
from checklist_bot.domain.entities.list_member import ListMember
from checklist_bot.domain.entities.thank_you_phrase import ThankYouPhrase
from checklist_bot.domain.entities.user import User

__all__ = [
    "MAX_ACTIVE_ITEMS",
    "MAX_LISTS_PER_USER",
    "MAX_MEMBERS_PER_LIST",
    "Checklist",
    "DealRun",
    "Invitation",
    "Leaflet",
    "ListItem",
    "ListMember",
    "Offer",
    "ThankYouPhrase",
    "User",
]
