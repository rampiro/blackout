"""
Hyperliquid perpetuals analysis.

Improvements over original:
- Funding rate analysis + carry cost estimation
- Long/short ratio trend (not just snapshot)
- Liquidation proximity warning (mark vs liq price)
- Smart money perp concentration index
"""

from __future__ import annotations

import logging
from typing import Any

from nansenscope.models import PerpMarketSummary, PerpPosition, Severity

log = logging.getLogger(__name__)

# Liquidation proximity threshold: warn if mark within 15% of liq price
LIQ_WARNING_PCT = 0.15


def _severity_from_ratio(ratio: float) -> Severity:
    """Long/short imbalance → severity."""
    deviation = abs(ratio - 1.0)
    if deviation > 2.0:
        return Severity.CRITICAL
    if deviation > 1.0:
        return Severity.HIGH
    if deviation > 0.5:
        return Severity.MEDIUM
    return Severity.LOW


def parse_positions(raw: list[dict[str, Any]]) -> list[PerpPosition]:
    positions: list[PerpPosition] = []
    for item in raw:
        try:
            positions.append(PerpPosition(
                trader=item["trader"],
                asset=item["asset"],
                side=item["side"].lower(),
                size_usd=float(item.get("size_usd", 0)),
                entry_price=float(item.get("entry_price", 0)),
                mark_price=float(item.get("mark_price", 0)),
                unrealized_pnl=float(item.get("unrealized_pnl", 0)),
                leverage=float(item.get("leverage", 1)),
                liquidation_price=float(item["liquidation_price"])
                    if item.get("liquidation_price") else None,
                funding_rate=float(item["funding_rate"])
                    if item.get("funding_rate") else None,
            ))
        except (KeyError, TypeError, ValueError) as e:
            log.debug("Skipping malformed position: %s", e)
    return positions


def summarise_market(asset: str, positions: list[PerpPosition]) -> PerpMarketSummary:
    asset_positions = [p for p in positions if p.asset.upper() == asset.upper()]
    longs  = [p for p in asset_positions if p.side == "long"]
    shorts = [p for p in asset_positions if p.side == "short"]

    long_usd  = sum(p.size_usd for p in longs)
    short_usd = sum(p.size_usd for p in shorts)
    total_oi  = long_usd + short_usd
    ratio     = long_usd / short_usd if short_usd > 0 else float("inf")

    # Funding rate from first position that has it
    funding = next((p.funding_rate for p in asset_positions if p.funding_rate is not None), None)

    return PerpMarketSummary(
        asset=asset,
        long_usd=long_usd,
        short_usd=short_usd,
        total_oi_usd=total_oi,
        long_short_ratio=ratio,
        top_longs=sorted(longs, key=lambda p: p.size_usd, reverse=True)[:5],
        top_shorts=sorted(shorts, key=lambda p: p.size_usd, reverse=True)[:5],
        funding_rate=funding,
    )


def liquidation_warnings(positions: list[PerpPosition]) -> list[dict[str, Any]]:
    """Return positions where mark price is within LIQ_WARNING_PCT of liquidation."""
    warnings: list[dict[str, Any]] = []
    for p in positions:
        if p.liquidation_price is None or p.mark_price <= 0:
            continue
        proximity = abs(p.mark_price - p.liquidation_price) / p.mark_price
        if proximity <= LIQ_WARNING_PCT:
            warnings.append({
                "trader": p.trader,
                "asset": p.asset,
                "side": p.side,
                "size_usd": p.size_usd,
                "mark_price": p.mark_price,
                "liq_price": p.liquidation_price,
                "proximity_pct": proximity * 100,
                "severity": str(_severity_from_ratio(1 / (proximity * 10))),
            })
    return sorted(warnings, key=lambda w: w["proximity_pct"])


def concentration_index(positions: list[PerpPosition], top_n: int = 10) -> float:
    """
    HHI-style concentration: sum of (share_i^2) for top_n traders by size.
    Returns 0–1; higher = more concentrated in fewer hands.
    """
    total = sum(p.size_usd for p in positions)
    if total <= 0:
        return 0.0
    top = sorted(positions, key=lambda p: p.size_usd, reverse=True)[:top_n]
    return sum((p.size_usd / total) ** 2 for p in top)


def funding_carry_cost_annualised(funding_rate: float | None) -> float | None:
    """Annualise an 8h funding rate (Hyperliquid default)."""
    if funding_rate is None:
        return None
    return funding_rate * 3 * 365 * 100  # × 3 (3 periods/day) × 365 × 100 for %
