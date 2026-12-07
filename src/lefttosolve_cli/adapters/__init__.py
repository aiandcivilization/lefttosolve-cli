"""Imperative shell adapters: remote APIs and local runtimes.

The wiki adapter owns HTTP transport and boundary parsing; the oma adapter
owns the local Left to Solve checkout. The functional core stays pure.
"""

from lefttosolve_cli.adapters.wiki_client import (
    MAX_BATCH_WORKERS,
    WIKI_BASE_URL,
    BatchCall,
    SlidingWindowRateLimiter,
    WikiClient,
    WikiClientConfig,
)

__all__ = [
    "MAX_BATCH_WORKERS",
    "WIKI_BASE_URL",
    "BatchCall",
    "SlidingWindowRateLimiter",
    "WikiClient",
    "WikiClientConfig",
]