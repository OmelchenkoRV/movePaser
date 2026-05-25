"""
Page-signal helpers used to decide whether a Rightmove URL is currently a
real property detail page.

Centralised so the two callsites (property_parser.extract_property_details
and pages.property_detail_page.PropertyDetailPage) cannot drift apart - the
previous duplication is exactly what caused the SOLD-STC false-positive
bug: one site was fixed and the other kept the stale selectors.
"""


async def has_property_details(page) -> bool:
    """
    Authoritative "is this a real property detail page?" check.

    Priority order, most reliable first:
      1. window.__PAGE_MODEL.data - current Rightmove format. A JSON string
         with the full property graph; a substantial array means a real
         property page. Rightmove has fully dropped the legacy
         window.PAGE_MODEL on current listings.
      2. window.PAGE_MODEL.propertyData.id - legacy fallback for any older
         pages still served.
      3. DOM selectors known to appear on live listings.
      4. body innerText length - a genuinely removed page is a few hundred
         chars; a live property page is many thousand. Catches selector
         renames we haven't enumerated yet.
    """
    try:
        has_data = await page.evaluate("""
            () => {
                if (window.__PAGE_MODEL && window.__PAGE_MODEL.data) {
                    try {
                        const data = JSON.parse(window.__PAGE_MODEL.data);
                        if (Array.isArray(data) && data.length > 50) return true;
                    } catch (e) {}
                }
                if (window.PAGE_MODEL
                        && window.PAGE_MODEL.propertyData
                        && window.PAGE_MODEL.propertyData.id) {
                    return true;
                }
                return false;
            }
        """)
        if has_data:
            return True
    except Exception:
        pass

    for selector in (
        'div[data-testid="primaryPrice"]',
        'div[data-testid="price"]',
        'h1[itemprop="streetAddress"]',
        'h1[data-testid="address"]',
        'span.ksc_lozenge',
    ):
        try:
            if await page.query_selector(selector) is not None:
                return True
        except Exception:
            continue

    try:
        text_length = await page.evaluate("() => document.body.innerText.length")
        if isinstance(text_length, (int, float)) and text_length > 3000:
            return True
    except Exception:
        pass

    return False
