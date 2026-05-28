"""
Data models for geocoding
Using dataclasses for type safety and immutability
"""
from dataclasses import dataclass
from typing import Optional
from decimal import Decimal
from .enums import UNITARY_TO_CEREMONIAL_COUNTY


@dataclass
class GeocodingResult:
    """
    Result from postcodes.io API reverse geocoding

    Attributes:
        postcode: Full UK postcode (e.g., "KT19 9PR")
        admin_county: Traditional county name (may be None for unitary authorities)
        admin_district: District/town name (e.g., "Epsom and Ewell")
        admin_ward: Ward/locality name (e.g., "West Ewell")
    """
    postcode: Optional[str]
    admin_county: Optional[str]
    admin_district: Optional[str]
    admin_ward: Optional[str]

    @property
    def county(self) -> Optional[str]:
        """
        Get county with intelligent fallback for unitary authorities

        Returns:
            - admin_county if available (traditional counties)
            - Mapped ceremonial county if admin_district is a unitary authority
            - admin_district as fallback
         Postcodes.io returns placeholder strings like "(pseudo) England
          (UA/MD/LB)" in admin_county for the postcodes that sit inside a unitary
          authority, metropolitan district, or London borough. Treat those as
          missing so the UNITARY_TO_CEREMONIAL_COUNTY mapping below kicks in
          instead of bleeding the placeholder into the display address.
        """
        if self.admin_county and "(pseudo)" not in self.admin_county.lower():
            return self.admin_county

        if self.admin_district and self.admin_district in UNITARY_TO_CEREMONIAL_COUNTY:
            return UNITARY_TO_CEREMONIAL_COUNTY[self.admin_district]

        return self.admin_district

    @property
    def is_valid(self) -> bool:
        """Check if geocoding result has minimum required data"""
        return bool(self.postcode and self.county)


@dataclass
class AddressToGeocode:
    """
    Address record needing geocoding

    Attributes:
        id: Address primary key
        latitude: Property latitude (from Rightmove)
        longitude: Property longitude (from Rightmove)
        place_id: Current place_id (None if needs geocoding)
        building: Building name/number (optional)
    """
    id: int
    latitude: Decimal
    longitude: Decimal
    place_id: Optional[int]
    building: Optional[str] = None

    @property
    def needs_geocoding(self) -> bool:
        """Check if this address needs geocoding"""
        return self.place_id is None

    @property
    def coordinates(self) -> tuple[float, float]:
        """Get coordinates as float tuple for API calls"""
        return (float(self.latitude), float(self.longitude))


@dataclass
class PlaceHierarchy:
    """
    Complete hierarchical place structure

    Represents the full chain: county → town → locality → postcode

    Attributes:
        county_id: Top-level county (required)
        town_id: Town/district within county (optional)
        locality_id: Locality/ward within town (optional)
        postcode_id: Specific postcode (optional but preferred)
    """
    county_id: int
    town_id: Optional[int] = None
    locality_id: Optional[int] = None
    postcode_id: Optional[int] = None

    @property
    def most_specific_id(self) -> int:
        """
        Get the most specific (deepest) place ID available

        Returns the postcode ID if available, otherwise falls back to
        locality → town → county (in that order of preference)

        This ensures addresses are linked to the most precise location.
        """
        return (
            self.postcode_id
            or self.locality_id
            or self.town_id
            or self.county_id
        )

    @property
    def depth(self) -> int:
        """
        Get hierarchy depth (how many levels are populated)

        Returns:
            1-4 indicating how complete the hierarchy is:
            1 = County only
            2 = County + Town
            3 = County + Town + Locality
            4 = County + Town + Locality + Postcode (complete)
        """
        count = 1  # Always have county
        if self.town_id:
            count += 1
        if self.locality_id:
            count += 1
        if self.postcode_id:
            count += 1
        return count


@dataclass
class GeocodingStats:
    """
    Statistics from a geocoding batch operation

    Attributes:
        total_processed: Total addresses processed
        successfully_geocoded: Addresses successfully geocoded
        api_failures: Failed API calls
        database_errors: Database update failures
        duplicates_merged: Duplicate addresses merged
    """
    total_processed: int = 0
    successfully_geocoded: int = 0
    api_failures: int = 0
    database_errors: int = 0
    duplicates_merged: int = 0

    @property
    def success_rate(self) -> float:
        """Calculate success rate as percentage"""
        if self.total_processed == 0:
            return 0.0
        return (self.successfully_geocoded / self.total_processed) * 100

    def to_dict(self) -> dict:
        """Convert to dictionary for JSON serialization"""
        return {
            'total_processed': self.total_processed,
            'successfully_geocoded': self.successfully_geocoded,
            'api_failures': self.api_failures,
            'database_errors': self.database_errors,
            'duplicates_merged': self.duplicates_merged,
            'success_rate': round(self.success_rate, 2)
        }
