"""
Utilities Module for POM
Contains helper functions for Page Object Model implementation
"""
from scraper.utils_pom.hash_utils import compute_scrape_hash
from scraper.utils_pom.url_utils import extract_property_id, extract_town_from_url

__all__ = ['compute_scrape_hash', 'extract_property_id', 'extract_town_from_url']
