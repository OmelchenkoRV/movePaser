"""
Pytest fixtures for Page Object Model tests
Shared fixtures available to all tests
"""
import pytest
from unittest.mock import AsyncMock, Mock, MagicMock
from typing import Dict, List


@pytest.fixture
def mock_page():
    """Mock Playwright page object"""
    page = AsyncMock()
    page.goto = AsyncMock()
    page.wait_for_timeout = AsyncMock()
    page.wait_for_selector = AsyncMock()
    page.query_selector = AsyncMock()
    page.query_selector_all = AsyncMock(return_value=[])
    page.evaluate = AsyncMock()
    return page


@pytest.fixture
def mock_element():
    """Mock Playwright element"""
    element = AsyncMock()
    element.get_attribute = AsyncMock()
    element.inner_text = AsyncMock()
    return element


@pytest.fixture
def mock_database():
    """Mock DatabaseConnector. init_schema was removed (Alembic owns the
    schema now); no mock for it here either."""
    db = AsyncMock()
    db.connect = AsyncMock()
    db.disconnect = AsyncMock()
    db.insert_property = AsyncMock(return_value=(True, 'inserted'))
    return db


@pytest.fixture
def mock_property_state_manager():
    """Mock PropertyStateManager"""
    # Create mock connection
    mock_conn = AsyncMock()
    mock_conn.execute = AsyncMock()
    mock_conn.fetch = AsyncMock(return_value=[])
    mock_conn.fetchrow = AsyncMock(return_value=None)

    # Create context manager for pool.acquire()
    class MockAcquire:
        async def __aenter__(self):
            return mock_conn
        async def __aexit__(self, *args):
            pass

    manager = AsyncMock()
    manager.pool = Mock()
    manager.pool.acquire = Mock(side_effect=lambda: MockAcquire())
    manager.insert_discovered_urls_batch = AsyncMock(return_value=10)
    manager.get_properties_to_recheck = AsyncMock(return_value=[])
    manager.claim_property = AsyncMock(return_value=True)
    manager.mark_completed = AsyncMock()
    manager.mark_failed = AsyncMock()
    manager.recover_crashed_scrapes = AsyncMock(return_value=0)
    manager.get_stats = AsyncMock(return_value={
        'total_properties': 100,
        'idle': 20,
        'pending': 5,
        'completed': 70,
        'failed': 5,
        'with_hash': 65
    })
    return manager


@pytest.fixture
def mock_property_scrapes_manager():
    """Mock PropertyScrapesManager"""
    # Create mock connection
    mock_conn = AsyncMock()
    mock_conn.execute = AsyncMock()
    mock_conn.fetch = AsyncMock(return_value=[])

    # Create context manager for pool.acquire()
    class MockAcquire:
        async def __aenter__(self):
            return mock_conn
        async def __aexit__(self, *args):
            pass

    manager = AsyncMock()
    manager.pool = Mock()
    manager.pool.acquire = Mock(side_effect=lambda: MockAcquire())
    manager.record_scrape = AsyncMock()
    return manager


@pytest.fixture
def mock_asyncpg_pool():
    """Mock asyncpg connection pool"""
    # Create a mock connection
    mock_conn = AsyncMock()
    mock_conn.execute = AsyncMock()
    mock_conn.fetch = AsyncMock(return_value=[])
    mock_conn.fetchrow = AsyncMock(return_value=None)
    mock_conn.fetchval = AsyncMock(return_value=None)

    # Create async context manager for acquire()
    class MockAcquireContext:
        async def __aenter__(self):
            return mock_conn

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    # Create pool mock
    pool = AsyncMock()
    # Make acquire() return a new MockAcquireContext instance each time
    pool.acquire = Mock(side_effect=lambda: MockAcquireContext())
    pool.close = AsyncMock()

    return pool


@pytest.fixture
def sample_property_data() -> Dict:
    """Sample property data for testing"""
    return {
        'property_id': '123456789',
        'url': 'https://www.rightmove.co.uk/properties/123456789',
        'price': 350000,
        'status': 'For Sale',
        'full_address': '123 Test Street, Test Town, TE1 1ST',
        'bedrooms': '3',
        'bathrooms': '2',
        'property_type': 'Semi-Detached',
        'images': {
            'full': [
                'https://media.rightmove.co.uk/image1.jpg',
                'https://media.rightmove.co.uk/image2.jpg'
            ]
        }
    }


@pytest.fixture
def sample_property_urls() -> List:
    """Sample property URLs for testing"""
    return [
        ('123456789', 'https://www.rightmove.co.uk/properties/123456789'),
        ('987654321', 'https://www.rightmove.co.uk/properties/987654321'),
        ('555555555', 'https://www.rightmove.co.uk/properties/555555555')
    ]


@pytest.fixture
def sample_property_state() -> Dict:
    """Sample property state for testing"""
    return {
        'property_id': '123456789',
        'url': 'https://www.rightmove.co.uk/properties/123456789',
        'scrape_hash': 'abc123def456',
        'scrape_status': 'idle',
        'retry_count': 0,
        'last_checked_at': None
    }


@pytest.fixture
def sample_search_config() -> Dict:
    """Sample search configuration"""
    return {
        'url': 'https://www.rightmove.co.uk/property-for-sale/find.html?locationIdentifier=REGION%5E1234',
        'enabled': True,
        'description': 'Test Search - 3+ beds'
    }


@pytest.fixture
def mock_search_results_page(mock_page):
    """Mock SearchResultsPage"""
    from scraper.pages.search_results_page import SearchResultsPage
    page = SearchResultsPage(mock_page)
    page.load_search_page = AsyncMock()
    page.has_property_cards = AsyncMock(return_value=True)
    page.get_property_links = AsyncMock(return_value=[])
    page.get_property_cards = AsyncMock(return_value=[])
    return page


@pytest.fixture
def mock_property_detail_page(mock_page):
    """Mock PropertyDetailPage"""
    from scraper.pages.property_detail_page import PropertyDetailPage
    page = PropertyDetailPage(mock_page)
    page.load_property = AsyncMock()
    page.is_removed = AsyncMock(return_value=False)
    page.extract_details = AsyncMock()
    page.get_price = AsyncMock(return_value=350000)
    page.get_status = AsyncMock(return_value='For Sale')
    return page


@pytest.fixture
def mock_property_state_service(mock_asyncpg_pool, monkeypatch):
    """Mock PropertyStateService with mocked pool and manager"""
    from scraper.services.property_state_service import PropertyStateService

    # Create the service with mocked pool
    service = PropertyStateService(mock_asyncpg_pool)

    # Mock the manager methods
    service.manager.insert_discovered_urls_batch = AsyncMock(return_value=10)
    service.manager.insert_discovered_urls_batch_with_hash = AsyncMock(
        return_value={'inserted': 10, 'reset': 0, 'skipped': 0}
    )
    service.manager.get_properties_to_recheck = AsyncMock(return_value=[])
    service.manager.claim_property = AsyncMock(return_value=True)
    service.manager.mark_completed = AsyncMock()
    service.manager.mark_failed = AsyncMock()
    service.manager.recover_crashed_scrapes = AsyncMock(return_value=0)

    return service


@pytest.fixture
def mock_property_scrapes_service(mock_asyncpg_pool):
    """Mock PropertyScrapesService with mocked pool and manager"""
    from scraper.services.property_scrapes_service import PropertyScrapesService

    # Create the service with mocked pool
    service = PropertyScrapesService(mock_asyncpg_pool)

    # Mock the manager methods
    service.manager.record_scrape = AsyncMock()

    return service


# Email test fixtures

@pytest.fixture
async def db_connection():
    """Real database connection for integration tests"""
    import asyncpg
    from db.config import DB_CONFIG

    conn = await asyncpg.connect(**DB_CONFIG)
    yield conn
    await conn.close()


@pytest.fixture
async def email_test_data(db_connection):
    """
    Seed email test data for integration tests in CI

    Creates:
    - 1 test user with notifications enabled
    - 3 property snapshots (new, price_change, status_change)
    """
    from datetime import datetime, timedelta
    import uuid

    # Create test user
    user_id = await db_connection.fetchval("""
        INSERT INTO users (email, name, is_active, is_verified, preferences)
        VALUES ($1, $2, $3, $4, $5::jsonb)
        ON CONFLICT (email) DO UPDATE SET email = EXCLUDED.email
        RETURNING id
    """, 'test@example.com', 'Test User', True, True, '{"notifications_enabled": true}')

    # Create test property snapshots
    now = datetime.now()

    # Property 1: NEW snapshot
    property_1_id = uuid.uuid4()
    await db_connection.execute("""
        INSERT INTO properties (
            id, property_id, url, price, bedrooms, property_type,
            offer_type, status, display_address, description,
            added_on, created_at, change_type
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
        ON CONFLICT (id) DO NOTHING
    """, property_1_id, '123456', 'https://www.rightmove.co.uk/properties/123456',
        450000, '3', 'Terraced house', 'For sale', 'Available',
        'West Ewell, Epsom, Surrey', 'Beautiful 3 bedroom house',
        (now - timedelta(hours=2)).strftime('%Y-%m-%d'), now - timedelta(hours=2), 'new')

    # Property 2: PRICE_CHANGE snapshot
    property_2_id = uuid.uuid4()
    await db_connection.execute("""
        INSERT INTO properties (
            id, property_id, url, price, bedrooms, property_type,
            offer_type, status, display_address, description,
            added_on, reduced_on, created_at, change_type, previous_price
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
        ON CONFLICT (id) DO NOTHING
    """, property_2_id, '234567', 'https://www.rightmove.co.uk/properties/234567',
        420000, '4', 'Detached house', 'For sale', 'Available',
        'Kingston upon Thames', 'Spacious 4 bedroom detached',
        (now - timedelta(days=10)).strftime('%Y-%m-%d'),
        (now - timedelta(hours=1)).strftime('%Y-%m-%d'),
        now - timedelta(hours=1), 'price_change', 450000)

    # Property 3: STATUS_CHANGE snapshot
    property_3_id = uuid.uuid4()
    await db_connection.execute("""
        INSERT INTO properties (
            id, property_id, url, price, bedrooms, property_type,
            offer_type, status, display_address, description,
            added_on, created_at, change_type, previous_status
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
        ON CONFLICT (id) DO NOTHING
    """, property_3_id, '345678', 'https://www.rightmove.co.uk/properties/345678',
        395000, '2', 'Flat', 'For sale', 'Under Offer',
        'Surbiton', 'Modern 2 bedroom flat',
        (now - timedelta(days=5)).strftime('%Y-%m-%d'),
        now - timedelta(hours=3), 'status_change', 'Available')

    yield {
        'user_id': user_id,
        'user_email': 'test@example.com',
        'property_ids': [property_1_id, property_2_id, property_3_id]
    }

    # Cleanup (optional - database will be recreated in CI anyway)
    # await db_connection.execute("DELETE FROM user_notifications WHERE user_id = $1", user_id)
    # await db_connection.execute("DELETE FROM properties WHERE id = ANY($1)", [property_1_id, property_2_id, property_3_id])
    # await db_connection.execute("DELETE FROM users WHERE id = $1", user_id)
