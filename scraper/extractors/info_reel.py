"""
Info-reel fields: bedrooms, bathrooms, property type.
"""
from scraper.extractors.common import get_text


async def extract_bedrooms(page, listing_id):
    return await get_text(page, [
        'span[data-testid="info-reel-BEDROOMS-text"] p',
        'span[data-testid="info-reel-BEDROOMS-text"]',
        'dd:has(svg[data-testid="svg-bed"]) span p',
        'span[data-testid="beds"]',
    ], listing_id)


async def extract_property_type(page, listing_id):
    return await get_text(page, [
        'span[data-testid="info-reel-PROPERTY_TYPE-text"] p',
        'span[data-testid="info-reel-PROPERTY_TYPE-text"]',
        'li[data-testid="property-type"]',
    ], listing_id)


async def extract_bathrooms(page, listing_id):
    return await get_text(page, [
        'span[data-testid="info-reel-BATHROOMS-text"] p',
        'span[data-testid="info-reel-BATHROOMS-text"]',
        'dd:has(svg[data-testid="svg-bathroom"]) span p',
    ], listing_id)
