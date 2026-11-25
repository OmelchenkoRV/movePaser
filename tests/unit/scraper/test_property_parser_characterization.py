"""
Characterization test for extract_property_details (REFACTORING_PLAN.md C2).

Pins the ENTIRE output dict - every key, every value, and the key order -
produced by one run over a rich fake page that exercises every extraction
path simultaneously (price, qualifier, address, coordinates, info reel,
description, status lozenge, added/reduced dates, size, tenure, council
tax band, images). The C2 split into scraper/extractors/ must keep this
test green unchanged: any drift in a field value or in dict shape is a
behaviour change, not a refactor.

scraper/debug_html/ was empty at refactor time, so this fake-page harness
substitutes for the plan's saved-HTML fixture snapshot.
"""
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from scraper.property_parser import extract_property_details

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


URL = "https://www.rightmove.co.uk/properties/987654/#/?channel=RES_BUY"

IMG_1 = "https://media.rightmove.co.uk/property-photo/img1.jpg"
IMG_2 = "https://media.rightmove.co.uk/58k/57607/987654/img2.png"
IMG_REJECTED = "https://other-cdn.example.com/img3.jpg"
PLAN = "https://media.rightmove.co.uk/property-floorplan/1/987654/plan.png"

DESCRIPTION = (
    "A spacious detached family home set in a quiet cul-de-sac with "
    "landscaped gardens, a double garage and open views over farmland."
)


def _el(text):
    """Element stub whose inner_text returns the given text."""
    el = AsyncMock()
    el.inner_text = AsyncMock(return_value=text)
    el.get_attribute = AsyncMock(return_value=None)
    return el


def _meta(url):
    """meta[itemprop=contentUrl] stub with the given content attribute."""
    el = AsyncMock()
    el.get_attribute = AsyncMock(return_value=url)
    return el


def _make_rich_page():
    """Fake page where every extraction path finds its data."""
    page = AsyncMock()

    by_selector = {
        "primaryPrice": _el("£425,000"),
        "streetAddress": _el("12 Test Lane, Springfield, Chelmsford, CM1 2AB"),
        "info-reel-BEDROOMS": _el("3"),
        "info-reel-PROPERTY_TYPE": _el("Detached"),
        "info-reel-BATHROOMS": _el("2"),
        "info-reel-SIZE": _el("1,200 sq ft\n111 sq m"),
        'data-testid="description"': _el(DESCRIPTION),
    }

    async def query_selector(selector):
        for marker, el in by_selector.items():
            if marker in selector:
                return el
        return None

    page.query_selector = AsyncMock(side_effect=query_selector)

    # Text blocks scanned by the added/reduced date, tenure and
    # council-tax extractors. The size is read from its own field only
    # (FR-4.14), so no size text is here. Explicit dd/mm/yyyy dates keep the test
    # independent of datetime.now().
    text_elements = [
        _el("Added on 01/05/2026"),
        _el("Reduced on 15/06/2026"),
        _el("Tenure: Freehold"),
        _el("Council Tax Band: C"),
    ]

    async def query_selector_all(selector):
        if "contentUrl" in selector:
            return [_meta(IMG_1), _meta(IMG_2), _meta(IMG_2), _meta(IMG_REJECTED)]
        return list(text_elements)

    page.query_selector_all = AsyncMock(side_effect=query_selector_all)

    async def evaluate(script, *args):
        if "floorplans" in script:
            return [{"url": PLAN, "type": "IMAGE"}, {"url": "https://x/plan.pdf", "type": "PDF"}]
        if "branchDisplayName" in script:
            return {"branch_id": "6443", "branch_name": "Example Estates, Springfield",
                    "source": "page_model"}
        if "displayPriceQualifier" in script:
            return "Guide Price"
        if "auctionOnly" in script:
            return True
        if "ksc_lozenge" in script:
            # Main-listing lozenges: an unknown label first, then the real
            # status - pins the "walk past NEW HOME" behaviour.
            return [
                {"text": "NEW HOME", "selector": "span.ksc_lozenge"},
                {"text": "Sold STC", "selector": "span.ksc_lozenge"},
            ]
        if "latitude" in script:
            return {"latitude": 51.7356, "longitude": 0.4685}
        return None

    page.evaluate = AsyncMock(side_effect=evaluate)
    return page


async def test_full_output_dict_pinned():
    page = _make_rich_page()

    data = await extract_property_details(page, URL)

    timestamp = data.pop("timestamp")
    assert isinstance(timestamp, datetime)

    assert data == {
        "url": URL,
        "listing_id": "987654",
        "removed": False,
        "status": "SOLD STC",
        "status_extraction_failed": False,
        "price": 425000,
        "price_text": "£425,000",
        "price_qualifier": "Guide Price",
        "is_auction": True,
        "full_address": "12 Test Lane, Springfield, Chelmsford, CM1 2AB",
        "address_parts": {"line1": "12 Test Lane", "postcode": "CM1 2AB"},
        "coordinates": {"latitude": 51.7356, "longitude": 0.4685},
        "bedrooms": "3",
        "property_type": "Detached",
        "description": DESCRIPTION,
        "bathrooms": "2",
        "added_on": "01/05/2026",
        "reduced_on": "15/06/2026",
        "size": 1200,
        "tenure": "Freehold",
        "council_tax_band": "C",
        "images": {"count": 2, "full": [IMG_1, IMG_2]},
        "floorplans": [PLAN],
        "agent": {"branch_id": "6443", "branch_name": "Example Estates, Springfield"},
    }


async def test_output_key_order_pinned():
    """The dict is built in a fixed extraction order; downstream consumers
    don't depend on it, but a silent reorder during the C2 split would mean
    the orchestrator diverged from the original assembly sequence."""
    page = _make_rich_page()

    data = await extract_property_details(page, URL)

    assert list(data.keys()) == [
        "url",
        "listing_id",
        "timestamp",
        "removed",
        "status",
        "status_extraction_failed",
        "price",
        "price_text",
        "price_qualifier",
        "is_auction",
        "full_address",
        "address_parts",
        "coordinates",
        "bedrooms",
        "property_type",
        "description",
        "bathrooms",
        "added_on",
        "reduced_on",
        "size",
        "tenure",
        "council_tax_band",
        "images",
        "floorplans",
        "agent",
    ]
