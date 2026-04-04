"""
Enums and constants for geocoding
"""
from enum import Enum


class PlaceType(str, Enum):
    """
    Place hierarchy types in the database

    Hierarchy levels (parent → child):
    COUNTY → TOWN → LOCALITY → POSTCODE
    """
    COUNTY = 'county'
    TOWN = 'town'
    LOCALITY = 'locality'
    POSTCODE = 'postcode'

    @property
    def hierarchy_level(self) -> int:
        """
        Return hierarchy level (0=highest, 3=lowest)

        Returns:
            0 for COUNTY (top level)
            1 for TOWN
            2 for LOCALITY
            3 for POSTCODE (most specific)
        """
        return {
            PlaceType.COUNTY: 0,
            PlaceType.TOWN: 1,
            PlaceType.LOCALITY: 2,
            PlaceType.POSTCODE: 3,
        }[self]

    def requires_parent(self) -> bool:
        """Check if this place type requires a parent_id"""
        return self != PlaceType.COUNTY


# Mapping of UK unitary authorities to their ceremonial counties
# Used when postcodes.io returns admin_district but no admin_county
UNITARY_TO_CEREMONIAL_COUNTY = {
    # Berkshire unitary authorities
    "Reading": "Berkshire",
    "Slough": "Berkshire",
    "West Berkshire": "Berkshire",
    "Wokingham": "Berkshire",
    "Bracknell Forest": "Berkshire",
    "Windsor and Maidenhead": "Berkshire",

    # Other common unitary authorities
    "Brighton and Hove": "East Sussex",
    "Bristol, City of": "Bristol",
    "Bath and North East Somerset": "Somerset",
    "North Somerset": "Somerset",
    "South Gloucestershire": "Gloucestershire",
    "Bournemouth, Christchurch and Poole": "Dorset",
    "Southampton": "Hampshire",
    "Portsmouth": "Hampshire",
    "Isle of Wight": "Isle of Wight",
    "Medway": "Kent",
    "Thurrock": "Essex",
    "Southend-on-Sea": "Essex",
    "Milton Keynes": "Buckinghamshire",
    "Bedford": "Bedfordshire",
    "Central Bedfordshire": "Bedfordshire",
    "Luton": "Bedfordshire",
    "Peterborough": "Cambridgeshire",
    "Plymouth": "Devon",
    "Torbay": "Devon",
    "Swindon": "Wiltshire",
    "Leicester": "Leicestershire",
    "Nottingham": "Nottinghamshire",
    "Derby": "Derbyshire",
    "Kingston upon Hull, City of": "East Riding of Yorkshire",
    "North East Lincolnshire": "Lincolnshire",
    "North Lincolnshire": "Lincolnshire",
    "York": "North Yorkshire",
    "Halton": "Cheshire",
    "Warrington": "Cheshire",
    "Blackburn with Darwen": "Lancashire",
    "Blackpool": "Lancashire",
    "Stoke-on-Trent": "Staffordshire",
    "Telford and Wrekin": "Shropshire",
    "Herefordshire, County of": "Herefordshire",
    "Rutland": "Rutland",
}
