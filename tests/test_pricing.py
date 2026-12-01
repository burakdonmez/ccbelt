from __future__ import annotations

import pytest

from ccbelt.pricing import bucket_cost, bucket_key, by_model, merge_usage, price_for, total_cost

M = 1_000_000


class TestPricing:
    def test_each_token_type_has_its_own_rate(self) -> None:
        key = bucket_key("claude-opus-5-5", False, False)
        assert bucket_cost(key, [M, 0, 0, 0, 0]) == pytest.approx(4.00)  # input
        assert bucket_cost(key, [0, M, 0, 0, 0]) == pytest.approx(5.00)  # 5m write = 1.25x
        assert bucket_cost(key, [0, 0, M, 0, 0]) == pytest.approx(8.00)  # 1h write = 2x
        assert bucket_cost(key, [0, 0, 0, M, 0]) == pytest.approx(0.20)  # listed cache-read price
        assert bucket_cost(key, [0, 0, 0, 0, M]) == pytest.approx(20.00)  # output

    def test_cache_reads_default_to_a_tenth_of_input(self) -> None:
        assert bucket_cost(bucket_key("claude-opus-5", False, False), [0, 0, 0, M, 0]) == pytest.approx(0.50)

    def test_fast_mode_doubles_the_price(self) -> None:
        assert bucket_cost(bucket_key("claude-opus-5-5", True, False), [0, 0, 0, 0, M]) == pytest.approx(40.00)

    def test_haiku_long_prompt_tier(self) -> None:
        short = bucket_cost(bucket_key("claude-haiku-5-5", False, False), [M, 0, 0, 0, M])
        long = bucket_cost(bucket_key("claude-haiku-5-5", False, True), [M, 0, 0, 0, M])
        assert short == pytest.approx(0.60)
        assert long == pytest.approx(3.00)

    def test_long_flag_is_ignored_for_models_without_a_long_tier(self) -> None:
        a = bucket_cost(bucket_key("claude-opus-5-5", False, True), [M, 0, 0, M, M])
        b = bucket_cost(bucket_key("claude-opus-5-5", False, False), [M, 0, 0, M, M])
        assert a == b

    def test_dated_model_ids_resolve(self) -> None:
        assert price_for("claude-opus-5-5-20260101") == price_for("claude-opus-5-5")

    def test_unknown_models_are_reported_not_guessed(self) -> None:
        cost = total_cost({bucket_key("claude-future-9", False, False): [10, 0, 0, 0, 5]})
        assert cost.usd == 0
        assert cost.unpriced_tokens == 15
        assert cost.partial

    def test_merge_and_group_by_model(self) -> None:
        a = {bucket_key("claude-opus-5-5", False, False): [1, 2, 3, 4, 5]}
        b = {bucket_key("claude-opus-5-5", True, False): [1, 1, 1, 1, 1]}
        merged = merge_usage(a, b, a)
        assert len(merged) == 2
        assert by_model(merged)["claude-opus-5-5"] == [3, 5, 7, 9, 11]
