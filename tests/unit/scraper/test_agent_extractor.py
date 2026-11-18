"""
Unit tests for scraper/extractors/agent.py with a mocked page.

The JavaScript itself runs against saved Rightmove pages in a real browser
in tests/integration/test_agent_extractor_fixtures.py.
"""
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from scraper.extractors.agent import AGENT_SCRIPT, extract_agent

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _page(result=None, error=None):
    page = MagicMock()
    page.evaluate = AsyncMock(return_value=result, side_effect=error)
    return page


async def test_returns_branch_id_and_name():
    page = _page({"branch_id": "6443", "branch_name": "Parkers, Woodley", "source": "page_model"})

    assert await extract_agent(page, "1") == {"branch_id": "6443", "branch_name": "Parkers, Woodley"}
    page.evaluate.assert_awaited_once_with(AGENT_SCRIPT)


async def test_numeric_branch_id_becomes_text():
    page = _page({"branch_id": 6443, "branch_name": " Parkers, Woodley "})

    assert await extract_agent(page, "1") == {"branch_id": "6443", "branch_name": "Parkers, Woodley"}


async def test_blank_values_become_none():
    page = _page({"branch_id": "  ", "branch_name": ""})

    assert await extract_agent(page, "1") == {"branch_id": None, "branch_name": None}


async def test_missing_agent_is_logged(caplog):
    page = _page({"branch_id": None, "branch_name": None, "source": None})

    with caplog.at_level(logging.INFO, logger="scraper.extractors.agent"):
        result = await extract_agent(page, "99")

    assert result == {"branch_id": None, "branch_name": None}
    assert any("Agent not found" in r.getMessage() and r.listing_id == "99" for r in caplog.records)


async def test_non_dict_result_gives_empty_agent():
    assert await extract_agent(_page(None), "1") == {"branch_id": None, "branch_name": None}


async def test_script_error_gives_empty_agent():
    page = _page(error=RuntimeError("Evaluation failed"))

    assert await extract_agent(page, "1") == {"branch_id": None, "branch_name": None}


async def test_crash_is_raised():
    page = _page(error=RuntimeError("Target crashed"))

    with pytest.raises(RuntimeError, match="Target crashed"):
        await extract_agent(page, "1")


def test_script_follows_the_customer_object_and_has_a_markup_fallback():
    assert "propertyData" in AGENT_SCRIPT and "customer" in AGENT_SCRIPT
    assert "branchId" in AGENT_SCRIPT and "branchDisplayName" in AGENT_SCRIPT
    assert 'data-testid="branchName"' in AGENT_SCRIPT
