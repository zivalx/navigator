from typing import List, Optional
from sqlalchemy.orm import Session
from datetime import datetime, timedelta
import logging
import uuid

from connectors import SourceError

from ..models.news import NewsItem
from ..models.asset import Asset
from ..config import settings
from ..providers.marketaux import MarketauxProvider
from .log_redaction import redact_secrets

logger = logging.getLogger(__name__)


class NewsService:
    """Service for news aggregation and sentiment."""

    def __init__(self, db: Session):
        self.db = db
        self._provider: Optional[MarketauxProvider] = None

    async def get_latest_news(self, limit: int = 20) -> List[NewsItem]:
        """Get latest news items."""
        news = self.db.query(NewsItem).order_by(
            NewsItem.published_at.desc()
        ).limit(limit).all()
        return news

    async def get_news_for_asset(self, asset_id: str, limit: int = 10) -> List[NewsItem]:
        """Get news for specific asset."""
        news = self.db.query(NewsItem).filter(
            NewsItem.asset_id == asset_id
        ).order_by(
            NewsItem.published_at.desc()
        ).limit(limit).all()
        return news

    async def get_news_by_symbol(self, symbol: str, limit: int = 10) -> List[NewsItem]:
        """Get news for a symbol."""
        asset = self.db.query(Asset).filter(Asset.symbol == symbol.upper()).first()
        if not asset:
            return []

        return await self.get_news_for_asset(asset.id, limit)

    async def sync_news(self) -> int:
        """
        Sync news from external sources (Marketaux).

        Returns number of new articles added. Raises `SourceError` if the
        news source fails.
        """
        if not settings.marketaux_api_key:
            logger.warning("Marketaux API key not configured, skipping news sync")
            return 0

        try:
            if self._provider is None:
                self._provider = MarketauxProvider(settings.marketaux_api_key)
            articles = await self._provider.get_news(limit=50)

            count = 0
            for article in articles:
                # Check if article already exists
                existing = self.db.query(NewsItem).filter(
                    NewsItem.url == article.url
                ).first()

                if existing:
                    continue

                news_item = NewsItem(
                    id=str(uuid.uuid4()),
                    asset_id=None,  # We'll link to asset if we can
                    title=article.title,
                    summary=(article.snippet or article.description or "")[:500],
                    url=article.url,
                    publisher=article.source or "Unknown",
                    published_at=article.published_at,
                    # Normalize sentiment from -10 to 10 scale to -1 to 1
                    sentiment_score=(article.sentiment_score or 0) / 10.0,
                    relevance_score=0.5,  # Default relevance
                )

                # Link to the first entity symbol that is a known asset
                for entity in article.entities:
                    if not entity.symbol:
                        continue
                    asset = self.db.query(Asset).filter(
                        Asset.symbol == entity.symbol.upper()
                    ).first()
                    if asset:
                        news_item.asset_id = asset.id
                        news_item.relevance_score = 0.9
                        break

                self.db.add(news_item)
                count += 1

            self.db.commit()
            logger.info("Synced %d news articles", count)
            return count

        except SourceError as e:
            logger.error("News source failed: %s", redact_secrets(e))
            self.db.rollback()
            raise
        except Exception as e:
            logger.error("Error syncing news: %s", redact_secrets(e))
            self.db.rollback()
            return 0

    async def cleanup_old_news(self, days: int = 30):
        """Delete news older than specified days."""
        cutoff = datetime.now() - timedelta(days=days)
        deleted = self.db.query(NewsItem).filter(
            NewsItem.published_at < cutoff
        ).delete()
        self.db.commit()
        return deleted

    async def close(self):
        """Close the news provider if one was created."""
        if self._provider is not None:
            await self._provider.close()
