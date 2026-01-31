from datetime import datetime
from scraper.utils import accept_cookies
import re
import os


def parse_address(address_str: str) -> dict:
    """
    Parse address string into components

    Example input: "Wandle Court, West Ewell, Epsom, KT19"
    Returns: {
        "line1": "Wandle Court",
        "line2": "West Ewell, Epsom",
        "postcode": "KT19"
    }
    """
    if not address_str:
        return {"line1": None, "line2": None, "postcode": None}

    parts = [p.strip() for p in address_str.split(',')]

    # Try to identify postcode (usually at the end, contains letters and numbers)
    postcode = None
    postcode_pattern = r'^[A-Z]{1,2}\d{1,2}[A-Z]?\s?\d?[A-Z]{0,2}$'

    if len(parts) > 0:
        # Check last part for postcode
        last_part = parts[-1].strip()
        if re.match(postcode_pattern, last_part, re.IGNORECASE):
            postcode = last_part
            parts = parts[:-1]

    # First part is line1 (street/building)
    line1 = parts[0] if len(parts) > 0 else None

    # Rest is line2 (area, town)
    line2 = ', '.join(parts[1:]) if len(parts) > 1 else None

    return {
        "line1": line1,
        "line2": line2,
        "postcode": postcode
    }


def thumbnail_to_fullsize(url: str) -> str:
    # Remove _max_XXXxYYY from Rightmove image URLs
    return re.sub(r"_max_\d+x\d+", "", url)


async def extract_property_details(page, url):
    """
    Given a property URL, extract key info and images
    """
    await page.goto(url, wait_until="domcontentloaded")
    await accept_cookies(page)

    # Wait for page to fully load
    await page.wait_for_timeout(2000)

    data = {
        "url": url,
        "property_id": url.split("/properties/")[1].split("/")[0],
        "timestamp": datetime.utcnow(),  # Keep as datetime object, not string
    }

    async def get_text(selectors_list):
        """Try multiple selectors and return the first match"""
        if isinstance(selectors_list, str):
            selectors_list = [selectors_list]

        for selector in selectors_list:
            try:
                el = await page.query_selector(selector)
                if el:
                    text = await el.inner_text()
                    if text and text.strip():
                        return text.strip()
            except Exception as e:
                print(f"Error with selector '{selector}': {e}")
                continue

        print(f"No match found for selectors: {selectors_list}")
        return None

    # 1. Price - try multiple possible selectors
    price_text = await get_text([
        'div[data-testid="primaryPrice"] span',
        'div[data-testid="price"]',
        'span._1gfnqJ3Vtd1z40MlC0MzXu span',
        'div._1gfnqJ3Vtd1z40MlC0MzXu span'
    ])

    # Parse price to integer (remove £ and commas)
    def parse_price(price_str):
        """Convert price string like '£300,000' to integer 300000"""
        if not price_str:
            return None
        try:
            # Remove £ sign, commas, and any whitespace
            clean_price = price_str.replace('£', '').replace(',', '').strip()
            # Convert to integer
            return int(clean_price)
        except (ValueError, AttributeError):
            print(f"[WARNING] Could not parse price: {price_str}")
            return None

    data["price"] = parse_price(price_text)
    data["price_text"] = price_text  # Keep original text for reference

    # 1b. Price qualifier (offer type) from PAGE_MODEL
    async def get_price_qualifier():
        """Extract price qualifier (e.g., 'Offers in Region of', 'Guide Price', etc.)"""
        try:
            qualifier_script = """
            () => {
                if (window.PAGE_MODEL && window.PAGE_MODEL.propertyData && window.PAGE_MODEL.propertyData.prices) {
                    return window.PAGE_MODEL.propertyData.prices.displayPriceQualifier || null;
                }
                return null;
            }
            """
            qualifier = await page.evaluate(qualifier_script)
            if qualifier and qualifier.strip():
                print(f"[DEBUG] Price qualifier found: {qualifier}")
                return qualifier.strip()
            return None
        except Exception as e:
            print(f"[WARNING] Failed to extract price qualifier: {e}")
            return None

    data["price_qualifier"] = await get_price_qualifier()

    # 2. Address - try multiple possible selectors
    full_address = await get_text([
        'h1[itemprop="streetAddress"]',
        'h1._2uQQ3SV0eMHL1P6t5ZDo2q',
        'h1[data-testid="address"]',
        'div[itemprop="address"] h1'
    ])

    data["full_address"] = full_address
    data["address_parts"] = parse_address(full_address)

    # 7. Coordinates from PAGE_MODEL JSON
    async def get_coordinates():
        """Extract latitude and longitude from window.PAGE_MODEL JavaScript object"""
        try:
            # Extract coordinates from the PAGE_MODEL JavaScript object
            coords_script = """
            () => {
                if (window.PAGE_MODEL && window.PAGE_MODEL.propertyData && window.PAGE_MODEL.propertyData.location) {
                    return {
                        latitude: window.PAGE_MODEL.propertyData.location.latitude,
                        longitude: window.PAGE_MODEL.propertyData.location.longitude
                    };
                }
                return null;
            }
            """

            coords = await page.evaluate(coords_script)

            if coords and coords.get('latitude') and coords.get('longitude'):
                latitude = float(coords['latitude'])
                longitude = float(coords['longitude'])
                print(f"[DEBUG] Coordinates found: {latitude}, {longitude}")
                return {
                    "latitude": latitude,
                    "longitude": longitude
                }
            else:
                print("[DEBUG] Coordinates not found in PAGE_MODEL.propertyData.location")
                return {"latitude": None, "longitude": None}

        except Exception as e:
            print(f"[WARNING] Failed to extract coordinates: {e}")
            import traceback
            traceback.print_exc()
            return {"latitude": None, "longitude": None}

    data["coordinates"] = await get_coordinates()

    # 3. Bedrooms - try multiple possible selectors
    data["bedrooms"] = await get_text([
        'span[data-testid="info-reel-BEDROOMS-text"] p',
        'span[data-testid="info-reel-BEDROOMS-text"]',
        'dd:has(svg[data-testid="svg-bed"]) span p',
        'span[data-testid="beds"]'
    ])

    # 4. Property type - try multiple possible selectors
    data["property_type"] = await get_text([
        'span[data-testid="info-reel-PROPERTY_TYPE-text"] p',
        'span[data-testid="info-reel-PROPERTY_TYPE-text"]',
        'li[data-testid="property-type"]'
    ])

    # 5. Description - try multiple possible selectors
    data["description"] = await get_text([
        'div.STw8udCxUaBUMfOOZu0iL',
        'div._3nPVwR0HZYQah5tkVJHFh5',
        'div[data-testid="description"]',
        'div.OD0O7FWw1TjbTD4sdRi1_ div.STw8udCxUaBUMfOOZu0iL'
    ])

    # 6. Property status (SOLD STC, UNDER OFFER, etc.)
    async def get_status():
        """Check multiple patterns for property status"""
        # Try common selectors for small elements first
        selectors = [
            'span[data-test="soldLabel"]',
            'div[data-test="soldLabel"]',
            'span.soldLabel',
            'div.soldLabel',
            'span[class*="sold"]',
            'div[class*="sold"]',
            'span[class*="STC"]',
            'div[class*="STC"]',
            '*[class*="propertyStatus"]',
            '*[data-testid*="status"]',
        ]

        for selector in selectors:
            try:
                elements = await page.query_selector_all(selector)
                for el in elements:
                    text = await el.inner_text()
                    if text and text.strip():
                        text = text.strip()
                        # Only accept short text (< 100 chars) to avoid capturing large sections
                        if len(text) < 100 and any(keyword in text.upper() for keyword in ['SOLD', 'STC', 'UNDER OFFER', 'LET AGREED', 'RESERVED']):
                            print(f"[DEBUG] Found status '{text}' with selector: {selector}")
                            return text
            except Exception:
                continue

        # If not found, search all small text elements
        try:
            all_elements = await page.query_selector_all('span, div, p, h1, h2, h3')
            for el in all_elements:
                try:
                    text = await el.inner_text()
                    if text:
                        text = text.strip()
                        # Look for exact matches of status keywords in short text
                        if len(text) <= 50:  # Only check small elements
                            if text.upper() in ['SOLD STC', 'SOLD', 'UNDER OFFER', 'LET AGREED', 'RESERVED', 'SSTC']:
                                print(f"[DEBUG] Found exact status match: {text}")
                                return text
                except Exception:
                    continue
        except Exception:
            pass

        return None

    data["status"] = await get_status()

    # 6. Images (thumbnails + full size)
    thumbnails = []
    full_images = []

    # Extract images from meta tags with itemprop="contentUrl"
    # These contain all property images regardless of lazy loading
    meta_elements = await page.query_selector_all('meta[itemprop="contentUrl"]')
    print(f"[DEBUG] Found {len(meta_elements)} meta tags with itemprop='contentUrl'")

    for meta in meta_elements:
        url = await meta.get_attribute("content")
        if not url:
            continue

        print(f"[DEBUG] Meta image URL: {url[:80]}...")

        # Accept all images from media.rightmove.co.uk
        # This includes both patterns:
        # - https://media.rightmove.co.uk/property-photo/...
        # - https://media.rightmove.co.uk/58k/57607/169356884/...
        if "media.rightmove.co.uk" in url and url.endswith(('.jpeg', '.jpg', '.png')):
            full_images.append(url)

    # Also check for thumbnail images in img tags
    img_elements = await page.query_selector_all("img")
    print(f"[DEBUG] Found {len(img_elements)} img tags")

    for img in img_elements:
        src = await img.get_attribute("src")
        if not src:
            continue

        # Accept thumbnails from media.rightmove.co.uk with _max_ (indicating thumbnail size)
        if "media.rightmove.co.uk" in src and "_max_" in src and src.endswith(('.jpeg', '.jpg', '.png')):
            thumbnails.append(src)

    print(f"[DEBUG] Captured {len(full_images)} full images and {len(thumbnails)} thumbnails")

    # Deduplicate while preserving order
    unique_thumbnails = list(dict.fromkeys(thumbnails))
    unique_full_images = list(dict.fromkeys(full_images))

    data["images"] = {
        "count": len(unique_full_images),  # Count unique images (not counting thumbnails separately)
        "thumbnails": unique_thumbnails,
        "full": unique_full_images,
    }

    # Debug: Save HTML if we're getting None values for key fields
    if not data.get("price") or not data.get("address"):
        debug_dir = "debug_html"
        os.makedirs(debug_dir, exist_ok=True)
        debug_file = os.path.join(debug_dir, f"{data['property_id']}.html")

        html_content = await page.content()
        with open(debug_file, "w", encoding="utf-8") as f:
            f.write(html_content)

        print(f"[WARNING] Missing key data for {data['property_id']}")
        print(f"  HTML saved to: {debug_file}")
        print(f"  Price: {data.get('price')}")
        print(f"  Address: {data.get('address')}")

    return data
