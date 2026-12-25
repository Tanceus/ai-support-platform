"""Published list prices in USD per million tokens. Costs built from them are estimates."""

from decimal import Decimal

from app.adapters.llm.base import Usage

PRICE_TABLE_VERSION = "2026-12"
# model: (input, cached input, output). Writing to the cache costs 1.25 times the input price.
PRICES = {
    "claude-opus-5-6": ("4.00", "0.20", "20.00"),
    "claude-sonnet-5-6": ("2.00", "0.10", "10.00"),
}


def estimate_cost(model: str, usage: Usage) -> Decimal | None:
    """None when there is no price, so an unknown cost is never shown as zero."""
    if model not in PRICES:
        return None
    fresh, cached, output = (Decimal(p) for p in PRICES[model])
    total = (
        usage.input_tokens * fresh
        + usage.cache_write_tokens * fresh * Decimal("1.25")
        + usage.cached_input_tokens * cached
        + usage.output_tokens * output
    )
    return total / 1_000_000
