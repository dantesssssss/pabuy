"""Typed application settings, read from environment variables and a local ``.env`` file.

Environment variables take precedence over ``.env``. The ``.env`` path is relative to the
current working directory, so run the bot and Alembic from the project root.
"""

from enum import StrEnum
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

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
    # Deal search (`checklist-bot deals`). GEMINI_API_KEY holds one key, or several separated
    # by commas, used in that order (`GeminiClient`). No key: deal search is off.
    gemini_api_keys: Annotated[tuple[SecretStr, ...], NoDecode] = Field(
        default=(), validation_alias="GEMINI_API_KEY"
    )
    gemini_model: str = Field(default="gemini-3.5-flash-lite", pattern=r"^[a-z0-9][a-z0-9.-]*$")
    # Spacing between requests, for the free tier's per-minute limit.
    gemini_min_interval_seconds: float = Field(default=4.0, ge=0, le=600)
    # The admin: a person's Telegram ID. The server's alerts go there (deploy/alert.sh), and
    # the bot asks them to approve the thank-you phrases users suggest. None: no suggestions.
    admin_telegram_id: int | None = Field(default=None, gt=0, validation_alias="ALERT_CHAT_ID")
    # Port of the bot's health page on 127.0.0.1, for the server's monitoring (Azure's
    # Application Health extension). None: no health page. A port the bot may not use (below
    # 1024, or taken) is logged at startup and the bot runs without the page.
    health_port: int | None = Field(default=None, ge=1, le=65535)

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

    @field_validator("gemini_api_keys", mode="before")
    @classmethod
    def _split_keys(cls, value: object) -> object:
        """``key1,key2`` in order, spaces and repeats dropped. ``GEMINI_API_KEY=`` in an env
        file turns deal search off rather than failing."""
        if isinstance(value, str):
            return tuple(dict.fromkeys(key.strip() for key in value.split(",") if key.strip()))
        return value

    @field_validator("admin_telegram_id", "health_port", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        """``ALERT_CHAT_ID=`` in an env file means no admin, as it means no alerts, and
        ``HEALTH_PORT=`` no health page."""
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("gemini_model", mode="before")
    @classmethod
    def _bare_model_name(cls, value: object) -> object:
        """Google's model list writes ``models/gemini-…``; the API path wants the bare name."""
        return value.strip().removeprefix("models/") if isinstance(value, str) else value

    @field_validator("log_level", mode="before")
    @classmethod
    def _uppercase_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value


@lru_cache
def get_settings() -> Settings:
    """Load settings once per process."""
    return Settings()
