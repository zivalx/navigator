from sqlalchemy import Column, DateTime, Integer, String, Text
from sqlalchemy.sql import func

from ..database import Base


class SourceStatusRow(Base):
    """Circuit breaker state of each outside source (created by 0005).

    `last_error` is redacted by the connectors library; never shown by health."""
    __tablename__ = "source_status"

    source = Column(String, primary_key=True)
    state = Column(String, nullable=False, default="ok", server_default="ok")
    last_success_at = Column(DateTime(timezone=True))
    last_failure_class = Column(String)
    last_failure_at = Column(DateTime(timezone=True))
    last_error = Column(Text)
    consecutive_failures = Column(Integer, nullable=False, default=0, server_default="0")
    cooldown_until = Column(DateTime(timezone=True))
    updated_at = Column(DateTime(timezone=True), server_default=func.now())
