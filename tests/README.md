# Test Suite - Comprehensive Testing

Pytest-based test suite organized into unit, integration, and end-to-end tests.

## Quick Start

```bash
# Install dependencies
pip install -r requirements-test.txt

# Run all tests
pytest

# Run specific test categories
pytest -m unit              # Fast unit tests only
pytest -m integration       # Integration tests with real DB/API
pytest -m e2e              # End-to-end workflow tests

# Run with coverage
pytest -m unit --cov=scraper --cov=workers --cov-report=html
```

## Test Organization

### Directory Structure

```
tests/
├── conftest.py                 # Shared fixtures
├── README.md                   # This file
│
├── unit/                       # Unit tests (129 tests)
│   ├── conftest.py            # Unit test fixtures
│   ├── utils/                 # Utility function tests
│   ├── pages/                 # Page object tests
│   ├── services/              # Service layer tests
│   └── workers/               # Worker module tests
│
├── integration/                # Integration tests (11 tests)
│   ├── conftest.py            # Integration fixtures (DB setup)
│   ├── test_email_repositories.py
│   ├── test_geocoding_integration.py
│   └── test_scraper_integration.py
│
└── e2e/                        # End-to-end tests (5 tests)
    ├── conftest.py            # E2E fixtures (full setup)
    ├── test_scraping_workflow.py
    └── test_email_workflow.py
```

**Total: 145 tests**

## Test Categories

### 1. Unit Tests (129 tests)
Fast isolated tests with mocked dependencies. No external infrastructure required.

**Coverage:**
- Utilities (hash, URL parsing): 25 tests
- Page Objects (BasePage, SearchResultsPage, PropertyDetailPage): 39 tests
- Services (ScraperService): 11 tests
- Workers (Geocoding, Email): 54 tests

**Run:**
```bash
pytest -m unit -v
```

### 2. Integration Tests (11 tests)
Tests with real database and API connections. Requires Docker/infrastructure.

**Coverage:**
- Email repositories (real PostgreSQL)
- Geocoding with PostcodesIO API
- Scraper with database operations
- Content hashing and de-duplication

**Run:**
```bash
pytest -m integration -v
```

**Requirements:**
- PostgreSQL database running (via Docker)
- Test data seeded (`python db/init_test_db.py`)

### 3. E2E Tests (5 tests)
Full workflow tests with browser, parser, database, and notifications.

**Coverage:**
- Complete scraping cycle (browser → parse → database)
- Price change detection workflow
- Email notification workflow

**Run:**
```bash
pytest -m e2e -v
```

**Requirements:**
- All integration requirements
- Playwright browser installed

## Running Tests

### By Category

```bash
# Unit tests only (fast, no infrastructure)
pytest -m unit

# Integration tests only (requires Docker)
pytest -m integration

# E2E tests only (full stack)
pytest -m e2e

# All tests except E2E
pytest -m "not e2e"

# Integration + E2E (all infrastructure tests)
pytest -m "integration or e2e"
```

### By Directory

```bash
# All tests in a directory
pytest tests/unit/
pytest tests/integration/
pytest tests/e2e/

# Specific subdirectory
pytest tests/unit/utils/
pytest tests/unit/pages/
pytest tests/unit/workers/email/
```

### By Requirement

```bash
# Tests that need database
pytest -m requires_db

# Tests without database (unit tests)
pytest -m "not requires_db"

# Tests that need browser
pytest -m requires_browser
```

### Other Options

```bash
# Verbose output
pytest -v

# Stop on first failure
pytest -x

# Show local variables on failure
pytest -l

# Run last failed tests only
pytest --lf

# Specific test
pytest tests/unit/utils/test_hash_utils.py::TestComputeScrapeHash::test_compute_hash_with_valid_data
```

## Coverage

```bash
# Unit tests with coverage
pytest -m unit --cov=scraper --cov=workers --cov-report=term-missing

# HTML coverage report (recommended)
pytest -m unit --cov=scraper --cov=workers --cov-report=html
# Open htmlcov/index.html in browser

# Coverage for all tests
pytest --cov=scraper --cov=workers --cov-report=html
```

## Markers

All available pytest markers defined in `pytest.ini`:

- `unit` - Fast isolated tests with mocked dependencies
- `integration` - Tests with real database/API connections
- `e2e` - End-to-end workflow tests
- `slow` - Slow running tests (>5 seconds)
- `asyncio` - Async tests
- `requires_db` - Requires PostgreSQL database
- `requires_browser` - Requires Playwright browser
- `requires_api` - Requires external API access
- `requires_smtp` - Requires SMTP server

## Fixtures

### Unit Test Fixtures (`tests/unit/conftest.py`)

**Mocks**:
- `mock_page`, `mock_element`
- `mock_database`
- `mock_property_state_manager`, `mock_property_scrapes_manager`
- `mock_property_state_service`, `mock_property_scrapes_service`

**Page Objects**:
- `mock_search_results_page`, `mock_property_detail_page`

**Sample Data**:
- `sample_property_data`, `sample_property_urls`
- `sample_property_state`, `sample_search_config`

### Integration Test Fixtures (`tests/integration/conftest.py`)

- `db_connection` - Real PostgreSQL connection
- `email_test_data` - Test data for email integration tests

### E2E Test Fixtures (`tests/e2e/conftest.py`)

- `db_connection` - Real PostgreSQL connection
- `browser` - Real Playwright browser
- `page` - Browser page
- `clean_test_data` - Cleanup E2E test data

## Writing Tests

### Unit Test Example

```python
import pytest
from unittest.mock import AsyncMock

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

@pytest.mark.asyncio
async def test_example(mock_page, sample_property_data):
    """Test with mocked dependencies"""
    # Arrange
    mock_page.query_selector = AsyncMock(return_value=mock_element)

    # Act
    result = await function_under_test(mock_page)

    # Assert
    assert result is not None
    mock_page.query_selector.assert_called_once()
```

### Integration Test Example

```python
import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_db,
    pytest.mark.asyncio
]

@pytest.mark.asyncio
async def test_database_operation(db_connection):
    """Test with real database"""
    # Test uses real PostgreSQL connection
    result = await db_connection.fetchrow("SELECT 1")
    assert result is not None
```

### E2E Test Example

```python
import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.slow,
    pytest.mark.requires_db,
    pytest.mark.requires_browser
]

@pytest.mark.asyncio
async def test_full_workflow(page, db_connection, clean_test_data):
    """Test complete workflow"""
    # Test uses real browser and database
    await page.goto("https://example.com")
    # ... test logic ...
```

## CI/CD Integration

The CI workflow runs tests in stages:

1. **Linting** - Code quality checks (must pass)
2. **Unit Tests** - Fast unit tests (must pass)
3. **Integration Tests** - Database/API tests (must pass)
4. **E2E Tests** - Full workflow tests (optional)

If any stage fails, the job fails and subsequent stages are skipped.

See `.github/workflows/ci.yml` for full configuration.

## Test Data

Integration and E2E tests use test data seeded by `db/init_test_db.py`:

- Test user: `test@example.com`
- Property snapshots: NEW, PRICE_CHANGE, STATUS_CHANGE scenarios
- Place hierarchy: Counties, towns, localities

## Best Practices

1. **Unit tests**: Mock all external dependencies
2. **Integration tests**: Use real dependencies, clean up after tests
3. **E2E tests**: Test complete user journeys, use descriptive names
4. **Markers**: Always add appropriate markers to new tests
5. **Fixtures**: Reuse existing fixtures when possible
6. **Coverage**: Aim for 85%+ coverage on critical paths

See main project README.md for full documentation.
