"""Normalisation shared by user-entered names and titles."""


def normalize_text(text: str) -> str:
    """Collapse all whitespace, including newlines, into single spaces and trim the ends."""
    return " ".join(text.split())
