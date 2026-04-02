"""Pydantic v2 data models — type-safe, validated, serialisable."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ── Enums ────────────────────────────────────────────────────────────────────

class Severity(StrEnum):
    CRITICAL = "CRITICAL"
    HIGH     = "HIGH"
    MEDIUM   = "MEDIUM"
    LOW      = "LOW"


class SignalType(StrEnum):
    NETFLOW      = "netflow"
    DEX_TRADE    = "dex_trade"
    ACCUMULATION = "accumulation"
    SCREENER     = "screener"
    DCA          = "dca"
    EXIT         = "exit"
    CONVERGENCE  = "convergence"


# ── Base ─────────────────────────────────────────────────────────────────────

class _Base(BaseModel):
    model_config = ConfigDict(
        populate_by_name=True,
        use_enum_values=True,
        frozen=True,
    )


# ── Token / chain ─────────────────────────────────────────────────────────────

class TokenInfo(_Base):
    address: str
    symbol: str
    name: str
    chain: str
    decimals: int = 18
    price_usd: float | None = None
    market_cap_usd: float | None = None


class ChainMetrics(_Base):
    chain: str
    inflow_usd: float = 0.0
    outflow_usd: float = 0.0
    netflow_usd: float = 0.0
    unique_wallets: int = 0
    tx_count: int = 0
    timestamp: datetime = Field(default_factory=datetime.utcnow)

    @property
    def net_direction(self) -> str:
        return "↑ INFLOW" if self.netflow_usd > 0 else "↓ OUTFLOW"


# ── Wallet ───────────────────────────────────────────────────────────────────

class WalletLabel(_Base):
    address: str
    label: str | None = None
    entity: str | None = None
    is_smart_money: bool = False
    is_fund: bool = False
    is_exchange: bool = False


class WalletPnL(_Base):
    address: str
    realized_pnl_usd: float = 0.0
    unrealized_pnl_usd: float = 0.0
    total_pnl_usd: float = 0.0
    win_rate: float = 0.0          # 0–1
    total_trades: int = 0
    period_days: int = 30


class WalletHolding(_Base):
    token: TokenInfo
    balance: float
    value_usd: float
    pct_portfolio: float = 0.0


class WalletProfile(_Base):
    address: str
    label: WalletLabel | None = None
    pnl: WalletPnL | None = None
    holdings: list[WalletHolding] = Field(default_factory=list)
    counterparties: list[str] = Field(default_factory=list)  # related addrs
    first_seen: datetime | None = None
    last_active: datetime | None = None


# ── DEX trades ───────────────────────────────────────────────────────────────

class DexTrade(_Base):
    tx_hash: str
    chain: str
    trader: str
    token_in: TokenInfo
    token_out: TokenInfo
    amount_usd: float
    timestamp: datetime
    dex: str | None = None
    is_smart_money: bool = False


# ── Signals ──────────────────────────────────────────────────────────────────

class Signal(_Base):
    key: str                                         # dedup key
    type: SignalType
    severity: Severity
    score: float = Field(ge=0, le=100)               # 0–100
    chain: str
    token: str | None = None
    wallet: str | None = None
    description: str
    value_usd: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    detected_at: datetime = Field(default_factory=datetime.utcnow)

    @field_validator("score")
    @classmethod
    def clamp(cls, v: float) -> float:
        return max(0.0, min(100.0, v))


class ConvergedSignal(_Base):
    """Multiple signals pointing to the same asset/wallet."""
    token: str | None
    wallet: str | None
    chain: str
    component_signals: list[Signal]
    composite_score: float
    severity: Severity
    unique_signal_types: int
    summary: str


# ── Alerts ───────────────────────────────────────────────────────────────────

class Alert(_Base):
    id: str
    rule_name: str
    severity: Severity
    title: str
    body: str
    signals: list[Signal] = Field(default_factory=list)
    triggered_at: datetime = Field(default_factory=datetime.utcnow)
    notified: bool = False


# ── Perps / Hyperliquid ───────────────────────────────────────────────────────

class PerpPosition(_Base):
    trader: str
    asset: str
    side: str           # "long" | "short"
    size_usd: float
    entry_price: float
    mark_price: float
    unrealized_pnl: float
    leverage: float
    liquidation_price: float | None = None
    funding_rate: float | None = None
    chain: str = "hyperliquid"


class PerpMarketSummary(_Base):
    asset: str
    long_usd: float
    short_usd: float
    total_oi_usd: float
    long_short_ratio: float
    top_longs: list[PerpPosition] = Field(default_factory=list)
    top_shorts: list[PerpPosition] = Field(default_factory=list)
    funding_rate: float | None = None


# ── Network graph ─────────────────────────────────────────────────────────────

class WalletEdge(_Base):
    source: str
    target: str
    volume_usd: float
    tx_count: int
    relation: str = "trade"      # "trade" | "deploy" | "fund"


class WalletCluster(_Base):
    cluster_id: int
    wallets: list[str]
    labels: list[WalletLabel] = Field(default_factory=list)
    total_pnl_usd: float = 0.0
    smart_money_count: int = 0
    dominant_chain: str | None = None


class WalletNetwork(_Base):
    root: str
    hops: int
    nodes: list[WalletLabel]
    edges: list[WalletEdge]
    clusters: list[WalletCluster]


# ── Reports ──────────────────────────────────────────────────────────────────

class ScanResult(_Base):
    chains: list[ChainMetrics]
    top_signals: list[Signal]
    converged: list[ConvergedSignal]
    active_alerts: list[Alert]
    scan_duration_s: float
    scanned_at: datetime = Field(default_factory=datetime.utcnow)

    @property
    def total_inflow_usd(self) -> float:
        return sum(c.inflow_usd for c in self.chains)

    @property
    def total_outflow_usd(self) -> float:
        return sum(c.outflow_usd for c in self.chains)

    @property
    def net_flow_usd(self) -> float:
        return self.total_inflow_usd - self.total_outflow_usd
