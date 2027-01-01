"""
Orchestrator that merges per-section extractors into one snapshot dict.

The extraction logic itself lives in scraper/extractors/ - this module
only owns the dict assembly order, which downstream consumers (tests,
JSON dumps) treat as part of the contract.
"""
from datetime import datetime

from scraper.extractors.address import extract_address, parse_address
from scraper.extractors.agent import extract_agent
from scraper.extractors.auction import extract_is_auction
from scraper.extractors.attributes import (
    extract_council_tax_band,
    extract_size,
    extract_tenure,
)
from scraper.extractors.coordinates import extract_coordinates
from scraper.extractors.dates import extract_added_on, extract_reduced_on
from scraper.extractors.description import extract_description
from scraper.extractors.floorplans import extract_floorplans
from scraper.extractors.images import extract_images
from scraper.extractors.info_reel import (
    extract_bathrooms,
    extract_bedrooms,
    extract_property_type,
)
from scraper.extractors.price import extract_price, extract_price_qualifier
from scraper.extractors.status import extract_status
from utils.auction_text import says_auction

__all__ = ["parse_address", "extract_property_details"]


async def extract_property_details(page, url):
    """
    Extract key info and full-size images from an already-loaded property page.

    Caller contract: PropertyDetailPage.load_property() has navigated to
    `url`, handled the cookie banner (once per page instance), and waited
    for the page to settle. Do NOT navigate or accept cookies here - the
    old per-property goto + banner scan added up to ~90s per property.
    """

    # Removed detection lives in PropertyDetailPage.is_removed() and is
    # called by ScraperService before extract_details(). If we got here,
    # the page is a live listing - just extract.

    listing_id = url.split("/properties/")[1].split("/")[0]

    # status / status_extraction_failed are initialized here (and
    # reassigned after extract_status below) so the dict key order
    # matches the pre-split monolith exactly.
    data = {
        "url": url,
        "listing_id": listing_id,
        "timestamp": datetime.utcnow(),  # Keep as datetime object, not string
        "removed": False,
        "status": None,
        "status_extraction_failed": False
    }

    data.update(await extract_price(page, listing_id))
    data["price_qualifier"] = await extract_price_qualifier(page, listing_id)
    data["is_auction"] = await extract_is_auction(page, listing_id)
    data.update(await extract_address(page, listing_id))
    data["coordinates"] = await extract_coordinates(page, listing_id)
    data["bedrooms"] = await extract_bedrooms(page, listing_id)
    data["property_type"] = await extract_property_type(page, listing_id)
    data["description"] = await extract_description(page, listing_id)
    if says_auction(data["description"]):       # a lot its agent lists as a private sale (FR-3.10)
        data["is_auction"] = True
    data["status"], data["status_extraction_failed"] = await extract_status(page, listing_id)
    data["bathrooms"] = await extract_bathrooms(page, listing_id)
    data["added_on"] = await extract_added_on(page, listing_id)
    data["reduced_on"] = await extract_reduced_on(page, listing_id)
    data["size"] = await extract_size(page, listing_id, data["bedrooms"])
    data["tenure"] = await extract_tenure(page, listing_id)
    data["council_tax_band"] = await extract_council_tax_band(page, listing_id)
    data["images"] = await extract_images(page, listing_id)
    data["floorplans"] = await extract_floorplans(page, listing_id)
    data["agent"] = await extract_agent(page, listing_id)

    return data
