"""
Page Objects Module
Contains page object classes following the Page Object Model pattern
"""
from scraper.pages.base_page import BasePage
from scraper.pages.search_results_page import SearchResultsPage
from scraper.pages.property_detail_page import PropertyDetailPage

__all__ = ['BasePage', 'SearchResultsPage', 'PropertyDetailPage']
