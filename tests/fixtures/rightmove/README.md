# Saved Rightmove listing pages

Raw listing pages used by `tests/unit/workers/test_freshness_audit_fixtures.py`
to test the freshness audit's page reader (FR-2.17, AC-35), and in a real
browser by `tests/integration/test_*_extractor*_fixtures.py` to test the
scraper's extractors: every field of each page, in
`test_detail_extractors_fixtures.py`. They were downloaded
on 17 Nov 2026 with a browser User-Agent, the same way `check_property()` fetches
a page, and are stored gzipped and otherwise unmodified.

| File | Listing state when saved |
| --- | --- |
| `sold_stc.html.gz` | Sold STC |
| `under_offer.html.gz` | Under Offer |
| `reserved.html.gz` | Reserved |
| `available.html.gz` | Available, no status tag |
| `removed.html.gz` | Removed by the agent; served with HTTP 410 and a full page body |

Every page except `removed` was served with HTTP 200. The audit treats a 410 as
a removal without reading the body; the tests also feed the removed body in as
a 200 response, to cover removed pages that come back with 200 and the banner.

## Refreshing them

When Rightmove changes its page format, save new pages and update the expected
values in the test. From the repository root in PowerShell:

```powershell
$ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
curl.exe -s -A $ua -o sold_stc.html https://www.rightmove.co.uk/properties/<listing id>
```

Then compress each page with `gzip -9 -n` (or Python's `gzip` module) and
replace the file here.
