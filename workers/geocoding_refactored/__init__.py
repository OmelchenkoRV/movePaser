"""
Refactored geocoding module - Clean architecture
Separated concerns: API → Service → Repository → Database
"""
from .geocoding import reverse_geocode_missing_postcodes

__all__ = ['reverse_geocode_missing_postcodes']
