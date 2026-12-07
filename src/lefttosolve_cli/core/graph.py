"""Pure knowledge-graph summarisation and frontier scoring (zero I/O).

Everything here consumes already-parsed boundary models and returns frozen
value objects or plain dictionaries: no HTTP, no filesystem, no Typer, so the
rules can be checked on a fixture without touching the network.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from lefttosolve_cli.schemas import (
    FrontierItem,
    GraphLink,
    GraphNode,
    NeighborGraph,
    SearchHit,
)

type NodeId = str | int


@dataclass(frozen=True, slots=True)
class NeighborhoodSummary:
    """One bounded multi-hop view around a node.

    Attributes:
        center: the normalised id the walk started from.
        layers: ``(hop, node ids)`` pairs, hop 0 first.
        node_count: distinct nodes reached inside *max_hops*.
        edge_count: edges whose two ends were both reached.
        by_kind: edge count per relation kind.
        top_hubs: the most connected reached nodes, ``(id, degree)``.
    """

    center: str
    layers: tuple[tuple[int, tuple[str, ...]], ...]
    node_count: int
    edge_count: int
    by_kind: dict[str, int]
    top_hubs: tuple[tuple[str, int], ...]

    def to_toon(self) -> dict[str, Any]:
        """Render the summary as a TOON-ready document."""
        return {
            "center": self.center,
            "node_count": self.node_count,
            "edge_count": self.edge_count,
            "by_kind": self.by_kind,
            "layers": [{"hop": hop, "nodes": list(nodes)} for hop, nodes in self.layers],
            "top_hubs": [{"id": node, "degree": degree} for node, degree in self.top_hubs],
        }


def _key(node_id: NodeId) -> str:
    """Normalise an id so an int decl id and its string form compare equal."""
    return str(node_id)


def build_adjacency(
    links: Iterable[GraphLink],
    *,
    directed: bool = False,
) -> dict[str, list[tuple[str, str]]]:
    """Turn graph links into an adjacency map.

    Args:
        links: source/target/kind edges.
        directed: follow source -> target only when true; both ways otherwise.

    Returns:
        ``{node: [(neighbour, kind), ...]}`` with one entry per direction.
    """
    adjacency: dict[str, list[tuple[str, str]]] = {}
    for link in links:
        source, target = _key(link.source), _key(link.target)
        adjacency.setdefault(source, []).append((target, link.kind))
        if not directed:
            adjacency.setdefault(target, []).append((source, link.kind))
        else:
            adjacency.setdefault(target, [])
    return adjacency


def neighborhood_layers(
    adjacency: Mapping[str, Sequence[tuple[str, str]]],
    center: NodeId,
    *,
    max_hops: int = 2,
) -> dict[int, list[str]]:
    """Breadth-first walk from *center*, returning node ids per hop."""
    start = _key(center)
    layers: dict[int, list[str]] = {0: [start]}
    seen = {start}
    queue: deque[tuple[str, int]] = deque([(start, 0)])
    while queue:
        node, hop = queue.popleft()
        if hop >= max_hops:
            continue
        for neighbour, _kind in adjacency.get(node, ()):
            if neighbour in seen:
                continue
            seen.add(neighbour)
            layers.setdefault(hop + 1, []).append(neighbour)
            queue.append((neighbour, hop + 1))
    return layers


def shortest_path(
    links: Iterable[GraphLink],
    source: NodeId,
    target: NodeId,
    *,
    directed: bool = False,
) -> list[str] | None:
    """Shortest node path between two ids, or ``None`` when disconnected."""
    adjacency = build_adjacency(links, directed=directed)
    start, goal = _key(source), _key(target)
    if start == goal:
        return [start]
    parents: dict[str, str | None] = {start: None}
    queue: deque[str] = deque([start])
    while queue:
        node = queue.popleft()
        for neighbour, _kind in adjacency.get(node, ()):
            if neighbour in parents:
                continue
            parents[neighbour] = node
            if neighbour == goal:
                path: list[str] = [goal]
                cursor = goal
                while (parent := parents[cursor]) is not None:
                    path.append(parent)
                    cursor = parent
                return list(reversed(path))
            queue.append(neighbour)
    return None


def summarize_neighborhood(
    nodes: Sequence[GraphNode] | Sequence[SearchHit],
    links: Sequence[GraphLink],
    center: NodeId,
    *,
    max_hops: int = 2,
    top_hubs: int = 5,
) -> NeighborhoodSummary:
    """Summarise the bounded neighbourhood of *center*.

    Args:
        nodes: known nodes, used for labels only (ids are always kept).
        links: graph edges.
        center: the node to walk from.
        max_hops: how far the walk may go.
        top_hubs: how many hubs to keep.

    Returns:
        A frozen :class:`NeighborhoodSummary`.
    """
    adjacency = build_adjacency(links)
    layers = neighborhood_layers(adjacency, center, max_hops=max_hops)
    reached = {node for group in layers.values() for node in group}
    kept_links = [
        link
        for link in links
        if _key(link.source) in reached and _key(link.target) in reached
    ]
    by_kind: dict[str, int] = {}
    for link in kept_links:
        by_kind[link.kind or "unknown"] = by_kind.get(link.kind or "unknown", 0) + 1
    degrees = {node: len(adjacency.get(node, ())) for node in reached}
    hubs = tuple(
        sorted(degrees.items(), key=lambda pair: (-pair[1], pair[0]))[:top_hubs]
    )
    return NeighborhoodSummary(
        center=_key(center),
        layers=tuple((hop, tuple(sorted(group))) for hop, group in sorted(layers.items())),
        node_count=len(reached),
        edge_count=len(kept_links),
        by_kind=by_kind,
        top_hubs=hubs,
    )


def neighbor_edges(graph: NeighborGraph) -> list[GraphLink]:
    """Flatten a ``/api/neighbors`` payload into typed edges.

    The relation names mirror the API sections, so a summary can tell
    ``uses`` (dependencies) from ``usedBy`` (dependents).
    """
    center = graph.decl.id
    edges: list[GraphLink] = []
    for hit in graph.uses:
        edges.append(GraphLink(source=center, target=hit.id, kind="uses"))
    for hit in graph.used_by:
        edges.append(GraphLink(source=hit.id, target=center, kind="usedBy"))
    for hit in graph.proved_by:
        edges.append(GraphLink(source=hit.id, target=center, kind="provedBy"))
    for hit in graph.reduced_by:
        edges.append(GraphLink(source=hit.id, target=center, kind="reducedBy"))
    return edges


def summarize_neighbor_graph(
    graph: NeighborGraph,
    *,
    max_hops: int = 2,
    top_hubs: int = 5,
) -> NeighborhoodSummary:
    """Summarise a declaration's one-hop neighbour payload as a graph."""
    nodes: list[SearchHit] = [graph.decl, *graph.uses, *graph.used_by]
    return summarize_neighborhood(
        nodes, neighbor_edges(graph), graph.decl.id, max_hops=max_hops, top_hubs=top_hubs
    )


def _progress_counts(progress: Any) -> tuple[int, int]:
    """Read (open, solved) from a mapping or a typed progress model."""
    if isinstance(progress, Mapping):
        return int(progress.get("open", 0) or 0), int(progress.get("solved", 0) or 0)
    return int(getattr(progress, "open", 0) or 0), int(getattr(progress, "solved", 0) or 0)


def score_frontier(item: FrontierItem) -> float:
    """Score one frontier entry: higher means closer and more actionable.

    The weights encode the atlas' own question: a ready leaf is worth far
    more than an extra open leaf costs, an almost-closed problem beats a
    barely-started one, and activity only breaks ties.
    """
    open_needed = max(item.open_needed, 0)
    ready = max(item.ready, 0)
    activity = max(item.activity, 0)
    open_count, solved_count = _progress_counts(item.progress)
    total = open_count + solved_count
    completion = solved_count / total if total else 0.0
    score = ready * 100.0 - open_needed * 10.0 + completion * 25.0 + math.log1p(activity)
    if item.settled:
        score += 50.0
    if item.disproved:
        score -= 20.0
    return round(score, 3)


def frontier_reason(item: FrontierItem) -> str:
    """One short line explaining a frontier entry's rank."""
    bits: list[str] = []
    if item.ready:
        bits.append(f"{item.ready} ready leaf(s)")
    bits.append(f"{item.open_needed} open needed")
    open_count, solved_count = _progress_counts(item.progress)
    if open_count or solved_count:
        bits.append(f"{solved_count}/{open_count + solved_count} solved")
    if item.settled:
        bits.append("settled")
    if item.disproved:
        bits.append("disproved")
    return ", ".join(bits)


def rank_frontier(
    items: Sequence[FrontierItem],
    *,
    limit: int | None = None,
    ready_only: bool = False,
) -> list[FrontierItem]:
    """Order frontier entries by descending score, deterministically.

    Args:
        items: entries to rank.
        limit: keep at most this many.
        ready_only: drop entries without a ready leaf.

    Returns:
        The ranked entries.
    """
    eligible = [item for item in items if item.ready > 0 or not ready_only]
    ranked = sorted(eligible, key=lambda item: (-score_frontier(item), item.problem_id))
    return ranked[:limit] if limit is not None else ranked


def _filter_links(
    links: Iterable[GraphLink],
    edge_kinds: Iterable[str] | None = None,
) -> list[GraphLink]:
    """Filter links cleanly when restricted to a set of edge kinds."""
    allowed = {k.strip().lower() for k in edge_kinds if k and k.strip()} if edge_kinds else None
    kept: list[GraphLink] = []
    for link in links:
        src, dst = _key(link.source), _key(link.target)
        if not src or not dst:
            continue
        if allowed is not None and (link.kind or "").lower() not in allowed:
            continue
        kept.append(link)
    return kept


def _node_meta_map(
    nodes: Sequence[GraphNode] | Sequence[SearchHit] | Iterable[GraphNode],
) -> dict[str, dict[str, Any]]:
    """Index node metadata by normalised string id for fast TOON projection."""
    meta: dict[str, dict[str, Any]] = {}
    for item in nodes:
        nid = _key(item.id)
        if isinstance(item, GraphNode):
            meta[nid] = {
                "label": item.label or nid,
                "kind": item.kind or item.type or "~",
                "status": item.status or "~",
                "problem": item.problem_id or "~",
                "weight": float(item.weight),
            }
        else:
            meta[nid] = {
                "label": item.name or nid,
                "kind": item.kind or "~",
                "status": item.status or "~",
                "problem": item.problem_id or "~",
                "weight": 1.0,
            }
    return meta


def ppr_kernel(
    links: Iterable[GraphLink],
    seeds: Sequence[NodeId],
    *,
    gamma: float = 0.5,
    iterations: int = 12,
    hub_penalty: float = 0.5,
    directed: bool = False,
    edge_kinds: Iterable[str] | None = None,
) -> dict[str, float]:
    """Multi-scale Personalized PageRank resolvent kernel ``(1-gamma)(I-gamma S)^-1 e_seeds``.

    Acts as a graph Gaussian kernel whose bandwidth ``gamma`` trades sharp
    1-hop locality against broader multi-hop diffusion while ``hub_penalty``
    dampens high-degree super-hubs.
    """
    seed_list = list(dict.fromkeys(_key(s) for s in seeds if _key(s)))
    if not seed_list:
        return {}
    clamped_gamma = min(max(gamma, 0.05), 0.95)
    clamped_penalty = min(max(hub_penalty, 0.0), 1.0)
    filtered = _filter_links(links, edge_kinds)
    adj = build_adjacency(filtered, directed=directed)
    for seed in seed_list:
        adj.setdefault(seed, [])

    degrees = {node: max(float(len(nbrs)), 1.0) for node, nbrs in adj.items()}
    inv_seed = 1.0 / len(seed_list)
    teleport = {seed: inv_seed for seed in seed_list}
    scores: dict[str, float] = dict(teleport)

    transitions: dict[str, list[tuple[str, float]]] = {}
    for node, nbrs in adj.items():
        if not nbrs:
            transitions[node] = []
            continue
        raw: list[tuple[str, float]] = []
        total = 0.0
        for dst, _kind in nbrs:
            damp = 1.0 / (degrees.get(dst, 1.0) ** clamped_penalty)
            raw.append((dst, damp))
            total += damp
        transitions[node] = [(dst, w / total) for dst, w in raw] if total > 0.0 else []

    for _ in range(max(1, iterations)):
        nxt: dict[str, float] = {
            node: (1.0 - clamped_gamma) * teleport.get(node, 0.0) for node in adj
        }
        dangling = 0.0
        for node, mass in scores.items():
            if mass <= 0.0:
                continue
            outs = transitions.get(node, ())
            if not outs:
                dangling += mass
                continue
            step = clamped_gamma * mass
            for dst, prob in outs:
                nxt[dst] = nxt.get(dst, 0.0) + step * prob
        if dangling > 0.0:
            bonus = clamped_gamma * dangling * inv_seed
            for seed in seed_list:
                nxt[seed] = nxt.get(seed, 0.0) + bonus
        scores = nxt
    return scores


def k_hop_walk(
    links: Iterable[GraphLink],
    nodes: Sequence[GraphNode] | Sequence[SearchHit] | Iterable[GraphNode],
    seeds: Sequence[NodeId],
    *,
    max_hops: int = 2,
    gamma: float = 0.5,
    limit: int = 15,
    offset: int = 0,
    hub_penalty: float = 0.5,
    edge_kinds: Iterable[str] | None = None,
    exclude_seeds: bool = False,
    directed: bool = False,
) -> dict[str, Any]:
    """Run a bounded k-hop walk ranked by PPR kernel score for compact TOON output."""
    seed_list = list(dict.fromkeys(_key(s) for s in seeds if _key(s)))
    filtered = _filter_links(links, edge_kinds)
    adj = build_adjacency(filtered, directed=directed)
    meta = _node_meta_map(nodes)

    hops: dict[str, int] = {}
    parents: dict[str, tuple[str, str]] = {}
    queue: deque[str] = deque()
    for seed in seed_list:
        if seed not in hops:
            hops[seed] = 0
            parents[seed] = ("~", "seed")
            queue.append(seed)
    while queue:
        node = queue.popleft()
        hop = hops[node]
        if hop >= max(0, max_hops):
            continue
        for nbr, kind in adj.get(node, ()):
            if nbr in hops:
                continue
            hops[nbr] = hop + 1
            parents[nbr] = (node, kind or "~")
            queue.append(nbr)

    scores = ppr_kernel(
        filtered,
        seed_list,
        gamma=gamma,
        hub_penalty=hub_penalty,
        directed=directed,
    )
    seed_set = set(seed_list)
    reached = [n for n in hops if not (exclude_seeds and n in seed_set)]
    reached.sort(key=lambda n: (0 if n in seed_set else 1, -scores.get(n, 0.0), hops[n], n))

    page_ids = reached[offset : offset + max(1, limit)]
    by_hop: dict[str, int] = {}
    for nid in reached:
        k = str(hops[nid])
        by_hop[k] = by_hop.get(k, 0) + 1

    reached_set = set(hops)
    by_kind: dict[str, int] = {}
    edge_count = 0
    for link in filtered:
        if _key(link.source) in reached_set and _key(link.target) in reached_set:
            edge_count += 1
            k = link.kind or "unknown"
            by_kind[k] = by_kind.get(k, 0) + 1

    rows = []
    for nid in page_ids:
        info = meta.get(nid, {})
        via_from, via_kind = parents.get(nid, ("~", "~"))
        rows.append(
            {
                "id": nid,
                "hop": hops[nid],
                "score": round(scores.get(nid, 0.0), 5),
                "degree": len(adj.get(nid, ())),
                "via_kind": via_kind,
                "via_from": via_from,
                "kind": info.get("kind", "~"),
                "status": info.get("status", "~"),
                "label": info.get("label", nid),
                "problem": info.get("problem", "~"),
            }
        )

    return {
        "seeds": seed_list,
        "gamma": round(gamma, 3),
        "max_hops": max_hops,
        "reached": len(reached),
        "shown": len(rows),
        "omitted": max(0, len(reached) - (offset + len(rows))),
        "edge_count": edge_count,
        "by_hop": by_hop,
        "by_kind": by_kind,
        "nodes": rows,
    }


def shortest_path_steps(
    links: Iterable[GraphLink],
    nodes: Sequence[GraphNode] | Sequence[SearchHit] | Iterable[GraphNode],
    source: NodeId,
    target: NodeId,
    *,
    edge_kinds: Iterable[str] | None = None,
    directed: bool = False,
) -> dict[str, Any]:
    """Find a shortest typed path between two graph nodes."""
    src, dst = _key(source), _key(target)
    meta = _node_meta_map(nodes)
    if src == dst:
        return {"source": src, "target": dst, "found": True, "hops": 0, "steps": []}

    filtered = _filter_links(links, edge_kinds)
    adj = build_adjacency(filtered, directed=directed)
    parents: dict[str, tuple[str, str]] = {}
    seen = {src}
    queue: deque[str] = deque([src])
    while queue:
        node = queue.popleft()
        for nbr, kind in adj.get(node, ()):
            if nbr in seen:
                continue
            seen.add(nbr)
            parents[nbr] = (node, kind or "~")
            if nbr == dst:
                steps: list[dict[str, str]] = []
                cur = dst
                while cur in parents:
                    prev, edge_kind = parents[cur]
                    steps.append(
                        {
                            "from": prev,
                            "to": cur,
                            "kind": edge_kind,
                            "from_label": meta.get(prev, {}).get("label", prev),
                            "to_label": meta.get(cur, {}).get("label", cur),
                        }
                    )
                    cur = prev
                steps.reverse()
                return {
                    "source": src,
                    "target": dst,
                    "found": True,
                    "hops": len(steps),
                    "steps": steps,
                }
            queue.append(nbr)
    return {"source": src, "target": dst, "found": False, "hops": 0, "steps": []}


def salient_landmarks(
    links: Iterable[GraphLink],
    nodes: Sequence[GraphNode] | Iterable[GraphNode],
    *,
    limit: int = 15,
    bridge_bonus: float = 2.0,
) -> list[dict[str, Any]]:
    """Rank global salient hubs and cross-domain bridges across a graph page."""
    filtered = _filter_links(links, edge_kinds=None)
    adj = build_adjacency(filtered, directed=False)
    meta = _node_meta_map(nodes)
    all_ids = set(adj) | set(meta)

    scored: list[dict[str, Any]] = []
    for nid in all_ids:
        nbrs = adj.get(nid, ())
        degree = len(nbrs)
        info = meta.get(nid, {})
        group = str(info.get("problem", ""))
        weight = float(info.get("weight", 1.0))
        cross_degree = 0
        for nbr_id, kind in nbrs:
            nbr_group = str(meta.get(nbr_id, {}).get("problem", ""))
            is_cross_kind = (kind or "").lower() in {"cross", "shared", "variant", "portal"}
            is_cross_group = bool(group and group != "~" and nbr_group and nbr_group != "~" and group != nbr_group)
            if is_cross_kind or is_cross_group:
                cross_degree += 1
        score = degree + bridge_bonus * cross_degree + (weight**0.5 if weight > 1 else 0.0)
        if cross_degree > 0 and cross_degree * 2 >= max(degree, 1):
            role = "bridge"
        elif degree >= 3 or weight >= 10:
            role = "hub"
        else:
            role = "leaf"
        scored.append(
            {
                "id": nid,
                "role": role,
                "score": round(score, 3),
                "degree": degree,
                "cross_degree": cross_degree,
                "weight": int(weight) if weight.is_integer() else round(weight, 2),
                "kind": info.get("kind", "~"),
                "status": info.get("status", "~"),
                "label": info.get("label", nid),
                "problem": info.get("problem", "~"),
            }
        )
    scored.sort(key=lambda row: (-row["score"], -row["degree"], str(row["id"])))
    return scored[: max(1, limit)]