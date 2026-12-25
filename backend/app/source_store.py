"""Keeps the connectors circuit breaker state in the database, so it survives
restarts and is shared by the gunicorn workers.

DB errors are raised: the connectors library logs and swallows them, so a store
outage never fails a source call.
"""
import asyncio
from dataclasses import asdict
from typing import Callable

import connectors
from sqlalchemy import func
from sqlalchemy.orm import Session

from .database import SessionLocal
from .db_upsert import insert_for
from .models.source_status import SourceStatusRow


def row_to_status(row: SourceStatusRow) -> connectors.SourceStatus:
    return connectors.SourceStatus.from_dict(
        {column.name: getattr(row, column.name) for column in SourceStatusRow.__table__.columns}
    )


class DbStatusStore:
    """`connectors.StatusStore` over the `source_status` table."""

    def __init__(self, session_factory: Callable[[], Session] = SessionLocal):
        self._session_factory = session_factory

    async def load(self, source: str) -> connectors.SourceStatus | None:
        return await asyncio.to_thread(self._load, source)

    async def save(self, status: connectors.SourceStatus) -> None:
        await asyncio.to_thread(self._save, status)

    async def load_all(self) -> list[connectors.SourceStatus]:
        return await asyncio.to_thread(self._load_all)

    def _load(self, source: str) -> connectors.SourceStatus | None:
        with self._session_factory() as db:
            row = db.get(SourceStatusRow, source)
            return None if row is None else row_to_status(row)

    def _save(self, status: connectors.SourceStatus) -> None:
        values = asdict(status)
        values["state"] = status.state.value
        with self._session_factory() as db:
            stmt = insert_for(db)(SourceStatusRow.__table__).values(**values)
            updates = {name: stmt.excluded[name] for name in values if name != "source"}
            updates["updated_at"] = func.now()
            db.execute(stmt.on_conflict_do_update(index_elements=["source"], set_=updates))
            db.commit()

    def _load_all(self) -> list[connectors.SourceStatus]:
        with self._session_factory() as db:
            rows = db.query(SourceStatusRow).order_by(SourceStatusRow.source).all()
            return [row_to_status(row) for row in rows]


def configure_sources() -> None:
    connectors.configure(store=DbStatusStore())
