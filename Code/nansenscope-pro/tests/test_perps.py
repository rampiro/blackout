"""Perps analysis tests."""

from __future__ import annotations

import pytest

from nansenscope.perps import (
    concentration_index,
    funding_carry_cost_annualised,
    liquidation_warnings,
    parse_positions,
    summarise_market,
)


RAW = [
    {"trader": "0xaaa", "asset": "BTC", "side": "long",  "size_usd": 1_000_000,
     "entry_price": 60000, "mark_price": 62000, "unrealized_pnl": 33333,
     "leverage": 5, "liquidation_price": 53000, "funding_rate": 0.0001},
    {"trader": "0xbbb", "asset": "BTC", "side": "short", "size_usd": 400_000,
     "entry_price": 61000, "mark_price": 62000, "unrealized_pnl": -6557,
     "leverage": 3, "liquidation_price": 68000, "funding_rate": 0.0001},
    {"trader": "0xccc", "asset": "ETH", "side": "long",  "size_usd": 200_000,
     "entry_price": 3000, "mark_price": 3100, "unrealized_pnl": 6667,
     "leverage": 2, "liquidation_price": 1800},
]


def test_parse_positions_returns_correct_count():
    positions = parse_positions(RAW)
    assert len(positions) == 3


def test_parse_positions_skips_malformed():
    malformed = [{"trader": "0x1"}]  # missing required fields
    positions = parse_positions(malformed)
    assert positions == []


def test_summarise_market_btc():
    positions = parse_positions(RAW)
    summary = summarise_market("BTC", positions)
    assert summary.asset == "BTC"
    assert summary.long_usd == 1_000_000
    assert summary.short_usd == 400_000
    assert abs(summary.long_short_ratio - 2.5) < 0.01
    assert summary.funding_rate == pytest.approx(0.0001)


def test_summarise_market_no_shorts_ratio_infinity():
    positions = parse_positions([RAW[0]])  # only longs
    summary = summarise_market("BTC", positions)
    assert summary.long_short_ratio == float("inf")


def test_liquidation_warnings_detects_near_liq():
    # 0xccc: mark=3100, liq=1800 → far away, no warning
    # 0xbbb: mark=62000, liq=68000 → proximity = (68000-62000)/62000 ≈ 9.7% < 15%
    positions = parse_positions(RAW)
    warnings = liquidation_warnings(positions)
    addresses_warned = {w["trader"] for w in warnings}
    assert "0xbbb" in addresses_warned


def test_concentration_index_single_trader_is_1():
    positions = parse_positions([RAW[0]])
    assert concentration_index(positions) == pytest.approx(1.0)


def test_concentration_index_two_equal_traders():
    two = [
        {**RAW[0], "trader": "0x1", "size_usd": 500_000},
        {**RAW[0], "trader": "0x2", "size_usd": 500_000},
    ]
    positions = parse_positions(two)
    conc = concentration_index(positions)
    assert abs(conc - 0.5) < 0.01


def test_funding_carry_annualised():
    # 0.0001 * 3 * 365 * 100 = 10.95%
    result = funding_carry_cost_annualised(0.0001)
    assert result == pytest.approx(10.95)


def test_funding_carry_none_input():
    assert funding_carry_cost_annualised(None) is None
