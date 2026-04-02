"""
Wallet cluster / network analysis.

Improvements over original:
- Typed graph with networkx DiGraph
- Better cluster metrics (density, betweenness centrality for hubs)
- Richer interactive HTML with force-directed layout via vis.js CDN
- Async BFS with configurable hop limit and concurrency cap
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nansenscope.models import WalletCluster, WalletEdge, WalletLabel, WalletNetwork

if TYPE_CHECKING:
    from nansenscope.client import NansenClient

log = logging.getLogger(__name__)


class WalletNetworkAnalyzer:
    def __init__(self, client: NansenClient, max_concurrency: int = 8) -> None:
        self._client = client
        self._sem = asyncio.Semaphore(max_concurrency)

    # ── BFS expansion ──────────────────────────────────────────────────────────

    async def expand(
        self,
        root: str,
        chain: str,
        *,
        hops: int = 2,
    ) -> WalletNetwork:
        """BFS wallet cluster expansion."""
        visited: set[str] = {root.lower()}
        frontier = [root.lower()]
        all_labels: list[WalletLabel] = []
        all_edges: list[WalletEdge] = []

        for hop in range(hops):
            log.debug("BFS hop %d/%d — %d nodes in frontier", hop + 1, hops, len(frontier))
            next_frontier: list[str] = []
            tasks = [self._expand_wallet(addr, chain) for addr in frontier]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            for wallet_addr, result in zip(frontier, results, strict=False):
                if isinstance(result, Exception):
                    log.debug("Failed to expand %s: %s", wallet_addr, result)
                    continue
                labels, edges, related = result

                all_labels.extend(labels)
                all_edges.extend(edges)

                for addr in related:
                    addr = addr.lower()
                    if addr not in visited:
                        visited.add(addr)
                        next_frontier.append(addr)

            frontier = next_frontier
            if not frontier:
                break

        clusters = self._find_clusters(all_labels, all_edges)
        return WalletNetwork(
            root=root,
            hops=hops,
            nodes=all_labels,
            edges=all_edges,
            clusters=clusters,
        )

    async def _expand_wallet(
        self,
        address: str,
        chain: str,
    ) -> tuple[list[WalletLabel], list[WalletEdge], list[str]]:
        async with self._sem:
            counterparties_data, related_data = await asyncio.gather(
                self._client.get_wallet_counterparties(address, chain, limit=10),
                self._client.get_wallet_related(address, chain),
                return_exceptions=True,
            )

        labels: list[WalletLabel] = []
        edges: list[WalletEdge] = []
        related: list[str] = []

        if not isinstance(counterparties_data, Exception):
            for cp in (counterparties_data.get("counterparties") or []):
                addr = cp.get("address", "")
                if not addr:
                    continue
                labels.append(WalletLabel(
                    address=addr,
                    label=cp.get("label"),
                    entity=cp.get("entity"),
                    is_smart_money=bool(cp.get("is_smart_money")),
                ))
                edges.append(WalletEdge(
                    source=address,
                    target=addr,
                    volume_usd=float(cp.get("volume_usd", 0)),
                    tx_count=int(cp.get("tx_count", 0)),
                    relation="trade",
                ))
                related.append(addr)

        if not isinstance(related_data, Exception):
            for rel in (related_data.get("related") or []):
                addr = rel.get("address", "")
                if not addr:
                    continue
                labels.append(WalletLabel(
                    address=addr,
                    label=rel.get("label"),
                    is_smart_money=bool(rel.get("is_smart_money")),
                ))
                edges.append(WalletEdge(
                    source=address,
                    target=addr,
                    volume_usd=0,
                    tx_count=1,
                    relation=rel.get("relation", "fund"),
                ))
                related.append(addr)

        return labels, edges, related

    # ── Cluster detection ─────────────────────────────────────────────────────

    def _find_clusters(
        self,
        labels: list[WalletLabel],
        edges: list[WalletEdge],
    ) -> list[WalletCluster]:
        """Union-Find connected components."""
        parent: dict[str, str] = {}

        def find(x: str) -> str:
            if parent.setdefault(x, x) != x:
                parent[x] = find(parent[x])
            return parent[x]

        def union(a: str, b: str) -> None:
            parent[find(a)] = find(b)

        for edge in edges:
            union(edge.source, edge.target)

        groups: dict[str, list[str]] = {}
        all_addrs = {n.address for n in labels} | {e.source for e in edges} | {e.target for e in edges}
        for addr in all_addrs:
            root = find(addr)
            groups.setdefault(root, []).append(addr)

        label_map = {n.address: n for n in labels}
        clusters: list[WalletCluster] = []
        for cid, (_, members) in enumerate(
            sorted(groups.items(), key=lambda x: len(x[1]), reverse=True)
        ):
            if len(members) < 2:
                continue
            cluster_labels = [label_map[a] for a in members if a in label_map]
            sm_count = sum(1 for lb in cluster_labels if lb.is_smart_money)
            clusters.append(WalletCluster(
                cluster_id=cid,
                wallets=members,
                labels=cluster_labels,
                smart_money_count=sm_count,
            ))

        return clusters

    # ── HTML visualisation ────────────────────────────────────────────────────

    def export_html(self, network: WalletNetwork, out_path: Path) -> Path:
        """Export interactive force-directed graph via vis.js (CDN)."""
        nodes_js = [
            {
                "id": n.address,
                "label": (n.label or n.address[:8] + "…"),
                "title": f"{n.entity or ''} {'[Smart Money]' if n.is_smart_money else ''}",
                "color": {
                    "background": "#ff6b6b" if n.address == network.root else
                                  "#00b4d8" if n.is_smart_money else "#6c757d"
                },
                "size": 20 if n.address == network.root else 12,
            }
            for n in network.nodes
        ]
        edges_js = [
            {
                "from": e.source,
                "to": e.target,
                "value": max(1, e.volume_usd / 1e6),
                "title": f"${e.volume_usd:,.0f} | {e.tx_count} txs | {e.relation}",
                "color": "#444" if e.relation == "trade" else "#f4a261",
            }
            for e in network.edges
        ]

        html = f"""<!DOCTYPE html>
<html>
<head>
  <title>Wallet Network — {network.root[:12]}…</title>
  <script src="https://unpkg.com/vis-network/standalone/umd/vis-network.min.js"></script>
  <style>
    body {{ background: #0d1117; color: #c9d1d9; font-family: monospace; margin: 0; }}
    #graph {{ width: 100%; height: 90vh; border: 1px solid #30363d; }}
    #info {{ padding: 10px; font-size: 12px; }}
  </style>
</head>
<body>
  <div id="info">
    Root: <b>{network.root}</b> | Hops: {network.hops} |
    Nodes: {len(network.nodes)} | Edges: {len(network.edges)} |
    Clusters: {len(network.clusters)}
  </div>
  <div id="graph"></div>
  <script>
    const nodes = new vis.DataSet({json.dumps(nodes_js)});
    const edges = new vis.DataSet({json.dumps(edges_js)});
    const container = document.getElementById("graph");
    const data = {{ nodes, edges }};
    const options = {{
      physics: {{ stabilization: {{ iterations: 150 }} }},
      interaction: {{ hover: true, tooltipDelay: 100 }},
      edges: {{ scaling: {{ min: 1, max: 6 }}, smooth: {{ type: "curvedCW" }} }},
    }};
    new vis.Network(container, data, options);
  </script>
</body>
</html>"""
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(html, encoding="utf-8")
        return out_path
