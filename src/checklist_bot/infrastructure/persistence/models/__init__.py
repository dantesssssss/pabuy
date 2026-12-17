"""SQLAlchemy ORM models.

Import every model module here: Alembic reads ``Base.metadata`` from this package, and a model
that is never imported is invisible to ``alembic revision --autogenerate``.
"""

from checklist_bot.infrastructure.persistence.models.base import Base
from checklist_bot.infrastructure.persistence.models.checklist import (
    ChecklistModel,
    ListItemModel,
    ListMemberModel,
)
from checklist_bot.infrastructure.persistence.models.deals import (
    DealRunModel,
    ItemDealModel,
    ItemSearchWordsModel,
    LeafletModel,
    ListDealStoreModel,
    MutedDealItemModel,
    OfferModel,
)
from checklist_bot.infrastructure.persistence.models.invitation import InvitationModel
from checklist_bot.infrastructure.persistence.models.thanks import ThankYouPhraseModel
from checklist_bot.infrastructure.persistence.models.user import UserModel

__all__ = [
    "Base",
    "ChecklistModel",
    "DealRunModel",
    "InvitationModel",
    "ItemDealModel",
    "ItemSearchWordsModel",
    "LeafletModel",
    "ListDealStoreModel",
    "ListItemModel",
    "ListMemberModel",
    "MutedDealItemModel",
    "OfferModel",
    "ThankYouPhraseModel",
    "UserModel",
]
