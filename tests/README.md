# Unit Tests - Page Object Model

Comprehensive pytest-based test suite for POM implementation.

## Quick Start

```bash
# Install dependencies
pip install -r requirements-test.txt

# Run all tests
pytest

# Run with coverage
pytest --cov=scraper --cov-report=html
```

## Test Files

- `test_hash_utils.py` - Hash computation tests (9 tests)
- `test_url_utils.py` - URL parsing tests (16 tests)
- `test_base_page.py` - BasePage tests (15 tests)
- `test_search_results_page.py` - SearchResultsPage tests (10 tests)
- `test_property_detail_page.py` - PropertyDetailPage tests (12 tests)
- `test_scraper_service.py` - ScraperService tests (11 tests)

**Total: 73 tests**

## Running Tests

```bash
# All tests
pytest

# Specific directory
pytest tests/utils/
pytest tests/pages/
pytest tests/services/

# Specific file
pytest tests/pages/test_base_page.py

# Specific test
pytest tests/utils/test_hash_utils.py::TestComputeScrapeHash::test_compute_hash_with_valid_data

# With markers
pytest -m unit
pytest -m "not slow"

# Verbose output
pytest -v

# Stop on first failure
pytest -x
```

## Coverage

```bash
# Terminal report
pytest --cov=scraper --cov-report=term-missing

# HTML report (recommended)
pytest --cov=scraper --cov-report=html
# Open htmlcov/index.html in browser
```

## Fixtures

All fixtures defined in `conftest.py`:

**Mocks**: mock_page, mock_element, mock_database, mock_property_state_manager, mock_property_scrapes_manager

**Page Objects**: mock_search_results_page, mock_property_detail_page

**Services**: mock_property_state_service, mock_property_scrapes_service

**Sample Data**: sample_property_data, sample_property_urls, sample_property_state, sample_search_config

## Writing Tests

```python
import pytest
from unittest.mock import AsyncMock

@pytest.mark.asyncio
async def test_example(mock_page, sample_property_data):
    """Test with fixture injection"""
    # Arrange
    mock_page.query_selector = AsyncMock(return_value=mock_element)

    # Act
    result = await function_under_test(mock_page)

    # Assert
    assert result is not None
    mock_page.query_selector.assert_called_once()
```

## Test Categories

- **Unit Tests** (current): Isolated component testing with mocks
- **Integration Tests** (future): Components with real dependencies
- **E2E Tests** (future): Full workflow testing

See main project README.md for full documentation.
