"""Bounded waits on paced outside sources.

The connectors pace each source at its free-tier rate and queue callers with
no limit of their own; a user-facing call must not wait in that queue for
longer than `provider_wait_seconds`.
"""
import asyncio

from ..config import settings


async def bounded(call):
    """Await `call` for `provider_wait_seconds` at most (`asyncio.TimeoutError` after)."""
    return await asyncio.wait_for(call, timeout=settings.provider_wait_seconds)
