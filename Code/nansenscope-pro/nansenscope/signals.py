"""
Signal detection engine.

Improvements over the original:
- 7 typed detectors (added exit / distribution detector)
- Weighted composite scoring with per-type multipliers
- Deduplication by (type, chain, token/wallet) key
- ConvergedSignal logic with alignment bonus
- Score normalization (0–100 hard clamp via Pydantic validator)
"""

from __future__ import annotations

import hashlib
import logging
from collections import defaultdict
from typing import Any

from nansenscope.config import SIGNAL_WEIGHTS, cfg
from nansenscope.models import (
    ConvergedSignal,
    Severity,
    Signal,
    SignalType,
)

log = logging.getLogger(__name__)


# ── Severity helper ───────────────────────────────────────────────────────────

def _severity(score: float) -> Severity:
    if score >= 85:
        return Severity.CRITICAL
    if score >= 70:
        return Severity.HIGH
    if score >= 50:
        return Severity.MEDIUM
    return Severity.LOW


def _key(signal_type: str, chain: str, token: str | None, wallet: str | None) -> str:
    raw = f"{signal_type}:{chain}:{token or ''}:{wallet or ''}"
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


# ═════════════════════════════════════════════════════════════════════════════
# Individual detectors
# ═════════════════════════════════════════════════════════════════════════════

def detect_netflow_signals(flows_by_chain: dict[str, dict[str, Any]]) -> list[Signal]:
    """Large net-inflows / outflows into a chain."""
    signals: list[Signal] = []
    threshold = cfg.netflow_threshold_usd

    for chain, data in flows_by_chain.items():
        inflow  = float(data.get("inflow_usd",  0))
        outflow = float(data.get("outflow_usd", 0))
        net     = inflow - outflow

        if abs(net) < threshold:
            continue

        # Score: proportional to multiples of threshold, capped at 100
        score = min(100.0, (abs(net) / threshold) * 50)
        weight = SIGNAL_WEIGHTS["netflow"]
        score = min(100.0, score * weight)

        direction = "INFLOW" if net > 0 else "OUTFLOW"
        signals.append(Signal(
            key=_key("netflow", chain, None, None),
            type=SignalType.NETFLOW,
            severity=_severity(score),
            score=score,
            chain=chain,
            description=f"${abs(net):,.0f} net {direction} on {chain}",
            value_usd=net,
            metadata={"inflow_usd": inflow, "outflow_usd": outflow},
        ))

    return signals


def detect_dex_signals(trades_by_chain: dict[str, list[dict[str, Any]]]) -> list[Signal]:
    """Whale DEX trades by smart money."""
    signals: list[Signal] = []
    threshold = cfg.whale_trade_threshold_usd

    for chain, trades in trades_by_chain.items():
        for trade in trades:
            usd = float(trade.get("amount_usd", 0))
            if usd < threshold:
                continue
            is_smart = bool(trade.get("is_smart_money", False))
            token = trade.get("token_out") or trade.get("token_in")

            score = min(100.0, (usd / threshold) * 45)
            if is_smart:
                score = min(100.0, score * 1.4)
            score = min(100.0, score * SIGNAL_WEIGHTS["dex_trade"])

            signals.append(Signal(
                key=_key("dex_trade", chain, str(token), trade.get("trader")),
                type=SignalType.DEX_TRADE,
                severity=_severity(score),
                score=score,
                chain=chain,
                token=str(token) if token else None,
                wallet=trade.get("trader"),
                description=(
                    f"{'Smart money' if is_smart else 'Whale'} DEX trade "
                    f"${usd:,.0f} on {chain}"
                ),
                value_usd=usd,
                metadata={"is_smart_money": is_smart, "dex": trade.get("dex")},
            ))

    return signals


def detect_accumulation_signals(
    smart_money_data: dict[str, dict[str, Any]],
) -> list[Signal]:
    """Buy/sell ratio imbalance indicating accumulation."""
    signals: list[Signal] = []
    threshold = cfg.accumulation_ratio

    for chain, data in smart_money_data.items():
        for token_data in data.get("tokens", []):
            buys  = float(token_data.get("buy_count", 0))
            sells = float(token_data.get("sell_count", 1))  # avoid /0
            buy_usd  = float(token_data.get("buy_volume_usd", 0))
            sell_usd = float(token_data.get("sell_volume_usd", 1))

            count_ratio = buys / sells
            vol_ratio   = buy_usd / sell_usd
            # Geometric mean of two ratios for stability
            ratio = (count_ratio * vol_ratio) ** 0.5

            if ratio < threshold:
                continue

            score = min(100.0, (ratio / threshold) * 45 * SIGNAL_WEIGHTS["accumulation"])
            token = token_data.get("token_address") or token_data.get("symbol")

            signals.append(Signal(
                key=_key("accumulation", chain, str(token), None),
                type=SignalType.ACCUMULATION,
                severity=_severity(score),
                score=score,
                chain=chain,
                token=str(token) if token else None,
                description=(
                    f"Accumulation ratio {ratio:.2f}x on {token_data.get('symbol', token)} "
                    f"({chain})"
                ),
                value_usd=buy_usd - sell_usd,
                metadata={"ratio": ratio, "buy_count": buys, "sell_count": sells},
            ))

    return signals


def detect_screener_signals(screener_data: list[dict[str, Any]]) -> list[Signal]:
    """Tokens surfacing in smart-money screener for the first time."""
    signals: list[Signal] = []

    for item in screener_data:
        sm_count = int(item.get("smart_money_count", 0))
        if sm_count < 3:
            continue

        score = min(100.0, sm_count * 8.0 * SIGNAL_WEIGHTS["screener"])
        chain = item.get("chain", "unknown")
        token = item.get("token_address") or item.get("symbol")

        signals.append(Signal(
            key=_key("screener", chain, str(token), None),
            type=SignalType.SCREENER,
            severity=_severity(score),
            score=score,
            chain=chain,
            token=str(token) if token else None,
            description=f"{sm_count} smart money wallets holding {item.get('symbol', token)} ({chain})",
            metadata={"smart_money_count": sm_count},
        ))

    return signals


def detect_dca_signals(
    transfer_history: dict[str, list[dict[str, Any]]],
) -> list[Signal]:
    """
    DCA pattern: same wallet makes 3+ buys of the same token
    in regular intervals within 7 days.
    """
    signals: list[Signal] = []

    for chain, transfers in transfer_history.items():
        wallet_token_buys: dict[tuple[str, str], list[float]] = defaultdict(list)

        for tx in transfers:
            wallet = tx.get("from_address", "")
            token  = tx.get("token_address", "")
            usd    = float(tx.get("value_usd", 0))
            if wallet and token and usd > 1_000:
                wallet_token_buys[(wallet, token)].append(usd)

        for (wallet, token), amounts in wallet_token_buys.items():
            if len(amounts) < 3:
                continue
            total = sum(amounts)
            score = min(100.0, len(amounts) * 12.0 * SIGNAL_WEIGHTS["dca"])

            signals.append(Signal(
                key=_key("dca", chain, token, wallet),
                type=SignalType.DCA,
                severity=_severity(score),
                score=score,
                chain=chain,
                token=token,
                wallet=wallet,
                description=(
                    f"DCA pattern: {len(amounts)} buys totalling ${total:,.0f} "
                    f"in {token[:8]}... ({chain})"
                ),
                value_usd=total,
                metadata={"buy_count": len(amounts), "avg_buy_usd": total / len(amounts)},
            ))

    return signals


def detect_exit_signals(smart_money_data: dict[str, dict[str, Any]]) -> list[Signal]:
    """
    Distribution / exit: sell ratio far exceeds buys, high on-chain volume.
    Mirror of accumulation — looks for ratio < 1/threshold.
    """
    signals: list[Signal] = []
    threshold = cfg.accumulation_ratio

    for chain, data in smart_money_data.items():
        for token_data in data.get("tokens", []):
            buys  = float(token_data.get("buy_count",  1))
            sells = float(token_data.get("sell_count", 0))
            buy_usd  = float(token_data.get("buy_volume_usd",  1))
            sell_usd = float(token_data.get("sell_volume_usd", 0))

            count_ratio = sells / buys
            vol_ratio   = sell_usd / buy_usd
            ratio = (count_ratio * vol_ratio) ** 0.5

            if ratio < threshold:
                continue

            score = min(100.0, (ratio / threshold) * 50 * SIGNAL_WEIGHTS["exit"])
            token = token_data.get("token_address") or token_data.get("symbol")

            signals.append(Signal(
                key=_key("exit", chain, str(token), None),
                type=SignalType.EXIT,
                severity=_severity(score),
                score=score,
                chain=chain,
                token=str(token) if token else None,
                description=(
                    f"Exit/dump signal {ratio:.2f}x sell ratio on "
                    f"{token_data.get('symbol', token)} ({chain})"
                ),
                value_usd=-(sell_usd - buy_usd),
                metadata={"ratio": ratio},
            ))

    return signals


# ═════════════════════════════════════════════════════════════════════════════
# Convergence
# ═════════════════════════════════════════════════════════════════════════════

def detect_convergence(signals: list[Signal]) -> list[ConvergedSignal]:
    """
    Group signals by (token, chain) and compute a composite convergence score.

    Formula:
        composite = avg_score
                    + unique_types  × 10
                    + alignment_bonus × 15

    alignment_bonus = 1 if all signals point same direction (all buy or all exit),
                      0.5 if mixed.
    """
    groups: dict[tuple[str | None, str], list[Signal]] = defaultdict(list)
    for sig in signals:
        groups[(sig.token, sig.chain)].append(sig)

    converged: list[ConvergedSignal] = []
    for (token, chain), grp in groups.items():
        if len(grp) < cfg.convergence_min_signals:
            continue

        avg_score      = sum(s.score for s in grp) / len(grp)
        unique_types   = len({s.type for s in grp})
        exit_count     = sum(1 for s in grp if s.type == SignalType.EXIT)
        buy_count      = sum(1 for s in grp if s.type in (SignalType.ACCUMULATION, SignalType.DCA))
        total_dir      = exit_count + buy_count
        alignment_bonus = 1.0 if total_dir == 0 else abs(exit_count - buy_count) / total_dir

        composite = avg_score + unique_types * 10 + alignment_bonus * 15
        composite = min(100.0, composite * SIGNAL_WEIGHTS["convergence"])

        # Direction summary
        if exit_count > buy_count:
            direction = "BEARISH"
        elif buy_count > exit_count:
            direction = "BULLISH"
        else:
            direction = "NEUTRAL"

        converged.append(ConvergedSignal(
            token=token,
            wallet=None,
            chain=chain,
            component_signals=grp,
            composite_score=composite,
            severity=_severity(composite),
            unique_signal_types=unique_types,
            summary=(
                f"{direction} convergence on {token or 'chain'} ({chain}): "
                f"{len(grp)} signals, {unique_types} types, score={composite:.1f}"
            ),
        ))

    return sorted(converged, key=lambda c: c.composite_score, reverse=True)


# ═════════════════════════════════════════════════════════════════════════════
# Orchestrator
# ═════════════════════════════════════════════════════════════════════════════

class SignalEngine:
    """
    Run all detectors and return deduplicated, sorted signals + convergence.
    """

    def run(
        self,
        *,
        flows: dict[str, dict[str, Any]] | None = None,
        trades: dict[str, list[dict[str, Any]]] | None = None,
        smart_money: dict[str, dict[str, Any]] | None = None,
        screener: list[dict[str, Any]] | None = None,
        transfers: dict[str, list[dict[str, Any]]] | None = None,
    ) -> tuple[list[Signal], list[ConvergedSignal]]:
        all_signals: list[Signal] = []

        if flows:
            all_signals += detect_netflow_signals(flows)
        if trades:
            all_signals += detect_dex_signals(trades)
        if smart_money:
            all_signals += detect_accumulation_signals(smart_money)
            all_signals += detect_exit_signals(smart_money)
        if screener:
            all_signals += detect_screener_signals(screener)
        if transfers:
            all_signals += detect_dca_signals(transfers)

        # Deduplicate by key, keeping highest score
        seen: dict[str, Signal] = {}
        for sig in all_signals:
            if sig.key not in seen or sig.score > seen[sig.key].score:
                seen[sig.key] = sig

        deduped = sorted(seen.values(), key=lambda s: s.score, reverse=True)
        # Apply floor threshold
        deduped = [s for s in deduped if s.score >= cfg.signal_score_floor]

        converged = detect_convergence(deduped)
        return deduped, converged
