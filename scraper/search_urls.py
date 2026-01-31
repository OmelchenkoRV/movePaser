"""
Search URLs configuration for Rightmove scraper

Add your search URLs here. The scraper will process all URLs in one run.
"""

SEARCH_URLS = [
    # Chelmsford - Detached/Semi/Terraced, 3+ beds, max £280k
    {
        "url": "https://www.rightmove.co.uk/property-for-sale/find.html?useLocationIdentifier=true&locationIdentifier=REGION%5E307&buy=For+sale&radius=3.0&maxPrice=280000&minBedrooms=3&propertyTypes=detached%2Csemi-detached%2Cterraced&_includeSSTC=on&includeSSTC=true&index=0&sortType=2&channel=BUY&transactionType=BUY&displayLocationIdentifier=Chelmsford&dontShow=retirement%2CsharedOwnership&tenureTypes=FREEHOLD&minBathrooms=1",
        "enabled": True,
        "description": "Chelmsford - Detached/Semi/Terraced, 3+ beds, max £280k"
    },

    # Add more search URLs here
    # Example:
    # {
    #     "url": "https://www.rightmove.co.uk/property-for-sale/find.html?...",
    #     "enabled": True,
    #     "description": "Epsom - 2+ beds, max £400k"
    # },
]

# Configuration
PAGE_SIZE = 24
MAX_PAGES = 50  # Maximum pages to scrape per search URL


def get_enabled_urls():
    """Get all enabled search URLs"""
    return [search for search in SEARCH_URLS if search.get("enabled", True)]


def get_url_count():
    """Get count of enabled search URLs"""
    return len(get_enabled_urls())
