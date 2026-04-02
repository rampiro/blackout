"""
Chart generation with Plotly.

6 chart types (vs 5 in original) + new: Signal radar chart.
All charts use cfg.chart_template and write PNG + interactive HTML.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from nansenscope.config import cfg
from nansenscope.models import ConvergedSignal, Signal

log = logging.getLogger(__name__)

try:
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    _PLOTLY = True
except ImportError:
    _PLOTLY = False
    log.warning("plotly not installed — chart generation disabled")


def _check_plotly() -> None:
    if not _PLOTLY:
        raise ImportError("Install plotly and kaleido: pip install plotly kaleido")


def _save(fig: Any, name: str, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / f"{name}.html"
    png_path  = out_dir / f"{name}.png"
    fig.write_html(str(html_path))
    try:
        fig.write_image(str(png_path), width=cfg.chart_width, height=cfg.chart_height)
    except Exception as e:
        log.warning("PNG export failed (%s) — HTML only", e)
    return html_path, png_path


# ── 1. Net-flow heatmap ───────────────────────────────────────────────────────

def flow_heatmap(
    flows_by_chain: dict[str, dict[str, Any]],
    out_dir: Path,
) -> tuple[Path, Path]:
    _check_plotly()

    chains   = list(flows_by_chain.keys())
    inflows  = [flows_by_chain[c].get("inflow_usd",  0) / 1e6 for c in chains]
    outflows = [-flows_by_chain[c].get("outflow_usd", 0) / 1e6 for c in chains]
    nets     = [flows_by_chain[c].get("netflow_usd",  0) / 1e6 for c in chains]

    fig = go.Figure()
    fig.add_bar(name="Inflow ($M)",  x=chains, y=inflows,  marker_color="#00b4d8")
    fig.add_bar(name="Outflow ($M)", x=chains, y=outflows, marker_color="#e63946")
    fig.add_scatter(
        name="Net ($M)", x=chains, y=nets,
        mode="lines+markers",
        line=dict(color="#ffd166", width=2),
        marker=dict(size=8),
    )
    fig.update_layout(
        title="Cross-Chain Capital Flows (24h)",
        barmode="overlay",
        template=cfg.chart_template,
        xaxis_title="Chain",
        yaxis_title="Volume ($M)",
    )
    return _save(fig, "flow_heatmap", out_dir)


# ── 2. Signal score timeline ──────────────────────────────────────────────────

def signal_timeline(signals: list[Signal], out_dir: Path) -> tuple[Path, Path]:
    _check_plotly()

    type_groups: dict[str, list[Signal]] = {}
    for s in signals:
        type_groups.setdefault(str(s.type), []).append(s)

    colour_map = {
        "netflow":      "#00b4d8",
        "dex_trade":    "#ffd166",
        "accumulation": "#06d6a0",
        "exit":         "#e63946",
        "screener":     "#a8dadc",
        "dca":          "#457b9d",
        "convergence":  "#f4a261",
    }

    fig = go.Figure()
    for stype, grp in type_groups.items():
        grp_sorted = sorted(grp, key=lambda s: s.detected_at)
        fig.add_scatter(
            name=stype,
            x=[s.detected_at for s in grp_sorted],
            y=[s.score for s in grp_sorted],
            mode="lines+markers",
            marker=dict(size=8),
            line=dict(color=colour_map.get(stype, "#ffffff")),
            hovertemplate="%{text}<extra></extra>",
            text=[s.description for s in grp_sorted],
        )

    fig.update_layout(
        title="Signal Scores Over Time",
        template=cfg.chart_template,
        xaxis_title="Time",
        yaxis=dict(title="Score (0–100)", range=[0, 105]),
    )
    return _save(fig, "signal_timeline", out_dir)


# ── 3. Chain comparison bar ───────────────────────────────────────────────────

def chain_comparison(
    flows_by_chain: dict[str, dict[str, Any]],
    out_dir: Path,
) -> tuple[Path, Path]:
    _check_plotly()

    chains = sorted(
        flows_by_chain,
        key=lambda c: abs(flows_by_chain[c].get("netflow_usd", 0)),
        reverse=True,
    )[:12]
    nets = [flows_by_chain[c].get("netflow_usd", 0) / 1e6 for c in chains]
    colours = ["#06d6a0" if n >= 0 else "#e63946" for n in nets]

    fig = go.Figure(go.Bar(
        x=chains,
        y=nets,
        marker_color=colours,
        text=[f"${n:+.1f}M" for n in nets],
        textposition="outside",
    ))
    fig.update_layout(
        title="Net Flow by Chain ($M) — Top 12",
        template=cfg.chart_template,
        xaxis_title="Chain",
        yaxis_title="Net Flow ($M)",
    )
    return _save(fig, "chain_comparison", out_dir)


# ── 4. Wallet holdings treemap ────────────────────────────────────────────────

def wallet_treemap(
    holdings: list[dict[str, Any]],
    address: str,
    out_dir: Path,
) -> tuple[Path, Path]:
    _check_plotly()

    labels  = [h.get("symbol", "?") for h in holdings]
    values  = [float(h.get("value_usd", 0)) for h in holdings]
    parents = ["" for _ in holdings]

    fig = go.Figure(go.Treemap(
        labels=labels,
        values=values,
        parents=parents,
        texttemplate="%{label}<br>$%{value:,.0f}",
        marker_colorscale="Blues",
    ))
    fig.update_layout(
        title=f"Wallet Portfolio — {address[:12]}...",
        template=cfg.chart_template,
    )
    return _save(fig, f"wallet_treemap_{address[:8]}", out_dir)


# ── 5. Signal radar chart (NEW vs original) ───────────────────────────────────

def signal_radar(
    signals: list[Signal],
    converged: list[ConvergedSignal],
    out_dir: Path,
) -> tuple[Path, Path]:
    """
    Radar chart showing coverage across signal type dimensions.
    Each axis = max score across all signals of that type.
    """
    _check_plotly()

    from nansenscope.models import SignalType
    categories = [t.value for t in SignalType]

    by_type: dict[str, float] = {t: 0.0 for t in categories}
    for s in signals:
        key = str(s.type)
        by_type[key] = max(by_type[key], s.score)

    values = [by_type[c] for c in categories] + [by_type[categories[0]]]  # close polygon
    cats   = categories + [categories[0]]

    fig = go.Figure(go.Scatterpolar(
        r=values,
        theta=cats,
        fill="toself",
        fillcolor="rgba(0,180,216,0.3)",
        line_color="#00b4d8",
        name="Signal Coverage",
    ))
    fig.update_layout(
        title="Signal Coverage Radar",
        polar=dict(radialaxis=dict(visible=True, range=[0, 100])),
        template=cfg.chart_template,
    )
    return _save(fig, "signal_radar", out_dir)


# ── 6. Perps open interest ────────────────────────────────────────────────────

def perps_oi_chart(
    perps_data: list[dict[str, Any]],
    out_dir: Path,
) -> tuple[Path, Path]:
    _check_plotly()

    assets = [d.get("asset", "?") for d in perps_data[:15]]
    longs  = [float(d.get("long_usd",  0)) / 1e6 for d in perps_data[:15]]
    shorts = [float(d.get("short_usd", 0)) / 1e6 for d in perps_data[:15]]

    fig = go.Figure()
    fig.add_bar(name="Long OI ($M)",  x=assets, y=longs,  marker_color="#06d6a0")
    fig.add_bar(name="Short OI ($M)", x=assets, y=shorts, marker_color="#e63946")
    fig.update_layout(
        title="Hyperliquid Perps Open Interest",
        barmode="group",
        template=cfg.chart_template,
        xaxis_title="Asset",
        yaxis_title="OI ($M)",
    )
    return _save(fig, "perps_oi", out_dir)
