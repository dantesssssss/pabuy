"""aiogram middlewares: the per-update composition point.

A middleware opens a database session, builds the application services for that update
and passes them to handlers as keyword arguments. See docs/ARCHITECTURE.md.
"""
