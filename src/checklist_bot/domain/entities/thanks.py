"""Rules for thanking another member: what a message of one's own may be."""

from checklist_bot.domain.exceptions import InvalidThanksMessageError

# Well under Telegram's 4096 characters, with room for who sent it and the list's name.
MAX_THANKS_MESSAGE_LENGTH = 1000


def thanks_message(text: str) -> str:
    """The message as it will be sent: trimmed, not empty, not too long."""
    message = text.strip()
    if not message:
        raise InvalidThanksMessageError("Write a few words, or /cancel.")
    if len(message) > MAX_THANKS_MESSAGE_LENGTH:
        raise InvalidThanksMessageError(
            f"That is {len(message)} characters; a message can have at most "
            f"{MAX_THANKS_MESSAGE_LENGTH}. Shorten it and send it again."
        )
    return message
