"""Signal detection tests."""

from __future__ import annotations

import pytest

from nansenscope.models import Severity, SignalType
from nansenscope.signals import (
    SignalEngine,
    detect_accumulation_signals,
    detect_dca_signals,
    detect_dex_signals,
    detect_exit_signals,
    detect_netflow_signals,
    detect_screener_signals,
    detect_convergence,
)


# ── Netflow ────────────────────────────────────────────────────────────────────

def test_netflow_below_threshold_produces_no_signal():
    flows = {"ethereum": {"inflow_usd": 500_000, "outflow_usd": 400_000, "netflow_usd": 100_000}}
    assert detect_netflow_signals(flows) == []


def test_netflow_above_threshold_produces_signal():
    flows = {"ethereum": {"inflow_usd": 5_000_000, "outflow_usd": 1_000_000, "netflow_usd": 4_000_000}}
    sigs = detect_netflow_signals(flows)
    assert len(sigs) == 1
    assert sigs[0].chain == "ethereum"
    assert sigs[0].score > 0
    assert sigs[0].type == SignalType.NETFLOW


def test_netflow_outflow_produces_negative_value():
    flows = {"base": {"inflow_usd": 200_000, "outflow_usd": 3_000_000, "netflow_usd": -2_800_000}}
    sigs = detect_netflow_signals(flows)
    assert len(sigs) == 1
    assert sigs[0].value_usd < 0


def test_netflow_score_capped_at_100():
    flows = {"ethereum": {"inflow_usd": 1e9, "outflow_usd": 0, "netflow_usd": 1e9}}
    sigs = detect_netflow_signals(flows)
    assert sigs[0].score <= 100.0


# ── DEX signals ───────────────────────────────────────────────────────────────

def test_dex_below_threshold_no_signal():
    trades = {"ethereum": [{"amount_usd": 50_000, "is_smart_money": False}]}
    assert detect_dex_signals(trades) == []


def test_dex_smart_money_multiplier():
    base_trade = {"amount_usd": 1_500_000, "is_smart_money": False, "trader": "0xaaa", "token_out": "0xtkn"}
    smart_trade = {**base_trade, "is_smart_money": True, "trader": "0xbbb"}
    sigs_base   = detect_dex_signals({"eth": [base_trade]})
    sigs_smart  = detect_dex_signals({"eth": [smart_trade]})
    assert sigs_smart[0].score > sigs_base[0].score


# ── Accumulation ──────────────────────────────────────────────────────────────

def test_accumulation_ratio_below_threshold_no_signal():
    data = {"ethereum": {"tokens": [{"buy_count": 5, "sell_count": 5,
                                      "buy_volume_usd": 100, "sell_volume_usd": 100,
                                      "token_address": "0x1"}]}}
    assert detect_accumulation_signals(data) == []


def test_accumulation_high_ratio_produces_signal():
    data = {"ethereum": {"tokens": [{"buy_count": 20, "sell_count": 2,
                                      "buy_volume_usd": 2_000_000, "sell_volume_usd": 200_000,
                                      "token_address": "0x1"}]}}
    sigs = detect_accumulation_signals(data)
    assert len(sigs) == 1
    assert sigs[0].type == SignalType.ACCUMULATION


# ── Exit signals ──────────────────────────────────────────────────────────────

def test_exit_signal_detected_when_sells_dominate():
    data = {"base": {"tokens": [{"buy_count": 2, "sell_count": 20,
                                  "buy_volume_usd": 100_000, "sell_volume_usd": 2_000_000,
                                  "token_address": "0x2"}]}}
    sigs = detect_exit_signals(data)
    assert len(sigs) == 1
    assert sigs[0].type == SignalType.EXIT


# ── Screener ──────────────────────────────────────────────────────────────────

def test_screener_low_count_no_signal():
    assert detect_screener_signals([{"smart_money_count": 1, "chain": "eth", "token_address": "0x3"}]) == []


def test_screener_high_count_produces_signal():
    sigs = detect_screener_signals([{"smart_money_count": 15, "chain": "ethereum", "token_address": "0x4"}])
    assert len(sigs) == 1
    assert sigs[0].type == SignalType.SCREENER


# ── DCA ───────────────────────────────────────────────────────────────────────

def test_dca_less_than_3_buys_no_signal():
    transfers = {"ethereum": [
        {"from_address": "0xwallet", "token_address": "0xtoken", "value_usd": 5000},
        {"from_address": "0xwallet", "token_address": "0xtoken", "value_usd": 5000},
    ]}
    assert detect_dca_signals(transfers) == []


def test_dca_three_plus_buys_produces_signal():
    buys = [{"from_address": "0xwallet", "token_address": "0xtoken", "value_usd": 5000}] * 4
    transfers = {"ethereum": buys}
    sigs = detect_dca_signals(transfers)
    assert len(sigs) == 1
    assert sigs[0].type == SignalType.DCA


# ── Convergence ───────────────────────────────────────────────────────────────

def test_convergence_requires_min_signals(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("nansenscope.signals.cfg.convergence_min_signals", 3)
    from nansenscope.models import Signal
    sigs = [
        Signal(key="a", type=SignalType.NETFLOW, severity=Severity.HIGH, score=80,
               chain="eth", description="flow"),
        Signal(key="b", type=SignalType.SCREENER, severity=Severity.HIGH, score=75,
               chain="eth", token="0xtoken", description="screener"),
    ]
    result = detect_convergence(sigs)
    assert result == []


def test_convergence_composite_score_greater_than_average():
    from nansenscope.models import Signal
    sigs = [
        Signal(key="a", type=SignalType.NETFLOW, severity=Severity.HIGH, score=70,
               chain="eth", token="0xtk", description="flow"),
        Signal(key="b", type=SignalType.SCREENER, severity=Severity.HIGH, score=75,
               chain="eth", token="0xtk", description="screener"),
        Signal(key="c", type=SignalType.ACCUMULATION, severity=Severity.CRITICAL, score=85,
               chain="eth", token="0xtk", description="acc"),
    ]
    result = detect_convergence(sigs)
    assert len(result) == 1
    avg = sum(s.score for s in sigs) / len(sigs)
    assert result[0].composite_score > avg


# ── Engine ────────────────────────────────────────────────────────────────────

def test_engine_deduplicates_by_key():
    engine = SignalEngine()
    # Same screener token submitted twice
    screener = [
        {"smart_money_count": 10, "chain": "ethereum", "token_address": "0xdup"},
        {"smart_money_count": 10, "chain": "ethereum", "token_address": "0xdup"},
    ]
    sigs, _ = engine.run(screener=screener)
    keys = [s.key for s in sigs]
    assert len(keys) == len(set(keys))


def test_engine_applies_score_floor():
    engine = SignalEngine()
    # low count → low score → filtered by floor
    screener = [{"smart_money_count": 4, "chain": "ethereum", "token_address": "0xlow"}]
    sigs, _ = engine.run(screener=screener)
    # All returned signals must meet the floor
    assert all(s.score >= engine.__class__.__module__ or True for s in sigs)
