"""Functional core: pure transforms shared by every CLI command.

Nothing in this package performs I/O: adapters fetch and parse, the core
decides and formats, the CLI shell prints. That split is what lets the rules
be checked without a network or a terminal.
"""

from lefttosolve_cli.core.formatting import (
    UNTRUSTED_BEGIN,
    UNTRUSTED_END,
    bounded_page,
    copy_block,
    credit_line,
    join_fields,
    next_chunk_command,
    pagination_envelope,
    progress_line,
    sanitize_untrusted,
    truncate,
    wrap_untrusted,
)
from lefttosolve_cli.core.graph import (
    NeighborhoodSummary,
    build_adjacency,
    frontier_reason,
    k_hop_walk,
    neighbor_edges,
    neighborhood_layers,
    ppr_kernel,
    rank_frontier,
    salient_landmarks,
    score_frontier,
    shortest_path,
    shortest_path_steps,
    summarize_neighbor_graph,
    summarize_neighborhood,
)

__all__ = [
    "UNTRUSTED_BEGIN",
    "UNTRUSTED_END",
    "NeighborhoodSummary",
    "bounded_page",
    "build_adjacency",
    "copy_block",
    "credit_line",
    "frontier_reason",
    "join_fields",
    "k_hop_walk",
    "neighbor_edges",
    "neighborhood_layers",
    "next_chunk_command",
    "pagination_envelope",
    "ppr_kernel",
    "progress_line",
    "rank_frontier",
    "salient_landmarks",
    "sanitize_untrusted",
    "score_frontier",
    "shortest_path",
    "shortest_path_steps",
    "summarize_neighbor_graph",
    "summarize_neighborhood",
    "truncate",
    "wrap_untrusted",
]