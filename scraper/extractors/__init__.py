"""
Per-section extractors for Rightmove property detail pages.

Each module owns one section of the page and exposes async
`extract_*(page, property_id)` functions; scraper/property_parser.py
merges their results into the snapshot dict.
"""
