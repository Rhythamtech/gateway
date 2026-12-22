from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal
from typing import Any

MICROCREDITS = 1_000_000
MAX_AMOUNT = 9_000_000_000_000_000_000


def to_microcredits(value: Decimal) -> int:
    scaled = value * MICROCREDITS
    if not value.is_finite() or scaled != scaled.to_integral_value():
        raise ValueError("Credits support at most six decimal places")
    amount = int(scaled)
    if not 0 < amount <= MAX_AMOUNT:
        raise ValueError("Credits must be positive and within the supported range")
    return amount


def format_credits(amount: int) -> str:
    return format(Decimal(amount) / MICROCREDITS, ".6f")


def calculate_credit_charge(tokens: int, rate: int, *, reserve: bool = False) -> int:
    if tokens < 0 or rate <= 0:
        raise ValueError("Tokens must be nonnegative and the rate must be positive")
    rounding = ROUND_CEILING if reserve else ROUND_HALF_EVEN
    amount = int(
        (Decimal(tokens) * MICROCREDITS * MICROCREDITS / rate).to_integral_value(
            rounding=rounding
        )
    )
    if amount > MAX_AMOUNT:
        raise ValueError("Calculated charge exceeds the supported range")
    return amount


def provider_token_usage(raw: dict[str, Any], protocol: str) -> tuple[int, int] | None:
    def token_count(key: str, default=None):
        value = raw.get(key, default)
        return value if type(value) is int and 0 <= value <= 10_000_000 else None

    if protocol == "anthropic":
        components = [
            token_count("input_tokens"),
            token_count("cache_read_input_tokens", 0),
            token_count("cache_creation_input_tokens", 0),
        ]
        output = token_count("output_tokens")
        if any(value is None for value in components) or output is None:
            return None
        input_tokens = sum(components)
        if input_tokens > 10_000_000:
            return None
        return input_tokens, output
    if protocol == "responses":
        prompt = token_count("input_tokens")
        output = token_count("output_tokens")
    else:
        prompt = token_count("prompt_tokens")
        output = token_count("completion_tokens")
    if prompt is None or output is None:
        return None
    return prompt, output


def error_token_usage(data: Any, protocol: str) -> tuple[int, int] | None:
    """Use explicit token counts only. An error code or missing count is inconclusive."""
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return None
    tokens = provider_token_usage(usage, protocol)
    if tokens is not None and "total_tokens" in usage:
        total = usage["total_tokens"]
        if type(total) is not int or total != sum(tokens):
            return None
    return tokens
