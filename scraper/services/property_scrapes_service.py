"""
Property Scrapes Service - Wraps PropertyScrapesManager with clean interface
"""
from typing import Dict
from db.property_scrapes import PropertyScrapesManager


class PropertyScrapesService:
    """
    Service wrapper for PropertyScrapesManager
    Provides clean interface for recording scrape attempts
    """

    def __init__(self, pool):
        """
        Initialize property scrapes service

        Args:
            pool: asyncpg connection pool
        """
        self.manager = PropertyScrapesManager(pool)

    async def record_success(self, property_id: str, price: int, status: str):
        """
        Record successful scrape with changes

        Args:
            property_id: Property ID
            price: Property price
            status: Property status
        """
        await self.manager.record_scrape(
            property_id=property_id,
            content={'price': price, 'status': status},
            scrape_status='success'
        )

    async def record_no_change(self, property_id: str, price: int, status: str):
        """
        Record successful scrape with no changes detected

        Args:
            property_id: Property ID
            price: Property price
            status: Property status
        """
        await self.manager.record_scrape(
            property_id=property_id,
            content={'price': price, 'status': status},
            scrape_status='success'
        )

    async def record_removed(self, property_id: str):
        """
        Record property removed by agent

        Args:
            property_id: Property ID
        """
        await self.manager.record_scrape(
            property_id=property_id,
            content={'status': 'removed'},
            scrape_status='failed',
            error_message="Property removed by agent"
        )

    async def record_failure(self, property_id: str, price: int, status: str, error_message: str):
        """
        Record scrape failure

        Args:
            property_id: Property ID
            price: Property price
            status: Property status
            error_message: Error description
        """
        await self.manager.record_scrape(
            property_id=property_id,
            content={'price': price, 'status': status},
            scrape_status='failed',
            error_message=error_message
        )

    async def record_error(self, property_id: str, error_message: str):
        """
        Record scraping error (no data extracted)

        Args:
            property_id: Property ID
            error_message: Error description
        """
        await self.manager.record_scrape(
            property_id=property_id,
            scrape_status='failed',
            error_message=error_message
        )
