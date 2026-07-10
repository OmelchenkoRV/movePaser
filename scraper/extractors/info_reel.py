"""
Info-reel fields: bedrooms, bathrooms, property type.
"""
from scraper.extractors.common import get_text


async def extract_bedrooms(page, property_id):
    return await get_text(page, [
        'span[data-testid="info-reel-BEDROOMS-text"] p',
        'span[data-testid="info-reel-BEDROOMS-text"]',
        'dd:has(svg[data-testid="svg-bed"]) span p',
        'span[data-testid="beds"]',
    ], property_id)


async def extract_property_type(page, property_id):
    return await get_text(page, [
        'span[data-testid="info-reel-PROPERTY_TYPE-text"] p',
        'span[data-testid="info-reel-PROPERTY_TYPE-text"]',
        'li[data-testid="property-type"]',
    ], property_id)


async def extract_bathrooms(page, property_id):
    return await get_text(page, [
        'span[data-testid="info-reel-BATHROOMS-text"] p',
        'span[data-testid="info-reel-BATHROOMS-text"]',
        'dd:has(svg[data-testid="svg-bathroom"]) span p',
    ], property_id)
