"""
Unit tests for url_utils module
"""
import pytest
from scraper.utils_pom.url_utils import extract_property_id, extract_town_from_url

pytestmark = pytest.mark.unit


class TestExtractPropertyId:
    """Tests for extract_property_id function"""

    def test_extract_id_from_standard_url(self):
        """Test extraction from standard property URL"""
        url = "https://www.rightmove.co.uk/properties/123456789#/"
        result = extract_property_id(url)

        assert result == "123456789"

    def test_extract_id_without_hash(self):
        """Test extraction without hash fragment"""
        url = "https://www.rightmove.co.uk/properties/987654321"
        result = extract_property_id(url)

        assert result == "987654321"

    def test_extract_id_with_query_params(self):
        """Test extraction with query parameters"""
        url = "https://www.rightmove.co.uk/properties/555555555?channel=RES_BUY"
        result = extract_property_id(url)

        assert result == "555555555"

    def test_extract_id_with_trailing_slash(self):
        """Test extraction with trailing slash"""
        url = "https://www.rightmove.co.uk/properties/111111111/"
        result = extract_property_id(url)

        assert result == "111111111"

    def test_extract_id_complex_url(self):
        """Test extraction from complex URL"""
        url = "https://www.rightmove.co.uk/properties/123456789#/?channel=RES_BUY"
        result = extract_property_id(url)

        assert result == "123456789"

    def test_extract_id_invalid_url(self):
        """Test extraction from invalid URL"""
        url = "https://www.rightmove.co.uk/search.html?locationIdentifier=123"
        result = extract_property_id(url)

        assert result is None

    def test_extract_id_no_properties_path(self):
        """Test extraction when /properties/ not in URL"""
        url = "https://www.rightmove.co.uk/property-for-sale/find.html"
        result = extract_property_id(url)

        assert result is None

    def test_extract_id_empty_url(self):
        """Test extraction from empty URL"""
        url = ""
        result = extract_property_id(url)

        assert result is None


class TestExtractTownFromUrl:
    """Tests for extract_town_from_url function"""

    def test_extract_town_with_display_location_identifier(self):
        """Test extraction with displayLocationIdentifier parameter"""
        url = "https://www.rightmove.co.uk/property-for-sale/find.html?displayLocationIdentifier=Guildford"
        result = extract_town_from_url(url)

        assert result == "Guildford"

    def test_extract_town_with_html_extension(self):
        """Test extraction when town has .html extension"""
        url = "https://www.rightmove.co.uk/property-for-sale/find.html?displayLocationIdentifier=Epsom.html"
        result = extract_town_from_url(url)

        assert result == "Epsom"

    def test_extract_town_with_location_identifier(self):
        """Test extraction with locationIdentifier parameter"""
        url = "https://www.rightmove.co.uk/property-for-sale/find.html?locationIdentifier=REGION%5E1234%5ESurrey"
        result = extract_town_from_url(url)

        assert result == "Surrey"

    def test_extract_town_location_identifier_no_caret(self):
        """Test extraction with locationIdentifier without caret separator"""
        url = "https://www.rightmove.co.uk/property-for-sale/find.html?locationIdentifier=Reading"
        result = extract_town_from_url(url)

        assert result == "Reading"

    def test_extract_town_no_params(self):
        """Test extraction when no relevant parameters"""
        url = "https://www.rightmove.co.uk/property-for-sale/find.html?propertyTypes=detached"
        result = extract_town_from_url(url)

        assert result == "Unknown"

    def test_extract_town_invalid_url(self):
        """Test extraction from invalid URL"""
        url = "not-a-valid-url"
        result = extract_town_from_url(url)

        assert result == "Unknown"

    def test_extract_town_empty_url(self):
        """Test extraction from empty URL"""
        url = ""
        result = extract_town_from_url(url)

        assert result == "Unknown"

    def test_extract_town_with_multiple_params(self):
        """Test extraction with multiple URL parameters"""
        url = "https://www.rightmove.co.uk/property-for-sale/find.html?displayLocationIdentifier=Chelmsford&radius=5.0&propertyTypes=detached"
        result = extract_town_from_url(url)

        assert result == "Chelmsford"
