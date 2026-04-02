"""
Report generation — Markdown + optional Claude AI synthesis.

Improvement over original: real Anthropic SDK integration with
structured prompt → returns narrative intelligence briefing.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from nansenscope.config import cfg
from nansenscope.models import Alert, ConvergedSignal, Signal

log = logging.getLogger(__name__)


# ── AI synthesis ──────────────────────────────────────────────────────────────

async def synthesise_with_claude(
    signals: list[Signal],
    converged: list[ConvergedSignal],
    alerts: list[Alert],
    extra_context: str = "",
) -> str:
    """
    Call Claude via Anthropic SDK to generate a narrative intelligence briefing.
    Falls back to a rule-based summary if anthropic key is not set.
    """
    if not cfg.anthropic_api_key:
        return _rule_based_synthesis(signals, converged, alerts)

    try:
        import anthropic

        client = anthropic.AsyncAnthropic(api_key=cfg.anthropic_api_key)

        # Build structured prompt
        signal_lines = "\n".join(
            f"- [{s.severity}] {s.description} (score={s.score:.0f}, chain={s.chain})"
            for s in signals[:20]
        )
        convergence_lines = "\n".join(
            f"- {c.summary}"
            for c in converged[:5]
        )
        alert_lines = "\n".join(
            f"- [{a.severity}] {a.title}: {a.body[:100]}"
            for a in alerts[:5]
        )

        prompt = f"""You are a senior on-chain analyst. Based on the following real-time blockchain intelligence data, write a concise market briefing (3–4 paragraphs).

## Raw Signals (top 20)
{signal_lines or "No signals detected."}

## Converged Signals
{convergence_lines or "No convergence detected."}

## Active Alerts
{alert_lines or "No active alerts."}

{f"## Additional Context{chr(10)}{extra_context}" if extra_context else ""}

Write your briefing in a professional tone. Focus on:
1. Overall market posture (risk-on / risk-off)
2. Key chains or tokens drawing smart money attention
3. Warning signals or exit patterns
4. Actionable takeaways for a sophisticated investor

Be direct. Cite specific chains/tokens/scores from the data. Do NOT make up numbers not in the data above."""

        message = await client.messages.create(
            model="claude-opus-4-6",
            max_tokens=1024,
            messages=[{"role": "user", "content": prompt}],
        )
        return message.content[0].text  # type: ignore[index]

    except Exception as e:
        log.warning("Claude synthesis failed: %s — falling back to rule-based", e)
        return _rule_based_synthesis(signals, converged, alerts)


def _rule_based_synthesis(
    signals: list[Signal],
    converged: list[ConvergedSignal],
    alerts: list[Alert],
) -> str:
    from nansenscope.models import SignalType

    lines: list[str] = ["## Intelligence Briefing (auto-generated)\n"]

    if not signals:
        lines.append("No significant signals detected in this scan period.\n")
        return "\n".join(lines)

    # Count signal directions
    bullish = sum(1 for s in signals if s.type in (SignalType.ACCUMULATION, SignalType.DCA))
    bearish = sum(1 for s in signals if s.type == SignalType.EXIT)
    posture = "BULLISH" if bullish > bearish else "BEARISH" if bearish > bullish else "NEUTRAL"

    lines.append(f"Overall market posture: **{posture}** ({bullish} buy signals, {bearish} exit signals)\n")

    if converged:
        top = converged[0]
        lines.append(
            f"Strongest convergence: **{top.token or 'chain-wide'}** on {top.chain} "
            f"(score={top.composite_score:.0f}, {top.unique_signal_types} signal types)\n"
        )

    if alerts:
        lines.append(f"**{len(alerts)} alert(s) triggered:** " + ", ".join(a.rule_name for a in alerts) + "\n")

    # Top signal per chain
    chain_top: dict[str, Signal] = {}
    for s in signals:
        if s.chain not in chain_top or s.score > chain_top[s.chain].score:
            chain_top[s.chain] = s
    if chain_top:
        lines.append("\n**Top signal per chain:**")
        for chain, sig in sorted(chain_top.items(), key=lambda x: x[1].score, reverse=True)[:5]:
            lines.append(f"- {chain}: {sig.description} (score={sig.score:.0f})")

    return "\n".join(lines)


# ── Markdown report builder ───────────────────────────────────────────────────

class ReportBuilder:
    def __init__(self, out_dir: Path | None = None) -> None:
        self._out = Path(out_dir or cfg.output_dir)

    def build(
        self,
        signals: list[Signal],
        converged: list[ConvergedSignal],
        alerts: list[Alert],
        flows: dict[str, Any] | None = None,
        ai_synthesis: str | None = None,
        chart_paths: dict[str, Path] | None = None,
    ) -> Path:
        now = datetime.utcnow()
        lines: list[str] = [
            f"# NansenScope Pro — Intelligence Report",
            f"*Generated: {now.strftime('%Y-%m-%d %H:%M UTC')}*\n",
            "---\n",
        ]

        # AI / synthesis section
        if ai_synthesis:
            lines += [ai_synthesis, "\n---\n"]

        # Summary stats
        lines += [
            "## Summary",
            f"| Metric | Value |",
            f"|--------|-------|",
            f"| Total Signals | {len(signals)} |",
            f"| Converged Clusters | {len(converged)} |",
            f"| Active Alerts | {len(alerts)} |",
            f"| Chains Covered | {len({s.chain for s in signals})} |",
            "",
        ]

        # Alerts
        if alerts:
            lines.append("## Active Alerts\n")
            for alert in alerts:
                lines += [
                    f"### [{alert.severity}] {alert.title}",
                    f"*Triggered: {alert.triggered_at.strftime('%H:%M UTC')}*",
                    "",
                    alert.body,
                    "",
                ]

        # Converged signals
        if converged:
            lines.append("## Convergence Clusters\n")
            lines += ["| Token | Chain | Score | Types | Summary |", "|-------|-------|-------|-------|---------|"]
            for c in converged[:10]:
                lines.append(
                    f"| {c.token or '—'} | {c.chain} | {c.composite_score:.0f} "
                    f"| {c.unique_signal_types} | {c.summary[:60]} |"
                )
            lines.append("")

        # Top signals table
        if signals:
            lines.append("## Top Signals\n")
            lines += ["| Severity | Type | Chain | Score | Description |", "|----------|------|-------|-------|-------------|"]
            for sig in signals[:25]:
                lines.append(
                    f"| {sig.severity} | {sig.type} | {sig.chain} "
                    f"| {sig.score:.0f} | {sig.description[:80]} |"
                )
            lines.append("")

        # Chain flows
        if flows:
            lines.append("## Chain Flows\n")
            lines += ["| Chain | Inflow | Outflow | Net |", "|-------|--------|---------|-----|"]
            for chain, d in sorted(flows.items(), key=lambda x: abs(x[1].get("netflow_usd", 0)), reverse=True)[:10]:
                inflow  = d.get("inflow_usd",  0) / 1e6
                outflow = d.get("outflow_usd", 0) / 1e6
                net     = d.get("netflow_usd", 0) / 1e6
                lines.append(f"| {chain} | ${inflow:.1f}M | ${outflow:.1f}M | ${net:+.1f}M |")
            lines.append("")

        # Charts
        if chart_paths:
            lines.append("## Charts\n")
            for name, path in chart_paths.items():
                lines.append(f"- [{name}]({path})")
            lines.append("")

        # Footer
        lines += [
            "---",
            f"*Report generated by NansenScope Pro v1.0 — powered by Nansen + Claude AI*",
        ]

        report_path = self._out / f"report_{now.strftime('%Y%m%d_%H%M')}.md"
        self._out.mkdir(parents=True, exist_ok=True)
        report_path.write_text("\n".join(lines), encoding="utf-8")
        return report_path
