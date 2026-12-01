"""API-equivalent cost estimates from token usage.

Prices are Anthropic first-party API list prices per million tokens, as of 2026-11-03 (from the
Claude API reference bundled with Claude Code). On a Pro/Max subscription this is a proxy for how
much a session used, not money that was charged. Update the table when prices change; costs are
computed at display time, so no re-index is needed.

Rules: 5-minute cache writes cost 1.25x input, 1-hour writes 2x input; cache reads cost 0.1x input
unless a model lists its own price; fast mode costs 2x on the models that offer it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

PRICES_AS_OF = "2026-11-03"

CACHE_WRITE_5M_MULTIPLIER = 1.25
CACHE_WRITE_1H_MULTIPLIER = 2.0
CACHE_READ_MULTIPLIER = 0.1
FAST_MULTIPLIER = 2.0

# Usage bucket layout produced by the parser: [input, cache_write_5m, cache_write_1h, cache_read, output].
INPUT, CACHE_WRITE_5M, CACHE_WRITE_1H, CACHE_READ, OUTPUT = range(5)


@dataclass(frozen=True, slots=True)
class Price:
    input: float
    output: float
    cache_read: float | None = None
    # Higher rates for requests whose prompt exceeds `long_threshold` tokens (Haiku 5.5).
    long_input: float | None = None
    long_output: float | None = None
    long_threshold: int = 100_000


PRICES: dict[str, Price] = {
    "claude-fable-5-2": Price(8.00, 40.00, cache_read=0.20),
    "claude-mythos-5-2": Price(8.00, 40.00, cache_read=0.20),
    "claude-fable-5-1": Price(10.00, 50.00, cache_read=0.25),
    "claude-mythos-5-1": Price(10.00, 50.00, cache_read=0.25),
    "claude-fable-5": Price(10.00, 50.00, cache_read=1.00),
    "claude-mythos-5": Price(10.00, 50.00, cache_read=1.00),
    "claude-opus-5-5": Price(4.00, 20.00, cache_read=0.20),
    "claude-opus-5": Price(5.00, 25.00),
    "claude-opus-4-8": Price(5.00, 25.00),
    "claude-opus-4-7": Price(5.00, 25.00),
    "claude-opus-4-6": Price(5.00, 25.00),
    "claude-sonnet-5-5": Price(2.00, 10.00, cache_read=0.10),
    "claude-sonnet-5": Price(2.00, 10.00),
    "claude-sonnet-4-6": Price(3.00, 15.00),
    "claude-haiku-5-5": Price(0.10, 0.50, long_input=0.50, long_output=2.50),
    "claude-haiku-4-5": Price(1.00, 5.00),
}

_DATE_SUFFIX_RE = re.compile(r"-\d{8}$")


@dataclass(frozen=True, slots=True)
class Cost:
    usd: float
    # Tokens from models with no known price (they are left out of `usd`).
    unpriced_tokens: int

    @property
    def partial(self) -> bool:
        return self.unpriced_tokens > 0


def bucket_key(model: str, fast: bool, long_prompt: bool) -> str:
    return f"{model}|{int(fast)}|{int(long_prompt)}"


def split_key(key: str) -> tuple[str, bool, bool]:
    model, fast, long_prompt = [*key.split("|"), "0", "0"][:3]
    return model, fast == "1", long_prompt == "1"


def price_for(model: str) -> Price | None:
    return PRICES.get(model) or PRICES.get(_DATE_SUFFIX_RE.sub("", model))


def bucket_cost(key: str, tokens: Sequence[int]) -> float | None:
    model, fast, long_prompt = split_key(key)
    price = price_for(model)
    if price is None:
        return None
    use_long = long_prompt and price.long_input is not None
    input_rate = price.long_input if use_long and price.long_input is not None else price.input
    output_rate = price.long_output if use_long and price.long_output is not None else price.output
    if price.cache_read is not None and not use_long:
        read_rate = price.cache_read
    else:
        read_rate = input_rate * CACHE_READ_MULTIPLIER
    multiplier = FAST_MULTIPLIER if fast else 1.0
    per_million = (
        tokens[INPUT] * input_rate
        + tokens[CACHE_WRITE_5M] * input_rate * CACHE_WRITE_5M_MULTIPLIER
        + tokens[CACHE_WRITE_1H] * input_rate * CACHE_WRITE_1H_MULTIPLIER
        + tokens[CACHE_READ] * read_rate
        + tokens[OUTPUT] * output_rate
    )
    return per_million * multiplier / 1_000_000


def total_cost(*usages: Mapping[str, Sequence[int]]) -> Cost:
    usd = 0.0
    unpriced = 0
    for usage in usages:
        for key, tokens in usage.items():
            cost = bucket_cost(key, tokens)
            if cost is None:
                unpriced += sum(tokens)
            else:
                usd += cost
    return Cost(usd, unpriced)


def merge_usage(*usages: Mapping[str, Sequence[int]]) -> dict[str, list[int]]:
    merged: dict[str, list[int]] = {}
    for usage in usages:
        for key, tokens in usage.items():
            target = merged.setdefault(key, [0] * 5)
            for i, value in enumerate(tokens[:5]):
                target[i] += value
    return merged


def by_model(usage: Mapping[str, Sequence[int]]) -> dict[str, list[int]]:
    """Token buckets per model, ignoring the speed and prompt-size split."""
    grouped: dict[str, list[int]] = {}
    for key, tokens in usage.items():
        target = grouped.setdefault(split_key(key)[0], [0] * 5)
        for i, value in enumerate(tokens[:5]):
            target[i] += value
    return grouped
