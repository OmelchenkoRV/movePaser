"""
Unit tests for hash_utils module
"""
import pytest
from scraper.utils_pom.hash_utils import compute_scrape_hash

pytestmark = pytest.mark.unit


class TestComputeScrapeHash:
    """Tests for compute_scrape_hash function"""

    def test_compute_hash_with_valid_data(self):
        """Test hash computation with valid price and status"""
        hash_value = compute_scrape_hash(350000, 'For Sale')

        assert isinstance(hash_value, str)
        assert len(hash_value) == 16
        assert hash_value.isalnum()

    def test_compute_hash_is_deterministic(self):
        """Test that same input produces same hash"""
        hash1 = compute_scrape_hash(350000, 'For Sale')
        hash2 = compute_scrape_hash(350000, 'For Sale')

        assert hash1 == hash2

    def test_compute_hash_different_for_different_price(self):
        """Test that different prices produce different hashes"""
        hash1 = compute_scrape_hash(350000, 'For Sale')
        hash2 = compute_scrape_hash(360000, 'For Sale')

        assert hash1 != hash2

    def test_compute_hash_different_for_different_status(self):
        """Test that different statuses produce different hashes"""
        hash1 = compute_scrape_hash(350000, 'For Sale')
        hash2 = compute_scrape_hash(350000, 'SOLD STC')

        assert hash1 != hash2

    def test_compute_hash_with_zero_price(self):
        """Test hash with zero price"""
        hash_value = compute_scrape_hash(0, 'removed')

        assert isinstance(hash_value, str)
        assert len(hash_value) == 16

    def test_compute_hash_with_large_price(self):
        """Test hash with large price"""
        hash_value = compute_scrape_hash(999999999, 'For Sale')

        assert isinstance(hash_value, str)
        assert len(hash_value) == 16

    def test_compute_hash_with_empty_status(self):
        """Test hash with empty status"""
        hash_value = compute_scrape_hash(350000, '')

        assert isinstance(hash_value, str)
        assert len(hash_value) == 16

    def test_compute_hash_with_special_characters_in_status(self):
        """Test hash with special characters in status"""
        hash_value = compute_scrape_hash(350000, 'OFF THE MARKET')

        assert isinstance(hash_value, str)
        assert len(hash_value) == 16

    def test_compute_hash_case_sensitive(self):
        """Test that status is case-sensitive"""
        hash1 = compute_scrape_hash(350000, 'For Sale')
        hash2 = compute_scrape_hash(350000, 'for sale')

        assert hash1 != hash2
