"""Configuration — pydantic-settings with env var + .env file support."""

from __future__ import annotations

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="NSP_",
        case_sensitive=False,
    )

    # ── API keys ─────────────────────────────────────────────────────────────
    nansen_api_key: str = Field(default="", description="Nansen API key — set NSP_NANSEN_API_KEY")
    anthropic_api_key: str | None = Field(None, description="Anthropic key for AI synthesis")

    # ── Nansen REST base URL ─────────────────────────────────────────────────
    nansen_base_url: str = "https://api.nansen.ai"

    # ── Network / transport ──────────────────────────────────────────────────
    http_timeout: float = 30.0
    http_max_connections: int = 20
    http_max_keepalive: int = 10
    max_retries: int = 3
    retry_min_wait: float = 1.0
    retry_max_wait: float = 10.0

    # ── Cache ────────────────────────────────────────────────────────────────
    cache_ttl: int = 300          # seconds; 0 = disabled
    cache_max_size: int = 512     # max entries in memory LRU

    # ── Signal detection ─────────────────────────────────────────────────────
    netflow_threshold_usd: float = 1_000_000
    whale_trade_threshold_usd: float = 1_000_000
    notable_dex_threshold_usd: float = 100_000
    accumulation_ratio: float = 2.0
    convergence_min_signals: int = 2
    signal_score_floor: float = 60.0   # min score to surface a signal

    # ── Alerts ───────────────────────────────────────────────────────────────
    alert_state_file: str = "data/alert_history.json"
    alert_max_history: int = 200

    # ── Webhooks ─────────────────────────────────────────────────────────────
    slack_webhook_url: str | None = None
    discord_webhook_url: str | None = None
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None

    # ── Output ───────────────────────────────────────────────────────────────
    output_dir: str = "reports"
    chart_width: int = 1400
    chart_height: int = 700
    chart_template: str = "plotly_dark"

    # ── Chains ───────────────────────────────────────────────────────────────
    default_chains: list[str] = Field(
        default=[
            "ethereum", "base", "arbitrum", "optimism", "polygon",
            "bsc", "avalanche", "solana", "sui", "ton",
            "zksync", "linea", "scroll", "blast", "mantle",
            "fantom", "gnosis", "celo",
        ]
    )

    @field_validator("nansen_api_key")
    @classmethod
    def key_not_empty(cls, v: str) -> str:
        return v.strip()


# Lazy singleton — loaded on first access so `nsp --help` works without .env
_cfg: "Settings | None" = None


def _get_cfg() -> "Settings":
    global _cfg
    if _cfg is None:
        _cfg = Settings()  # type: ignore[call-arg]
    return _cfg


class _CfgProxy:
    """Proxy that delegates attribute access to the lazily loaded Settings."""
    def __getattr__(self, name: str) -> object:
        return getattr(_get_cfg(), name)


cfg: Settings = _CfgProxy()  # type: ignore[assignment]

# Severity colours for Rich terminal output
SEVERITY_STYLE: dict[str, str] = {
    "CRITICAL": "bold red",
    "HIGH":     "bold yellow",
    "MEDIUM":   "bold cyan",
    "LOW":      "dim",
}

# Signal type weights for convergence bonus calculation
SIGNAL_WEIGHTS: dict[str, float] = {
    "netflow":       1.20,
    "dex_trade":     1.10,
    "accumulation":  1.15,
    "screener":      1.00,
    "dca":           0.90,
    "exit":          1.25,
    "convergence":   1.30,
}
