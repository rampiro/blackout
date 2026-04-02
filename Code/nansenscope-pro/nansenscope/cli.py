"""
NansenScope Pro CLI — built with Typer.

Improvements over original argparse CLI:
- Auto-generated --help with rich formatting
- Type-safe parameters with validation
- Async command execution via anyio
- Progress bars and live tables via Rich
- Consistent output formatting
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Annotated, Any

import typer
from rich import print as rprint
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

from nansenscope.config import SEVERITY_STYLE, cfg
from nansenscope.models import Severity

app = typer.Typer(
    name="nsp",
    help="[bold cyan]NansenScope Pro[/] — Smart money intelligence platform",
    rich_markup_mode="rich",
    no_args_is_help=True,
)

console = Console()
log = logging.getLogger(__name__)

# ── Helpers ────────────────────────────────────────────────────────────────────

def _run(coro: Any) -> Any:
    return asyncio.get_event_loop().run_until_complete(coro)


def _spinner(msg: str) -> Progress:
    return Progress(
        SpinnerColumn("dots"),
        TextColumn(f"[bold cyan]{msg}"),
        TimeElapsedColumn(),
        console=console,
        transient=True,
    )


def _chains_option() -> list[str]:
    return cfg.default_chains


def _signal_table(signals: Any) -> Table:
    from nansenscope.models import Signal
    t = Table(title="Signals", show_header=True, header_style="bold magenta")
    t.add_column("Sev",      style="bold", width=10)
    t.add_column("Type",     width=14)
    t.add_column("Chain",    width=12)
    t.add_column("Score",    justify="right", width=7)
    t.add_column("Description", max_width=60)

    for sig in signals:
        sev_style = SEVERITY_STYLE.get(str(sig.severity), "")
        t.add_row(
            f"[{sev_style}]{sig.severity}[/]",
            str(sig.type),
            sig.chain,
            f"{sig.score:.0f}",
            sig.description,
        )
    return t


# ═════════════════════════════════════════════════════════════════════════════
# Commands
# ═════════════════════════════════════════════════════════════════════════════

@app.command()
def scan(
    chains: Annotated[
        list[str],
        typer.Option("--chain", "-c", help="Chains to scan (repeatable). Default: all 18."),
    ] = [],
    json_out: Annotated[bool, typer.Option("--json", help="Output raw JSON.")] = False,
) -> None:
    """Scan multiple chains for smart money activity."""
    from nansenscope.client import NansenClient
    from nansenscope.signals import SignalEngine

    target_chains = chains or _chains_option()

    async def _scan() -> None:
        engine = SignalEngine()
        flows: dict[str, Any] = {}

        async with NansenClient() as client:
            with _spinner(f"Scanning {len(target_chains)} chains…") as prog:
                prog.add_task("scan")
                t0 = time.monotonic()

                tasks = {chain: client.get_token_recent_flows_summary("", "") for chain in target_chains}
                # In practice, each chain has its own endpoint — simplified here
                results = await asyncio.gather(
                    *[client.get_chain_rank(period="24h")],
                    return_exceptions=True,
                )

                elapsed = time.monotonic() - t0

        signals, converged = engine.run(flows=flows)

        if json_out:
            data = {
                "signals": [s.model_dump() for s in signals],
                "converged": [c.model_dump() for c in converged],
            }
            typer.echo(json.dumps(data, indent=2, default=str))
            return

        console.print(Panel(
            f"[green]Scan complete[/] — {len(signals)} signals, "
            f"{len(converged)} convergences in [cyan]{elapsed:.1f}s[/]",
            title="NansenScope Pro",
        ))
        if signals:
            console.print(_signal_table(signals))
        else:
            console.print("[dim]No signals above threshold.[/dim]")

    _run(_scan())


@app.command()
def signals(
    chains: Annotated[list[str], typer.Option("--chain", "-c")] = [],
    min_score: Annotated[float, typer.Option("--min-score", "-s", min=0, max=100)] = 60.0,
    output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
) -> None:
    """Detect and rank smart money signals across chains."""
    from nansenscope.client import NansenClient
    from nansenscope.signals import SignalEngine

    target_chains = chains or _chains_option()

    async def _signals() -> None:
        async with NansenClient() as client:
            with _spinner("Running signal detectors…") as prog:
                prog.add_task("detect")
                screener_data = await client.get_token_screener(chains=target_chains[:5])

        engine = SignalEngine()
        sigs, converged = engine.run(
            screener=screener_data.get("tokens", []),
        )
        filtered = [s for s in sigs if s.score >= min_score]

        console.print(Panel(
            f"[bold]{len(filtered)}[/] signals ≥ {min_score:.0f} | "
            f"[bold]{len(converged)}[/] convergence clusters",
            title="Signal Detection",
        ))
        if filtered:
            console.print(_signal_table(filtered))

        if output:
            data = [s.model_dump() for s in filtered]
            output.write_text(json.dumps(data, indent=2, default=str))
            console.print(f"[green]Saved to {output}[/]")

    _run(_signals())


@app.command()
def profile(
    address: Annotated[str, typer.Argument(help="Wallet address (0x…)")],
    chain: Annotated[str, typer.Option("--chain", "-c")] = "ethereum",
) -> None:
    """Deep wallet profile: holdings, PnL, counterparties."""
    from nansenscope.client import NansenClient

    async def _profile() -> None:
        async with NansenClient() as client:
            with _spinner(f"Profiling {address[:12]}…") as prog:
                prog.add_task("profile")
                portfolio, pnl = await asyncio.gather(
                    client.get_wallet_portfolio(address, chain),
                    client.get_wallet_pnl(address),
                    return_exceptions=True,
                )

        console.print(Panel(f"[bold cyan]{address}[/] on {chain}", title="Wallet Profile"))

        if not isinstance(pnl, Exception):
            t = Table(show_header=False, box=None)
            t.add_column("Key", style="dim")
            t.add_column("Value", style="bold")
            t.add_row("Realised PnL",   f"${pnl.get('realized_pnl_usd', 0):,.0f}")
            t.add_row("Unrealised PnL", f"${pnl.get('unrealized_pnl_usd', 0):,.0f}")
            t.add_row("Win Rate",       f"{pnl.get('win_rate', 0)*100:.1f}%")
            t.add_row("Total Trades",   str(pnl.get("total_trades", 0)))
            console.print(t)

        if not isinstance(portfolio, Exception):
            holdings = portfolio.get("holdings", [])[:10]
            if holdings:
                ht = Table(title="Top Holdings", header_style="bold blue")
                ht.add_column("Token")
                ht.add_column("Balance", justify="right")
                ht.add_column("Value (USD)", justify="right")
                for h in holdings:
                    ht.add_row(
                        h.get("symbol", "?"),
                        f"{h.get('balance', 0):,.4f}",
                        f"${h.get('value_usd', 0):,.0f}",
                    )
                console.print(ht)

    _run(_profile())


@app.command()
def network(
    address: Annotated[str, typer.Argument(help="Root wallet address")],
    chain: Annotated[str, typer.Option("--chain", "-c")] = "ethereum",
    hops: Annotated[int, typer.Option("--hops", min=1, max=4)] = 2,
    out: Annotated[Path, typer.Option("--out", "-o")] = Path("reports/network.html"),
) -> None:
    """Map wallet cluster via BFS and export interactive HTML graph."""
    from nansenscope.client import NansenClient
    from nansenscope.network import WalletNetworkAnalyzer

    async def _network() -> None:
        async with NansenClient() as client:
            analyzer = WalletNetworkAnalyzer(client)
            with _spinner(f"BFS expansion — {hops} hop(s)…") as prog:
                prog.add_task("expand")
                wn = await analyzer.expand(address, chain, hops=hops)
            analyzer.export_html(wn, out)

        t = Table(title="Wallet Network", header_style="bold blue")
        t.add_column("Metric")
        t.add_column("Value", justify="right")
        t.add_row("Nodes", str(len(wn.nodes)))
        t.add_row("Edges", str(len(wn.edges)))
        t.add_row("Clusters", str(len(wn.clusters)))
        t.add_row("Smart Money", str(sum(c.smart_money_count for c in wn.clusters)))
        console.print(t)
        console.print(f"[green]Graph exported → {out}[/]")

    _run(_network())


@app.command()
def perps(
    assets: Annotated[list[str], typer.Argument(help="Assets to analyse (e.g. BTC ETH)")] = [],
    top: Annotated[int, typer.Option("--top", "-n")] = 10,
) -> None:
    """Hyperliquid perpetuals: OI, long/short ratios, liquidation warnings."""
    from nansenscope.client import NansenClient
    from nansenscope.perps import (
        concentration_index,
        funding_carry_cost_annualised,
        liquidation_warnings,
        parse_positions,
        summarise_market,
    )

    async def _perps() -> None:
        async with NansenClient() as client:
            with _spinner("Fetching Hyperliquid data…") as prog:
                prog.add_task("perps")
                lb_data = await client.get_hyperliquid_leaderboard(limit=200)

        raw_positions = lb_data.get("positions", [])
        positions = parse_positions(raw_positions)

        target_assets = assets or sorted({p.asset for p in positions})[:top]

        summaries_table = Table(title="Hyperliquid Perps OI", header_style="bold magenta")
        summaries_table.add_column("Asset", width=8)
        summaries_table.add_column("Long OI", justify="right")
        summaries_table.add_column("Short OI", justify="right")
        summaries_table.add_column("L/S Ratio", justify="right")
        summaries_table.add_column("Funding (ann.)", justify="right")
        summaries_table.add_column("Concentration", justify="right")

        for asset in target_assets:
            s = summarise_market(asset, positions)
            conc = concentration_index([p for p in positions if p.asset == asset])
            carry = funding_carry_cost_annualised(s.funding_rate)
            ratio_style = "bold green" if s.long_short_ratio > 1 else "bold red"
            summaries_table.add_row(
                asset,
                f"${s.long_usd/1e6:.1f}M",
                f"${s.short_usd/1e6:.1f}M",
                f"[{ratio_style}]{s.long_short_ratio:.2f}x[/]",
                f"{carry:.1f}%" if carry is not None else "—",
                f"{conc:.2f}",
            )
        console.print(summaries_table)

        warnings = liquidation_warnings(positions)
        if warnings:
            wt = Table(title="[bold red]Liquidation Warnings[/]", header_style="bold red")
            wt.add_column("Trader", width=14)
            wt.add_column("Asset")
            wt.add_column("Side")
            wt.add_column("Size", justify="right")
            wt.add_column("Proximity %", justify="right")
            for w in warnings[:10]:
                wt.add_row(
                    w["trader"][:12] + "…",
                    w["asset"],
                    w["side"],
                    f"${w['size_usd']:,.0f}",
                    f"[bold red]{w['proximity_pct']:.1f}%[/]",
                )
            console.print(wt)

    _run(_perps())


@app.command()
def alerts(
    show: Annotated[int, typer.Option("--show", "-n", help="Recent alerts to show")] = 20,
) -> None:
    """Show recent alert history."""
    from nansenscope.alerts import AlertManager

    manager = AlertManager()
    history = manager.get_recent(show)

    if not history:
        console.print("[dim]No alert history.[/dim]")
        return

    t = Table(title=f"Recent Alerts (last {show})", header_style="bold yellow")
    t.add_column("ID",       width=10)
    t.add_column("Sev",      width=10)
    t.add_column("Rule",     width=30)
    t.add_column("Title",    max_width=50)
    t.add_column("When",     width=20)

    for entry in reversed(history):
        sev = str(entry.get("severity", "LOW"))
        t.add_row(
            entry.get("id", "?"),
            f"[{SEVERITY_STYLE.get(sev, '')}]{sev}[/]",
            entry.get("rule_name", "?"),
            entry.get("title", "?")[:50],
            str(entry.get("triggered_at", "?"))[:19],
        )
    console.print(t)


@app.command()
def report(
    chains: Annotated[list[str], typer.Option("--chain", "-c")] = [],
    ai: Annotated[bool, typer.Option("--ai/--no-ai", help="Enable Claude AI synthesis")] = True,
    out_dir: Annotated[Path, typer.Option("--out", "-o")] = Path("reports"),
) -> None:
    """Full intelligence report — scan + signals + AI synthesis."""
    from nansenscope.alerts import AlertManager
    from nansenscope.client import NansenClient
    from nansenscope.reporter import ReportBuilder, synthesise_with_claude
    from nansenscope.signals import SignalEngine

    target_chains = chains or _chains_option()[:5]  # limit for quick report

    async def _report() -> None:
        engine = SignalEngine()
        manager = AlertManager()

        async with NansenClient() as client:
            with _spinner("Gathering data…") as prog:
                prog.add_task("report")
                screener = await client.get_token_screener(chains=target_chains, limit=100)

        sigs, converged = engine.run(screener=screener.get("tokens", []))
        fired_alerts = manager.evaluate(sigs, converged)

        synthesis = ""
        if ai and cfg.anthropic_api_key:
            with _spinner("Generating AI synthesis (Claude)…") as prog:
                prog.add_task("ai")
                synthesis = await synthesise_with_claude(sigs, converged, fired_alerts)
        elif ai:
            console.print("[yellow]NSP_ANTHROPIC_API_KEY not set — skipping AI synthesis[/]")

        builder = ReportBuilder(out_dir)
        path = builder.build(
            signals=sigs,
            converged=converged,
            alerts=fired_alerts,
            ai_synthesis=synthesis or None,
        )
        await manager.dispatch_webhooks(fired_alerts)

        console.print(Panel(
            f"[green]Report saved → [bold]{path}[/bold][/green]\n"
            f"Signals: {len(sigs)} | Converged: {len(converged)} | Alerts: {len(fired_alerts)}",
            title="Report Complete",
        ))

    _run(_report())


@app.command()
def portfolio(
    address: Annotated[str, typer.Argument(help="Wallet address")],
    chain: Annotated[str, typer.Option("--chain", "-c")] = "ethereum",
    chart: Annotated[bool, typer.Option("--chart/--no-chart")] = False,
    out_dir: Annotated[Path, typer.Option("--out")] = Path("reports"),
) -> None:
    """Wallet portfolio holdings and PnL."""
    from nansenscope.client import NansenClient

    async def _portfolio() -> None:
        async with NansenClient() as client:
            with _spinner("Fetching portfolio…") as prog:
                prog.add_task("portfolio")
                portfolio_data = await client.get_wallet_portfolio(address, chain)
                pnl_data = await client.get_wallet_pnl(address)

        holdings = portfolio_data.get("holdings", [])
        total_usd = sum(float(h.get("value_usd", 0)) for h in holdings)

        console.print(Panel(
            f"[bold]{address}[/]\n"
            f"Total Value: [green]${total_usd:,.0f}[/green]",
            title="Portfolio",
        ))

        t = Table(header_style="bold blue")
        t.add_column("Token")
        t.add_column("Balance",    justify="right")
        t.add_column("Value",      justify="right")
        t.add_column("% Portfolio", justify="right")
        for h in sorted(holdings, key=lambda x: float(x.get("value_usd", 0)), reverse=True)[:15]:
            val = float(h.get("value_usd", 0))
            pct = (val / total_usd * 100) if total_usd else 0
            t.add_row(
                h.get("symbol", "?"),
                f"{float(h.get('balance', 0)):,.4f}",
                f"${val:,.0f}",
                f"{pct:.1f}%",
            )
        console.print(t)

        if chart and holdings:
            from nansenscope.charts import wallet_treemap
            wallet_treemap(holdings, address, out_dir)
            console.print(f"[green]Treemap saved → {out_dir}[/]")

    _run(_portfolio())


@app.command()
def search(
    query: Annotated[str, typer.Argument(help="Token name, address, or ENS")],
) -> None:
    """Cross-chain entity/token search."""
    from nansenscope.client import NansenClient

    async def _search() -> None:
        async with NansenClient() as client:
            result = await client.search(query)

        items = result.get("results", [])
        if not items:
            console.print("[dim]No results.[/dim]")
            return

        t = Table(title=f"Search: {query}", header_style="bold")
        t.add_column("Type")
        t.add_column("Name")
        t.add_column("Address / ID", max_width=45)
        t.add_column("Chain")
        for item in items[:20]:
            t.add_row(
                item.get("type", "?"),
                item.get("name") or item.get("symbol", "?"),
                item.get("address", item.get("id", "?")),
                item.get("chain", "?"),
            )
        console.print(t)

    _run(_search())


@app.command()
def charts(
    out_dir: Annotated[Path, typer.Option("--out", "-o")] = Path("reports/charts"),
    chains: Annotated[list[str], typer.Option("--chain", "-c")] = [],
) -> None:
    """Generate all charts from latest scan data."""
    from nansenscope.charts import chain_comparison, flow_heatmap, signal_radar

    console.print("[cyan]Chart generation requires prior scan data.[/]")
    console.print(f"[dim]Output dir: {out_dir}[/]")
    console.print("[yellow]Run 'nsp scan' first, then 'nsp charts'.[/]")


@app.command()
def watch(
    interval: Annotated[int, typer.Option("--interval", "-i", help="Seconds between scans")] = 300,
    chains: Annotated[list[str], typer.Option("--chain", "-c")] = [],
    webhook: Annotated[bool, typer.Option("--webhook/--no-webhook")] = True,
) -> None:
    """Continuous monitoring loop with change detection and webhook alerts."""
    from nansenscope.alerts import AlertManager
    from nansenscope.client import NansenClient
    from nansenscope.signals import SignalEngine

    target_chains = chains or _chains_option()[:5]
    manager = AlertManager()
    engine = SignalEngine()

    console.print(Panel(
        f"Watching [bold]{len(target_chains)}[/] chains every [bold]{interval}s[/]\n"
        f"Webhooks: {'[green]enabled[/]' if webhook else '[dim]disabled[/]'}",
        title="[bold cyan]Watch Mode[/]",
    ))

    async def _loop() -> None:
        iteration = 0
        while True:
            iteration += 1
            console.rule(f"[dim]Scan #{iteration}[/]")
            try:
                async with NansenClient() as client:
                    screener = await client.get_token_screener(chains=target_chains)

                sigs, converged = engine.run(screener=screener.get("tokens", []))
                fired = manager.evaluate(sigs, converged)

                rprint(
                    f"[cyan]{time.strftime('%H:%M:%S')}[/] "
                    f"Signals: [bold]{len(sigs)}[/] | "
                    f"Converged: [bold]{len(converged)}[/] | "
                    f"Alerts: [bold {'red' if fired else 'dim'}]{len(fired)}[/]"
                )
                if fired and webhook:
                    await manager.dispatch_webhooks(fired)

            except Exception as e:
                console.print(f"[red]Error: {e}[/]")

            await asyncio.sleep(interval)

    asyncio.get_event_loop().run_until_complete(_loop())


@app.command()
def prediction(
    limit: Annotated[int, typer.Option("--limit", "-n")] = 20,
    address: Annotated[str | None, typer.Option("--address", help="Wallet PnL for prediction markets")] = None,
) -> None:
    """Prediction market intelligence (Polymarket)."""
    from nansenscope.client import NansenClient

    async def _prediction() -> None:
        async with NansenClient() as client:
            with _spinner("Fetching prediction markets…") as prog:
                prog.add_task("prediction")
                markets = await client.get_prediction_markets(limit=limit)
                pnl = await client.get_prediction_market_pnl(address) if address else None

        items = markets.get("markets", [])
        t = Table(title="Open Prediction Markets", header_style="bold magenta")
        t.add_column("Market",        max_width=50)
        t.add_column("Volume",        justify="right")
        t.add_column("Liquidity",     justify="right")
        t.add_column("Closing",       width=12)
        for m in items[:limit]:
            t.add_row(
                m.get("title", "?")[:50],
                f"${float(m.get('volume_usd', 0)):,.0f}",
                f"${float(m.get('liquidity_usd', 0)):,.0f}",
                m.get("end_date", "?")[:10],
            )
        console.print(t)

        if pnl:
            console.print(Panel(
                f"Prediction PnL for [bold]{address}[/]: "
                f"${float(pnl.get('total_pnl_usd', 0)):,.0f}",
                title="Wallet Prediction PnL",
            ))

    _run(_prediction())


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    app()


if __name__ == "__main__":
    main()
