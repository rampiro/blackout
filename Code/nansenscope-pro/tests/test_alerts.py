"""Alert system tests."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from nansenscope.models import Alert, ConvergedSignal, Severity, Signal, SignalType


@pytest.fixture()
def manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """AlertManager with temp state file."""
    state_file = str(tmp_path / "alerts.json")
    monkeypatch.setattr("nansenscope.alerts.cfg.alert_state_file", state_file)
    monkeypatch.setattr("nansenscope.alerts.cfg.alert_max_history", 50)
    from nansenscope.alerts import AlertManager
    return AlertManager()


def _make_signal(
    sig_type: SignalType = SignalType.ACCUMULATION,
    severity: Severity = Severity.CRITICAL,
    score: float = 90.0,
    chain: str = "ethereum",
    token: str = "0xtk",
) -> Signal:
    return Signal(
        key=f"test:{sig_type}:{chain}:{token}",
        type=sig_type,
        severity=severity,
        score=score,
        chain=chain,
        token=token,
        description=f"Test {sig_type} signal",
    )


def test_whale_accumulation_rule_fires(manager):
    sigs = [_make_signal(SignalType.ACCUMULATION, Severity.CRITICAL)]
    fired = manager.evaluate(sigs, [])
    assert any(a.rule_name == "Whale Accumulation" for a in fired)


def test_alert_persisted_to_disk(manager):
    sigs = [_make_signal(SignalType.ACCUMULATION, Severity.CRITICAL)]
    manager.evaluate(sigs, [])
    state_path = Path(manager._state_path)
    assert state_path.exists()
    data = json.loads(state_path.read_text())
    assert len(data) >= 1


def test_cooldown_prevents_refiring(manager):
    sigs = [_make_signal(SignalType.ACCUMULATION, Severity.CRITICAL)]
    first  = manager.evaluate(sigs, [])
    second = manager.evaluate(sigs, [])
    whale_alerts_first  = [a for a in first  if a.rule_name == "Whale Accumulation"]
    whale_alerts_second = [a for a in second if a.rule_name == "Whale Accumulation"]
    assert len(whale_alerts_first)  == 1
    assert len(whale_alerts_second) == 0


def test_get_recent_returns_correct_count(manager):
    for _ in range(5):
        manager._history.append({
            "id": "x", "rule_name": "Test", "severity": "LOW",
            "title": "t", "body": "b", "triggered_at": "2026-01-01T00:00:00",
        })
    assert len(manager.get_recent(3)) == 3


def test_cross_chain_flow_rule_fires_with_3_chains(manager):
    sigs = [
        _make_signal(SignalType.NETFLOW, Severity.HIGH, 80, "ethereum"),
        _make_signal(SignalType.NETFLOW, Severity.HIGH, 75, "base"),
        _make_signal(SignalType.NETFLOW, Severity.HIGH, 70, "arbitrum"),
    ]
    fired = manager.evaluate(sigs, [])
    assert any(a.rule_name == "Cross-Chain Flow" for a in fired)


def test_screener_rule_fires(manager):
    sigs = [_make_signal(SignalType.SCREENER, Severity.MEDIUM, 60)]
    fired = manager.evaluate(sigs, [])
    assert any(a.rule_name == "New Token Smart Money Attention" for a in fired)
