"""
Property Scrapes Service - Wraps PropertyScrapesManager with clean interface
"""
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

    async def record_success(self, listing_id: str, price: int, status: str):
        """
        Record successful scrape with changes

        Args:
            listing_id: Property ID
            price: Property price
            status: Property status
        """
        await self.manager.record_scrape(
            listing_id=listing_id,
            content={'price': price, 'status': status},
            scrape_status='success'
        )

    async def record_no_change(self, listing_id: str, price: int, status: str):
        """
        Record successful scrape with no changes detected

        Args:
            listing_id: Property ID
            price: Property price
            status: Property status
        """
        await self.manager.record_scrape(
            listing_id=listing_id,
            content={'price': price, 'status': status},
            scrape_status='success'
        )

    async def record_removed(self, listing_id: str):
        """
        Record property removed by agent

        Args:
            listing_id: Property ID
        """
        await self.manager.record_scrape(
            listing_id=listing_id,
            content={'status': 'removed'},
            scrape_status='failed',
            error_message="Property removed by agent"
        )

    async def record_failure(self, listing_id: str, price: int, status: str, error_message: str):
        """
        Record scrape failure

        Args:
            listing_id: Property ID
            price: Property price
            status: Property status
            error_message: Error description
        """
        await self.manager.record_scrape(
            listing_id=listing_id,
            content={'price': price, 'status': status},
            scrape_status='failed',
            error_message=error_message
        )

    async def record_error(self, listing_id: str, error_message: str):
        """
        Record scraping error (no data extracted)

        Args:
            listing_id: Property ID
            error_message: Error description
        """
        await self.manager.record_scrape(
            listing_id=listing_id,
            scrape_status='failed',
            error_message=error_message
        )
