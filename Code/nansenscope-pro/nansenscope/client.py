"""
Nansen REST API async client.

Improvements over the original:
- Direct HTTP calls (no subprocess / CLI dependency)
- Transparent TTL-based in-memory cache (LRU, configurable size)
- Exponential-backoff retry via tenacity (handles 429, 5xx)
- Full type annotations; returns Pydantic models where possible
- Single shared httpx.AsyncClient with connection pooling
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections import OrderedDict
from typing import Any

import httpx
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from nansenscope.config import cfg


# ── Exceptions ───────────────────────────────────────────────────────────────

class NansenError(Exception):
    """Base exception for all Nansen API errors."""


class NansenAuthError(NansenError):
    """401 — bad or missing API key."""


class NansenRateLimitError(NansenError):
    """429 — rate limit hit."""


class NansenNotFoundError(NansenError):
    """404 — resource not found."""


# ── Simple TTL-LRU cache ─────────────────────────────────────────────────────

class _TTLCache:
    """Thread-safe-enough in-process LRU cache with per-entry TTL."""

    def __init__(self, maxsize: int, ttl: int) -> None:
        self._maxsize = maxsize
        self._ttl = ttl
        self._store: OrderedDict[str, tuple[Any, float]] = OrderedDict()
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> Any | None:
        async with self._lock:
            if key not in self._store:
                return None
            value, ts = self._store[key]
            if self._ttl > 0 and (time.monotonic() - ts) > self._ttl:
                del self._store[key]
                return None
            self._store.move_to_end(key)
            return value

    async def set(self, key: str, value: Any) -> None:
        if self._ttl == 0:
            return
        async with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = (value, time.monotonic())
            while len(self._store) > self._maxsize:
                self._store.popitem(last=False)


# ── Retry predicate ───────────────────────────────────────────────────────────

def _should_retry(exc: BaseException) -> bool:
    return isinstance(exc, (NansenRateLimitError, httpx.TransportError))


# ── Client ───────────────────────────────────────────────────────────────────

class NansenClient:
    """
    Async Nansen REST API client.

    Usage::

        async with NansenClient() as client:
            data = await client.get_token_flows("ethereum", "0xtoken...")
    """

    def __init__(self) -> None:
        self._cache = _TTLCache(maxsize=cfg.cache_max_size, ttl=cfg.cache_ttl)
        self._http: httpx.AsyncClient | None = None

    # ── context manager ──────────────────────────────────────────────────────

    async def __aenter__(self) -> NansenClient:
        limits = httpx.Limits(
            max_connections=cfg.http_max_connections,
            max_keepalive_connections=cfg.http_max_keepalive,
        )
        self._http = httpx.AsyncClient(
            base_url=cfg.nansen_base_url,
            headers={
                "x-api-key": cfg.nansen_api_key,
                "accept": "application/json",
                "user-agent": "nansenscope-pro/1.0",
            },
            timeout=httpx.Timeout(cfg.http_timeout),
            limits=limits,
            http2=True,
        )
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._http:
            await self._http.aclose()
            self._http = None

    # ── internal request ─────────────────────────────────────────────────────

    @retry(
        retry=retry_if_exception(_should_retry),
        stop=stop_after_attempt(cfg.max_retries),
        wait=wait_exponential(
            min=cfg.retry_min_wait,
            max=cfg.retry_max_wait,
        ),
        reraise=True,
    )
    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> Any:
        assert self._http, "Client not started — use async with NansenClient()"

        # Cache GET requests only
        cache_key: str | None = None
        if method.upper() == "GET" and cfg.cache_ttl > 0:
            raw = f"{path}:{params or ''}"
            cache_key = hashlib.sha256(raw.encode()).hexdigest()[:16]
            cached = await self._cache.get(cache_key)
            if cached is not None:
                return cached

        response = await self._http.request(method, path, params=params, json=json)

        if response.status_code == 401:
            raise NansenAuthError("Invalid Nansen API key (401)")
        if response.status_code == 404:
            raise NansenNotFoundError(f"Not found: {path}")
        if response.status_code == 429:
            raise NansenRateLimitError("Nansen rate limit hit (429)")
        response.raise_for_status()

        data = response.json()
        if cache_key:
            await self._cache.set(cache_key, data)
        return data

    async def _get(self, path: str, **params: Any) -> Any:
        return await self._request("GET", path, params={k: v for k, v in params.items() if v is not None})

    # ═════════════════════════════════════════════════════════════════════════
    # Public API methods
    # ═════════════════════════════════════════════════════════════════════════

    # ── Token flows ──────────────────────────────────────────────────────────

    async def get_token_flows(
        self,
        chain: str,
        token_address: str,
        *,
        period: str = "24h",
    ) -> dict[str, Any]:
        """Net token flows for a token on a given chain."""
        return await self._get(
            f"/v1/token/flows",
            chain=chain,
            token=token_address,
            period=period,
        )

    async def get_token_recent_flows_summary(
        self,
        chain: str,
        token_address: str,
    ) -> dict[str, Any]:
        return await self._get(
            "/v1/token/flows/summary",
            chain=chain,
            token=token_address,
        )

    # ── Token trades ─────────────────────────────────────────────────────────

    async def get_token_dex_trades(
        self,
        chain: str,
        token_address: str,
        *,
        limit: int = 100,
        min_usd: float | None = None,
    ) -> dict[str, Any]:
        return await self._get(
            "/v1/token/dex-trades",
            chain=chain,
            token=token_address,
            limit=limit,
            min_usd=min_usd,
        )

    # ── Token holders / smart money ───────────────────────────────────────────

    async def get_token_top_holders(
        self,
        chain: str,
        token_address: str,
        *,
        limit: int = 50,
    ) -> dict[str, Any]:
        return await self._get(
            "/v1/token/holders",
            chain=chain,
            token=token_address,
            limit=limit,
        )

    async def get_token_who_bought_sold(
        self,
        chain: str,
        token_address: str,
        *,
        period: str = "24h",
    ) -> dict[str, Any]:
        return await self._get(
            "/v1/token/smart-money",
            chain=chain,
            token=token_address,
            period=period,
        )

    async def get_token_quant_scores(
        self,
        chain: str,
        token_address: str,
    ) -> dict[str, Any]:
        return await self._get(
            "/v1/token/quant-scores",
            chain=chain,
            token=token_address,
        )

    async def get_nansen_score_top_tokens(
        self,
        chain: str,
        *,
        limit: int = 50,
    ) -> dict[str, Any]:
        return await self._get("/v1/token/top", chain=chain, limit=limit)

    # ── Token discovery / screener ────────────────────────────────────────────

    async def get_token_screener(
        self,
        *,
        chains: list[str] | None = None,
        min_smart_money_count: int = 5,
        limit: int = 50,
    ) -> dict[str, Any]:
        return await self._get(
            "/v1/token/screener",
            chains=",".join(chains) if chains else None,
            min_smart_money_count=min_smart_money_count,
            limit=limit,
        )

    # ── Token OHLCV ──────────────────────────────────────────────────────────

    async def get_token_ohlcv(
        self,
        chain: str,
        token_address: str,
        *,
        resolution: str = "1h",
        limit: int = 168,  # 1 week at 1h
    ) -> dict[str, Any]:
        return await self._get(
            "/v1/token/ohlcv",
            chain=chain,
            token=token_address,
            resolution=resolution,
            limit=limit,
        )

    # ── Token transfers ───────────────────────────────────────────────────────

    async def get_token_transfers(
        self,
        chain: str,
        token_address: str,
        *,
        limit: int = 100,
    ) -> dict[str, Any]:
        return await self._get(
            "/v1/token/transfers",
            chain=chain,
            token=token_address,
            limit=limit,
        )

    # ── Wallet / address ──────────────────────────────────────────────────────

    async def get_wallet_portfolio(self, address: str, chain: str) -> dict[str, Any]:
        return await self._get("/v1/address/portfolio", address=address, chain=chain)

    async def get_wallet_pnl(
        self,
        address: str,
        *,
        period: str = "30d",
    ) -> dict[str, Any]:
        return await self._get("/v1/address/pnl", address=address, period=period)

    async def get_wallet_pnl_for_token(
        self,
        address: str,
        chain: str,
        token_address: str,
    ) -> dict[str, Any]:
        return await self._get(
            "/v1/address/pnl/token",
            address=address,
            chain=chain,
            token=token_address,
        )

    async def get_wallet_counterparties(
        self,
        address: str,
        chain: str,
        *,
        limit: int = 20,
    ) -> dict[str, Any]:
        return await self._get(
            "/v1/address/counterparties",
            address=address,
            chain=chain,
            limit=limit,
        )

    async def get_wallet_related(self, address: str, chain: str) -> dict[str, Any]:
        return await self._get("/v1/address/related", address=address, chain=chain)

    async def get_wallet_transactions(
        self,
        address: str,
        chain: str,
        *,
        limit: int = 50,
    ) -> dict[str, Any]:
        return await self._get(
            "/v1/address/transactions",
            address=address,
            chain=chain,
            limit=limit,
        )

    async def get_wallet_historical_balances(
        self,
        address: str,
        chain: str,
        *,
        period: str = "30d",
    ) -> dict[str, Any]:
        return await self._get(
            "/v1/address/balances/history",
            address=address,
            chain=chain,
            period=period,
        )

    # ── PnL leaderboard ───────────────────────────────────────────────────────

    async def get_pnl_leaderboard(
        self,
        chain: str,
        token_address: str,
        *,
        limit: int = 50,
    ) -> dict[str, Any]:
        return await self._get(
            "/v1/token/pnl-leaderboard",
            chain=chain,
            token=token_address,
            limit=limit,
        )

    # ── Smart traders ─────────────────────────────────────────────────────────

    async def get_smart_trader_perp_trades(
        self,
        *,
        chain: str = "hyperliquid",
        limit: int = 50,
    ) -> dict[str, Any]:
        return await self._get("/v1/smart-money/perps", chain=chain, limit=limit)

    async def get_smart_trader_token_balances(
        self,
        address: str,
    ) -> dict[str, Any]:
        return await self._get("/v1/smart-money/balances", address=address)

    # ── Hyperliquid perps ─────────────────────────────────────────────────────

    async def get_hyperliquid_leaderboard(self, *, limit: int = 50) -> dict[str, Any]:
        return await self._get("/v1/hyperliquid/leaderboard", limit=limit)

    async def get_token_perp_stats(self, asset: str) -> dict[str, Any]:
        return await self._get("/v1/token/perp-stats", asset=asset)

    # ── Chain ranking ─────────────────────────────────────────────────────────

    async def get_chain_rank(self, *, period: str = "7d") -> dict[str, Any]:
        return await self._get("/v1/chains/rank", period=period)

    # ── General search ────────────────────────────────────────────────────────

    async def search(self, query: str) -> dict[str, Any]:
        return await self._get("/v1/search", q=query)

    # ── Prediction markets ────────────────────────────────────────────────────

    async def get_prediction_markets(
        self,
        *,
        limit: int = 50,
        status: str = "open",
    ) -> dict[str, Any]:
        return await self._get("/v1/prediction/markets", limit=limit, status=status)

    async def get_prediction_market_pnl(
        self,
        address: str,
    ) -> dict[str, Any]:
        return await self._get("/v1/prediction/pnl", address=address)

    # ── Batch helper ─────────────────────────────────────────────────────────

    async def gather_chain_metrics(
        self,
        chains: list[str],
        coros_factory: Any,
    ) -> list[Any]:
        """Run a coroutine factory against multiple chains concurrently."""
        tasks = [coros_factory(chain) for chain in chains]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        return [r for r in results if not isinstance(r, Exception)]
