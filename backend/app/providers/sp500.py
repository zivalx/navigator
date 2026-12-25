"""S&P 500 constituents, as an adapter over `connectors.sp500` (Wikipedia).

Connector errors (`connectors.SourceError` subclasses) propagate.
"""
from typing import List

from connectors.sp500 import fetch_sp500_constituents


async def constituent_symbols() -> List[str]:
    """Current constituent tickers in Yahoo form (BRK-B).

    A suspiciously short table raises `connectors.Incomplete`.
    """
    return [c.symbol for c in await fetch_sp500_constituents()]
