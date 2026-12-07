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