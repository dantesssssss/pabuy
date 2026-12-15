"""Typed application settings, read from environment variables and a local ``.env`` file.

Environment variables take precedence over ``.env``. The ``.env`` path is relative to the
current working directory, so run the bot and Alembic from the project root.
"""

from enum import StrEnum
from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

type LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class Environment(StrEnum):
    DEVELOPMENT = "development"
    PRODUCTION = "production"


class DatabaseSettings(BaseSettings):
    """Settings needed to reach the database.

    Separate from :class:`Settings` so that tooling such as Alembic can run without a bot token.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "sqlite+aiosqlite:///./checklist_bot.db"


class Settings(DatabaseSettings):
    """All settings the running bot needs."""

    bot_token: SecretStr
    log_level: LogLevel = "INFO"
    environment: Environment = Environment.DEVELOPMENT

    @field_validator("bot_token")
    @classmethod
    def _check_token_format(cls, value: SecretStr) -> SecretStr:
        """The shape aiogram requires, checked here so it fails as a configuration error."""
        token = value.get_secret_value()
        bot_id, colon, secret = token.partition(":")
        if not (colon and bot_id.isdigit() and secret) or any(c.isspace() for c in token):
            msg = "must look like 123456789:AAE..., the token @BotFather gave you"
            raise ValueError(msg)
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _uppercase_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value


@lru_cache
def get_settings() -> Settings:
    """Load settings once per process."""
    return Settings()
