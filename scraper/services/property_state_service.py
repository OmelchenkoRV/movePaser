"""
Property State Service - Wraps PropertyStateManager with clean interface
"""
from typing import List, Tuple, Dict
from db.property_state_v2 import PropertyStateManager
from scraper.utils_pom.hash_utils import compute_scrape_hash


class PropertyStateService:
    """
    Service wrapper for PropertyStateManager
    Provides clean interface for property state operations
    """

    def __init__(self, pool):
        """
        Initialize property state service

        Args:
            pool: asyncpg connection pool
        """
        self.manager = PropertyStateManager(pool)

    async def insert_discovered_urls(self, urls: List[Tuple[str, str]]) -> int:
        """
        Insert discovered property URLs

        Args:
            urls: List of (property_id, url) tuples

        Returns:
            Number of new properties inserted
        """
        return await self.manager.insert_discovered_urls_batch(urls)

    async def insert_discovered_urls_with_hash(self, cards: List[Tuple[str, str, str]]) -> dict:
        """
        Insert/update discovered URLs using hash-based change detection.

        Args:
            cards: List of (property_id, url, scrape_hash) tuples

        Returns:
            Dict with counts: inserted, reset, skipped
        """
        return await self.manager.insert_discovered_urls_batch_with_hash(cards)

    async def get_properties_to_check(self, limit: int = 1000) -> List[Dict]:
        """
        Get properties that need rechecking

        Args:
            limit: Maximum number of properties to return

        Returns:
            List of property dictionaries
        """
        return await self.manager.get_properties_to_recheck(limit=limit)

    async def claim_property(self, property_id: str) -> bool:
        """
        Atomically claim property for scraping

        Args:
            property_id: Property ID to claim

        Returns:
            True if successfully claimed, False if already claimed
        """
        return await self.manager.claim_property(property_id)

    async def mark_completed(self, property_id: str, scrape_hash: str):
        """
        Mark property as successfully scraped

        Args:
            property_id: Property ID
            scrape_hash: Content hash
        """
        await self.manager.mark_completed(property_id, scrape_hash)

    async def mark_completed_removed(self, property_id: str):
        """
        Mark removed property as completed

        Args:
            property_id: Property ID
        """
        removed_hash = compute_scrape_hash(0, 'removed')
        await self.manager.mark_completed(property_id, removed_hash)

    async def mark_failed(self, property_id: str, error_message: str):
        """
        Mark property scrape as failed

        Args:
            property_id: Property ID
            error_message: Error description
        """
        await self.manager.mark_failed(property_id, error_message)

    async def recover_crashed_scrapes(self, timeout_minutes: int = 30) -> int:
        """
        Recover crashed/stuck scrapes

        Args:
            timeout_minutes: Timeout threshold

        Returns:
            Number of recovered scrapes
        """
        return await self.manager.recover_crashed_scrapes(timeout_minutes=timeout_minutes)

    async def get_stats(self) -> Dict:
        """
        Get property state statistics

        Returns:
            Statistics dictionary
        """
        return await self.manager.get_stats()
