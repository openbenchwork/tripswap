"""Exception types for tripswap."""

from __future__ import annotations


class TripswapError(Exception):
    """Base class for all tripswap errors."""


class GtfsError(TripswapError, ValueError):
    """Raised when a static GTFS feed or table set is malformed or unsupported."""


class RtError(TripswapError, ValueError):
    """Raised when a GTFS-Realtime message cannot be decoded or encoded."""
