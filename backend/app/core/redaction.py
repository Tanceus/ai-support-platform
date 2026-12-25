"""Remove card numbers before storage, and mask personal data in records."""

import re
from typing import Any

_CARD = re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")
_EMAIL = re.compile(r"\b([\w.+-])[\w.+-]*@([\w-]+(?:\.[\w-]+)+)")
_PHONE = re.compile(r"(?<![\w-])\+?\d[\d ()-]{7,}\d(?![\w-])")


def _luhn(digits: str) -> bool:
    total = 0
    for i, c in enumerate(reversed(digits)):
        d = int(c) * (2 if i % 2 else 1)
        total += d - 9 if d > 9 else d
    return total % 10 == 0


def redact_cards(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        return "[card number removed]" if _luhn(re.sub(r"\D", "", match[0])) else match[0]

    return _CARD.sub(replace, text)


def mask_email(email: str) -> str:
    return _EMAIL.sub(r"\1***@\2", email)


def mask(value: Any, limit: int = 500) -> Any:
    """For audit and tool records: keep the shape, hide contact details, cap long text."""
    if isinstance(value, str):
        text = _PHONE.sub("[phone]", mask_email(redact_cards(value)))
        return text if len(text) <= limit else text[:limit] + "…"
    if isinstance(value, dict):
        return {k: mask(v, limit) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [mask(v, limit) for v in value[:20]]
    return value
