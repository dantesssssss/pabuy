"""aiogram routers, one module per feature (e.g. ``lists.py``, ``items.py``, ``invitations.py``).

Each module exposes ``create_router() -> Router``, which ``create_dispatcher()`` includes. Do not
use module-level routers: an aiogram router can be attached to only one parent.

Handlers parse Telegram input, call an application service and render the result.
They must not contain business rules or touch SQLAlchemy directly; see docs/ARCHITECTURE.md.
"""
