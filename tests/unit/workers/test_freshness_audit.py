"""
Unit tests for workers/freshness_audit.py.

Covers:
- Pure helpers (`detect_removal`, `decode_page_model`, `read_listing_page`,
  `parse_price`, `resolve_status`) - no network, no DB.
- `decide_and_apply()` outcomes for the four code paths:
    - removal signal -> re_queued_removed (UPDATE to idle)
    - price drift    -> re_queued_drift   (UPDATE to idle)
    - status drift   -> re_queued_drift   (UPDATE to idle)
    - no drift       -> unchanged         (UPDATE last_checked_at)
    - error          -> error             (no UPDATE)
- `check_property()` short-circuit on 404/410 returning removed=True
  without parsing HTML, and the packed page read on 200.
- `run_freshness_audit()` summary, including the unreadable-page count.
- Signatures: the handler is a coroutine and registered in TASK_HANDLERS.

Synthetic pages are built with pack_page(), which packs a nested
structure the way Rightmove does. Saved real pages live in
tests/fixtures/rightmove/ and are tested in test_freshness_audit_fixtures.py.
"""
import asyncio
import inspect
import json
import logging
import pytest
from unittest.mock import AsyncMock, MagicMock

from workers import freshness_audit
from workers.freshness_audit import (
    DEFAULT_STATUS_TAGS,
    FreshnessSignal,
    ListingPage,
    detect_removal,
    decode_page_model,
    read_listing_page,
    parse_price,
    resolve_status,
    fetch_known_statuses,
    decide_and_apply,
    check_property,
    fetch_candidates,
    run_freshness_audit,
)
from workers.task_handlers import TASK_HANDLERS, freshness_audit_handler


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


# ---------------------------------------------------------------------------
# Synthetic packed pages
# ---------------------------------------------------------------------------


def pack(root):
    """Flatten a nested structure into Rightmove's packed array.

    Entry 0 is the root. Inside every object and list each value is
    replaced by the index of the entry that holds it.
    """
    packed = []

    def add(value):
        index = len(packed)
        packed.append(None)
        if isinstance(value, dict):
            packed[index] = {k: add(v) for k, v in value.items()}
        elif isinstance(value, list):
            packed[index] = [add(v) for v in value]
        else:
            packed[index] = value
        return index

    add(root)
    return packed


def pack_page(root, after=';window.__CONFIG = {"a": {"b": 1}};'):
    """A listing page whose script tag holds the packed model and, like the
    real page, more statements after it."""
    outer = {"data": json.dumps(pack(root)), "encoding": "on"}
    return (
        "<html><head><script>window.__PAGE_MODEL = "
        f"{json.dumps(outer)}{after}</script></head>"
        '<body><div data-testid="primaryPrice">ignored</div></body></html>'
    )


def listing_root(price="£350,000", tags=("SOLD_STC",), branch_id=1234,
                 branch_name="Example Estates, Townsville", **extra):
    property_data = {
        "id": "100000001",
        "status": {"published": True, "archived": False},
        "prices": {"primaryPrice": price, "displayPriceQualifier": ""},
        "customer": {"branchId": branch_id, "branchDisplayName": branch_name},
    }
    if tags is not None:
        property_data["tags"] = list(tags)
    property_data.update(extra)
    return {"propertyData": property_data, "metadata": {"currencyCode": "GBP"}}


# ---------------------------------------------------------------------------
# Pure helpers — no DB, no HTTP
# ---------------------------------------------------------------------------


class TestDetectRemoval:
    def test_unpublished_banner_class_detected(self):
        html = '<div class="propertyUnpublished__warningMessageContainer">foo</div>'
        assert detect_removal(html) is True

    def test_unpublished_banner_in_compound_class_string(self):
        html = '<div class="someWrapper propertyUnpublished__warningBanner other">foo</div>'
        assert detect_removal(html) is True

    def test_strong_phrase_in_body_text(self):
        # "Blurred details" mode: PAGE_MODEL still has data, but the banner
        # carries the strong phrase. The phrase alone is enough.
        html = "<p>This property has been removed by the agent.</p>"
        assert detect_removal(html) is True

    def test_strong_phrase_case_insensitive(self):
        html = "<p>This PROPERTY has been REMOVED by the agent.</p>"
        assert detect_removal(html) is True

    def test_phrase_split_by_react_comment_markers(self):
        """How the current server-rendered page carries the phrase."""
        html = (
            '<div class="G06CN0MiLVQm18HQo9V0">This property has been removed by the '
            "<!-- -->agent<!-- -->.</div>"
        )
        assert detect_removal(html) is True

    def test_phrase_split_across_lines(self):
        html = "<p>This property has been\n   removed by the agent.</p>"
        assert detect_removal(html) is True

    def test_live_page_html_returns_false(self):
        # Live page: neither signal present.
        html = '<div data-testid="primaryPrice">£300,000</div>'
        assert detect_removal(html) is False

    def test_weak_phrase_alone_does_not_trigger(self):
        """`detect_removal` only fires on STRONG signals.

        The lightweight HTTP audit deliberately doesn't act on weak phrases
        like 'removed by the agent' or 'couldn't find the property' (those
        are reserved for the no-data fallback inside the Playwright scraper).
        Otherwise an unrelated 'we couldn't find the property you searched
        for' string in Rightmove's search-results banner could falsely
        trigger an audit re-queue."""
        html = "<p>If you couldn't find the property you wanted, try again.</p>"
        assert detect_removal(html) is False


class TestDecodePageModel:
    def test_decodes_packed_array(self):
        packed = decode_page_model(pack_page(listing_root()))
        assert isinstance(packed, list)
        assert isinstance(packed[0], dict)
        assert "propertyData" in packed[0]

    def test_stops_after_one_json_value(self):
        """The script tag carries more statements after the assignment,
        some with braces of their own. Only the first value is decoded."""
        html = pack_page(listing_root(), after='; window.x = {"data": "nope"}; if (a) { b(); }')
        assert decode_page_model(html) is not None

    def test_none_when_page_model_absent(self):
        assert decode_page_model("<html><body>no page model here</body></html>") is None

    def test_none_for_legacy_property_data_only(self):
        """The legacy assignment the old parser read is not enough."""
        html = (
            "<script>window.PAGE_MODEL.propertyData = "
            '{"prices":{"primaryPrice":"£300,000"}};</script>'
        )
        assert decode_page_model(html) is None

    def test_none_when_data_is_not_plain_json(self):
        html = '<script>window.__PAGE_MODEL = {"data": "H4sIAAAAAAAA/6tWSkksSVSyUkpKLE5VqgUA", "encoding": "on"};</script>'
        assert decode_page_model(html) is None

    def test_none_when_outer_value_is_broken(self):
        html = "<script>window.__PAGE_MODEL = {data: broken};</script>"
        assert decode_page_model(html) is None

    def test_none_when_data_is_not_an_array(self):
        outer = {"data": json.dumps({"propertyData": {}}), "encoding": "on"}
        html = f"<script>window.__PAGE_MODEL = {json.dumps(outer)};</script>"
        assert decode_page_model(html) is None


class TestParsePrice:
    @pytest.mark.parametrize("text, expected", [
        ("£300,000", 300000),
        ("  £1,250,000 pcm", 1250000),
        ("Guide Price £425,000", 425000),
        ("£300,000 to £325,000", 300000),
        ("POA", None),
        ("", None),
        (None, None),
        (350000, None),
    ])
    def test_parse_price(self, text, expected):
        assert parse_price(text) == expected


class TestReadListingPage:
    def test_reads_price_tags_and_agent(self):
        page = read_listing_page(pack_page(listing_root()))
        assert page == ListingPage(
            price=350000,
            tags=["SOLD_STC"],
            branch_id=1234,
            branch_name="Example Estates, Townsville",
        )

    # FR-4.14: the size, with its unit, from the page's sizings list.

    SIZINGS = [
        {"unit": "sqm", "displayUnit": "sq. m.", "minimumSize": 86, "maximumSize": 86},
        {"unit": "sqft", "displayUnit": "sq. ft.", "minimumSize": 928, "maximumSize": 928},
    ]

    def test_reads_the_size_in_square_feet(self):
        page = read_listing_page(pack_page(listing_root(bedrooms=3, sizings=self.SIZINGS)))
        assert (page.size, page.size_read) == (928, True)

    def test_ask_agent_is_a_read_page_without_a_size(self):
        page = read_listing_page(pack_page(listing_root(bedrooms=3, sizings=[])))
        assert (page.size, page.size_read) == (None, True)

    def test_ac46_an_implausible_size_reads_as_none(self):
        sizings = [{"unit": "sqft", "minimumSize": 81, "maximumSize": 81},
                   {"unit": "sqm", "minimumSize": 8, "maximumSize": 8}]
        page = read_listing_page(pack_page(listing_root(bedrooms=3, sizings=sizings)))
        assert (page.size, page.size_read) == (None, True)

    def test_reads_the_floorplan_images(self):
        plans = [{"url": "https://media/p.png", "caption": "Floorplan", "type": "IMAGE"},
                 {"url": "https://media/p.pdf", "type": "PDF"}]
        assert read_listing_page(pack_page(listing_root(floorplans=plans))).floorplans == ["https://media/p.png"]
        assert read_listing_page(pack_page(listing_root(floorplans=[]))).floorplans == []
        assert read_listing_page(pack_page(listing_root())).floorplans is None

    def test_page_without_sizings_says_nothing_about_the_size(self):
        page = read_listing_page(pack_page(listing_root(bedrooms=3)))
        assert (page.size, page.size_read) == (None, False)

    def test_page_without_tags_entry_has_tags_none(self):
        page = read_listing_page(pack_page(listing_root(tags=None)))
        assert page.tags is None
        assert page.price == 350000

    def test_page_with_empty_tags_has_empty_list(self):
        page = read_listing_page(pack_page(listing_root(tags=())))
        assert page.tags == []

    def test_several_tags_kept_in_order(self):
        page = read_listing_page(pack_page(listing_root(tags=("NEW_HOME", "UNDER_OFFER"))))
        assert page.tags == ["NEW_HOME", "UNDER_OFFER"]

    def test_price_on_application_reads_as_none(self):
        page = read_listing_page(pack_page(listing_root(price="POA")))
        assert page.price is None
        assert page.tags == ["SOLD_STC"]

    def test_status_entry_is_not_read_as_sale_status(self):
        """propertyData.status only says published/archived; the sale
        status comes from tags alone."""
        page = read_listing_page(pack_page(listing_root(tags=(), status="SOLD_STC")))
        assert page.tags == []
        assert resolve_status(page.tags, DEFAULT_STATUS_TAGS) == ("", [])

    def test_none_without_property_data(self):
        assert read_listing_page(pack_page({"metadata": {}})) is None

    def test_none_for_legacy_page(self):
        html = (
            "<script>window.PAGE_MODEL.propertyData = "
            '{"prices":{"primaryPrice":"£300,000"},"status":"FOR_SALE"};</script>'
        )
        assert read_listing_page(html) is None

    def test_references_outside_the_array_read_as_missing(self):
        """Negative numbers are markers, and a broken index must not raise."""
        packed = pack(listing_root())
        root = packed[0]
        property_data = packed[root["propertyData"]]
        property_data["prices"] = -1
        property_data["customer"] = len(packed) + 10
        outer = {"data": json.dumps(packed), "encoding": "on"}
        html = f"<script>window.__PAGE_MODEL = {json.dumps(outer)};</script>"

        page = read_listing_page(html)

        assert page.price is None
        assert page.branch_id is None
        assert page.branch_name is None
        assert page.tags == ["SOLD_STC"]

    def test_tags_held_inline_are_read_too(self):
        packed = pack(listing_root(tags=()))
        property_data = packed[packed[0]["propertyData"]]
        packed[property_data["tags"]] = ["UNDER_OFFER"]
        outer = {"data": json.dumps(packed), "encoding": "on"}
        html = f"<script>window.__PAGE_MODEL = {json.dumps(outer)};</script>"

        assert read_listing_page(html).tags == ["UNDER_OFFER"]


class TestResolveStatus:
    def test_known_tag_matches_after_normalisation(self):
        assert resolve_status(["SOLD_STC"], DEFAULT_STATUS_TAGS) == ("SOLD_STC", [])

    def test_unknown_tags_ignored_and_returned(self):
        status, ignored = resolve_status(["NEW_HOME", "UNDER_OFFER"], DEFAULT_STATUS_TAGS)
        assert status == "UNDER_OFFER"
        assert ignored == ["NEW_HOME"]

    def test_no_matching_tag_means_available(self):
        assert resolve_status([], DEFAULT_STATUS_TAGS) == ("", [])
        assert resolve_status(["NEW_HOME"], DEFAULT_STATUS_TAGS) == ("", ["NEW_HOME"])

    def test_no_tags_entry_means_unknown(self):
        assert resolve_status(None, DEFAULT_STATUS_TAGS) == (None, [])

    def test_tag_counts_only_when_in_statuses(self):
        status, ignored = resolve_status(["RESERVED"], frozenset({"SOLDSTC"}))
        assert status == ""
        assert ignored == ["RESERVED"]


class TestFetchKnownStatuses:
    async def test_normalises_and_drops_off_the_market_and_available(self):
        conn = MagicMock()
        conn.fetch = AsyncMock(return_value=[
            {"name": "SOLD STC"},
            {"name": "UNDER OFFER"},
            {"name": "RESERVED"},
            {"name": "OFF THE MARKET"},
            {"name": "Available"},
        ])

        known = await fetch_known_statuses(conn)

        assert known == frozenset({"SOLDSTC", "UNDEROFFER", "RESERVED"})
        assert "from statuses" in conn.fetch.await_args.args[0].lower()


# ---------------------------------------------------------------------------
# decide_and_apply — DB write decisions
# ---------------------------------------------------------------------------


def _signal(**kwargs):
    """Build a FreshnessSignal with sensible defaults."""
    defaults = dict(
        listing_id="P1",
        http_status=200,
        removed=False,
        current_price=None,
        current_status_text=None,
        error=None,
    )
    defaults.update(kwargs)
    return FreshnessSignal(**defaults)


def _candidate(**kwargs):
    base = dict(
        listing_id="P1",
        latest_price=300000,
        latest_status_name=None,  # i.e. on-sale, no badge
        last_checked_at=None,
    )
    base.update(kwargs)
    return base


def _capture_conn():
    """A connection mock that records every execute(query, *args) tuple."""
    conn = MagicMock()
    conn.execute = AsyncMock()
    return conn


def _executed_sqls(conn):
    return [call.args[0] for call in conn.execute.await_args_list]


class TestDecideAndApply:
    async def test_error_short_circuits_no_writes(self):
        conn = _capture_conn()
        signal = _signal(error="HTTP 500")

        outcome = await decide_and_apply(conn, _candidate(), signal)

        # Plural on purpose: it MUST match the "errors" key in the
        # stats dict initialised in run_freshness_audit(). If someone
        # drops back to singular "error", the summary counters
        # (checked / re_queued_removed / re_queued_drift / unchanged /
        # errors) will silently stop adding up to `checked` - the exact
        # symptom that made "4 + 0 + 95 + 0 != 100" appear in prod.
        assert outcome == "errors"
        conn.execute.assert_not_called()

    async def test_error_is_logged_as_warning_with_listing_and_reason(self, caplog):
        conn = _capture_conn()
        signal = _signal(http_status=503, error="HTTP 503")

        with caplog.at_level(logging.WARNING, logger="workers.freshness_audit"):
            await decide_and_apply(conn, _candidate(), signal)

        records = [r for r in caplog.records if "Light check failed" in r.getMessage()]
        assert len(records) == 1
        assert records[0].levelno == logging.WARNING
        assert records[0].listing_id == "P1"
        assert records[0].http_status == 503
        assert records[0].error == "HTTP 503"

    async def test_removal_signal_marks_idle(self):
        conn = _capture_conn()
        signal = _signal(removed=True)

        outcome = await decide_and_apply(conn, _candidate(), signal)

        assert outcome == "re_queued_removed"
        sqls = _executed_sqls(conn)
        assert any("scrape_status   = 'idle'" in s for s in sqls)
        # Property id was passed as the only positional arg to UPDATE.
        update_call = conn.execute.await_args_list[0]
        assert update_call.args[1] == "P1"
        # Re-queue path must ALSO bump last_checked_at in the same
        # UPDATE - otherwise re-queued properties linger in the
        # "haven't been checked in 7 days" stale cohort until Phase 2
        # catches them, which roughly halved the audit's effective
        # drain rate in production (~37/day net vs 100/day configured).
        assert any("last_checked_at = now()" in s for s in sqls), (
            "Re-queue path must bump last_checked_at: the audit just "
            "checked the property over HTTP, the re-queue only signals "
            "Phase 2 should confirm."
        )

    async def test_price_drift_marks_idle(self):
        conn = _capture_conn()
        signal = _signal(current_price=275000)  # stored is 300000
        candidate = _candidate(latest_price=300000)

        outcome = await decide_and_apply(conn, candidate, signal)

        assert outcome == "re_queued_drift"
        sqls = _executed_sqls(conn)
        assert any("scrape_status   = 'idle'" in s for s in sqls)
        # Same invariant as the removal-signal case.
        assert any("last_checked_at = now()" in s for s in sqls)

    async def test_price_match_does_not_mark_idle(self):
        conn = _capture_conn()
        signal = _signal(current_price=300000)
        candidate = _candidate(latest_price=300000)

        outcome = await decide_and_apply(conn, candidate, signal)

        assert outcome == "unchanged"
        # Only the last_checked_at refresh should have run.
        sqls = _executed_sqls(conn)
        assert any("last_checked_at = now()" in s for s in sqls)
        assert not any("scrape_status = 'idle'" in s for s in sqls)

    async def test_current_price_none_does_not_fire_drift(self):
        """HTTP read returned no price -> treat as 'we don't know',
        don't churn Phase 2. Phase 2 will catch real drift via its
        normal card-hash mechanism."""
        conn = _capture_conn()
        signal = _signal(current_price=None)
        candidate = _candidate(latest_price=300000)

        outcome = await decide_and_apply(conn, candidate, signal)

        assert outcome == "unchanged"

    async def test_status_drift_marks_idle(self):
        conn = _capture_conn()
        signal = _signal(current_status_text="SOLD STC")
        candidate = _candidate(latest_status_name=None)  # stored: available

        outcome = await decide_and_apply(conn, candidate, signal)

        assert outcome == "re_queued_drift"

    async def test_status_match_no_drift(self):
        """Symmetric-substring comparison: 'Sold STC' and 'SOLD STC'
        should NOT trigger a re-queue."""
        conn = _capture_conn()
        signal = _signal(current_status_text="Sold STC")
        candidate = _candidate(latest_status_name="SOLD STC")

        outcome = await decide_and_apply(conn, candidate, signal)

        assert outcome == "unchanged"

    async def test_unchanged_refreshes_last_checked_at(self):
        conn = _capture_conn()
        signal = _signal(current_price=300000)
        candidate = _candidate(latest_price=300000)

        await decide_and_apply(conn, candidate, signal)

        sqls = _executed_sqls(conn)
        assert any("last_checked_at = now()" in s for s in sqls)
        # The bump took the listing_id as its parameter.
        bump_call = conn.execute.await_args_list[0]
        assert bump_call.args[1] == "P1"

    async def test_removal_wins_over_price_check(self):
        """Removal must short-circuit before price is consulted, so a
        removed property with stale-but-matching price still re-queues."""
        conn = _capture_conn()
        signal = _signal(removed=True, current_price=300000)
        candidate = _candidate(latest_price=300000)

        outcome = await decide_and_apply(conn, candidate, signal)

        assert outcome == "re_queued_removed"


# ---------------------------------------------------------------------------
# check_property — HTTP I/O
# ---------------------------------------------------------------------------


class _MockResponse:
    """Minimal aiohttp-shaped response context manager."""
    def __init__(self, status: int, text: str = ""):
        self.status = status
        self._text = text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def text(self):
        return self._text


def _mock_session(response: _MockResponse):
    session = MagicMock()
    session.get = MagicMock(return_value=response)
    return session


class TestCheckPropertyHttp:
    async def test_404_short_circuits_to_removed_without_text_read(self):
        import asyncio
        response = _MockResponse(status=404, text="")
        session = _mock_session(response)
        semaphore = asyncio.Semaphore(1)

        signal = await check_property(session, "P1", semaphore)

        assert signal.removed is True
        assert signal.http_status == 404
        assert signal.error is None

    async def test_410_treated_same_as_404(self):
        import asyncio
        response = _MockResponse(status=410, text="")
        session = _mock_session(response)
        semaphore = asyncio.Semaphore(1)

        signal = await check_property(session, "P1", semaphore)

        assert signal.removed is True
        assert signal.http_status == 410

    async def test_200_with_banner_html_returns_removed_true(self):
        import asyncio
        html = (
            '<div class="propertyUnpublished__warningMessageContainer">'
            'This property has been removed by the agent.</div>'
        )
        response = _MockResponse(status=200, text=html)
        session = _mock_session(response)
        semaphore = asyncio.Semaphore(1)

        signal = await check_property(session, "P1", semaphore)

        assert signal.http_status == 200
        assert signal.removed is True

    async def test_200_with_live_page_html_returns_removed_false(self):
        html = pack_page(listing_root(price="£300,000", tags=()))
        response = _MockResponse(status=200, text=html)
        session = _mock_session(response)
        semaphore = asyncio.Semaphore(1)

        signal = await check_property(session, "P1", semaphore)

        assert signal.http_status == 200
        assert signal.removed is False
        assert signal.current_price == 300000
        # Read, no status tag: available, reported as "" (not unknown).
        assert signal.current_status_text == ""
        assert signal.unreadable is False
        assert signal.branch_id == 1234
        assert signal.branch_name == "Example Estates, Townsville"

    async def test_200_sold_stc_page_reports_tag(self):
        session = _mock_session(_MockResponse(status=200, text=pack_page(listing_root())))

        signal = await check_property(session, "P1", asyncio.Semaphore(1))

        assert signal.current_price == 350000
        assert signal.current_status_text == "SOLD_STC"

    async def test_status_matched_against_passed_statuses(self):
        session = _mock_session(_MockResponse(status=200, text=pack_page(listing_root())))

        signal = await check_property(
            session, "P1", asyncio.Semaphore(1),
            known_statuses=frozenset({"UNDEROFFER"}),
        )

        assert signal.current_status_text == ""

    async def test_unknown_tag_is_logged(self, caplog):
        html = pack_page(listing_root(tags=("NEW_HOME",)))
        session = _mock_session(_MockResponse(status=200, text=html))

        with caplog.at_level(logging.INFO, logger="workers.freshness_audit"):
            signal = await check_property(session, "P1", asyncio.Semaphore(1))

        assert signal.current_status_text == ""
        records = [r for r in caplog.records if "match no status" in r.getMessage()]
        assert records and records[0].tags == "NEW_HOME"
        assert records[0].listing_id == "P1"

    async def test_200_without_page_model_is_unreadable(self):
        html = (
            "<script>window.PAGE_MODEL.propertyData = "
            '{"prices":{"primaryPrice":"£300,000"}};</script>'
        )
        session = _mock_session(_MockResponse(status=200, text=html))

        signal = await check_property(session, "P1", asyncio.Semaphore(1))

        assert signal.error is None
        assert signal.removed is False
        assert signal.unreadable is True
        assert signal.current_price is None
        assert signal.current_status_text is None

    async def test_page_with_status_but_no_price_is_readable(self):
        session = _mock_session(_MockResponse(status=200, text=pack_page(listing_root(price="POA"))))

        signal = await check_property(session, "P1", asyncio.Semaphore(1))

        assert signal.unreadable is False
        assert signal.current_price is None
        assert signal.current_status_text == "SOLD_STC"

    async def test_page_with_neither_price_nor_tags_is_unreadable(self):
        html = pack_page(listing_root(price="POA", tags=None))
        session = _mock_session(_MockResponse(status=200, text=html))

        signal = await check_property(session, "P1", asyncio.Semaphore(1))

        assert signal.unreadable is True

    async def test_ac35_sold_stc_page_with_new_price_requeues_for_drift(self):
        """AC-35 on a synthetic page: stored snapshot is available at a
        different price; the page reads price, Sold STC and branch ID and
        the listing is re-queued for drift."""
        session = _mock_session(_MockResponse(status=200, text=pack_page(listing_root())))
        signal = await check_property(session, "P1", asyncio.Semaphore(1))
        conn = _capture_conn()

        outcome = await decide_and_apply(
            conn, _candidate(latest_price=365000, latest_status_name=None), signal,
        )

        assert (signal.current_price, signal.current_status_text, signal.branch_id) == (
            350000, "SOLD_STC", 1234,
        )
        assert outcome == "re_queued_drift"

    async def test_timeout_error_names_the_exception(self):
        """str() of asyncio.TimeoutError is empty; the error must still say
        what happened."""
        session = MagicMock()
        session.get = MagicMock(side_effect=asyncio.TimeoutError())

        signal = await check_property(session, "P1", asyncio.Semaphore(1))

        assert signal.error == "TimeoutError"
        assert signal.http_status is None
        assert signal.removed is False

    async def test_client_error_keeps_type_and_message(self):
        import aiohttp
        session = MagicMock()
        session.get = MagicMock(side_effect=aiohttp.ClientConnectionError("reset by peer"))

        signal = await check_property(session, "P1", asyncio.Semaphore(1))

        assert signal.error == "ClientConnectionError: reset by peer"

    async def test_500_returns_error_signal_not_treated_as_removed(self):
        """5xx is a transient/server error: don't act on it, don't queue
        for re-scrape. The candidate is left untouched and tried again
        on the next audit."""
        import asyncio
        response = _MockResponse(status=503, text="")
        session = _mock_session(response)
        semaphore = asyncio.Semaphore(1)

        signal = await check_property(session, "P1", semaphore)

        assert signal.removed is False
        assert signal.error == "HTTP 503"


# ---------------------------------------------------------------------------
# Handler signature + registry
# ---------------------------------------------------------------------------


class TestHandlerRegistration:
    def test_freshness_audit_handler_is_coroutine(self):
        assert inspect.iscoroutinefunction(freshness_audit_handler)

    def test_freshness_audit_key_in_task_handlers(self):
        assert "freshness_audit" in TASK_HANDLERS
        assert TASK_HANDLERS["freshness_audit"] is freshness_audit_handler


# ---------------------------------------------------------------------------
# fetch_candidates SQL — exclude already-removed properties
# ---------------------------------------------------------------------------


class TestFetchCandidatesExcludesRemoved:
    """Regression guard: fetch_candidates must NOT pull already-removed
    properties into the audit batch.

    Removal is terminal under the same listing_id - Rightmove gives
    re-listings new ids. Including removed properties burns audit
    capacity (and one Rightmove HTTP request each) on confirming
    something we already know.
    """

    async def test_query_filters_off_the_market_status_name(self):
        """Read-level assertion: the SQL contains the exclusion clause.
        This is a syntactic guard - if someone rewrites the query and
        drops the filter, this test catches it without needing a live DB."""
        import inspect as _inspect
        source = _inspect.getsource(fetch_candidates)
        assert "off the market" in source.lower(), (
            "fetch_candidates must exclude already-OFF-THE-MARKET "
            "properties; expected 'off the market' filter in the query"
        )
        # Specifically the LOWER comparison form we use. After the
        # v_listing_latest refactor the filter is on the joined
        # statuses.name (aliased s), not on a subquery-aliased column.
        assert "lower(s.name)" in source.lower(), (
            "fetch_candidates must use case-insensitive comparison "
            "against 'off the market' on the joined statuses table"
        )

    async def test_call_executes_filtered_query_against_mock_conn(self):
        """Behavioural assertion: call fetch_candidates with a mock conn
        that records the SQL it was passed, and confirm the filter is
        actually being sent to Postgres (not just present in source)."""
        conn = MagicMock()
        conn.fetch = AsyncMock(return_value=[])

        await fetch_candidates(conn, batch_size=10)

        conn.fetch.assert_awaited_once()
        sql = conn.fetch.await_args.args[0]
        # The filter must be in the WHERE clause that runs in production.
        normalised = " ".join(sql.split()).lower()
        assert "lower(s.name) <> 'off the market'" in normalised
        # The query must read from the v_listing_latest view (Alembic
        # 014) rather than re-inlining the DISTINCT ON.
        assert "from v_listing_latest" in normalised
        # And it must still be ordered by last_checked_at NULLS first.
        assert "last_checked_at nulls first" in normalised


# ---------------------------------------------------------------------------
# run_freshness_audit — summary counts
# ---------------------------------------------------------------------------


class _Acquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *exc):
        return False


def _pool(conn):
    """A stand-in asyncpg pool whose every connection is `conn`."""
    pool = MagicMock()
    pool.acquire = MagicMock(side_effect=lambda: _Acquire(conn))
    pool.close = AsyncMock()
    return pool


class TestRunFreshnessAuditSummary:
    """Drives run_freshness_audit() with a mock connection and a stubbed
    check_property(), so only the summary logic is under test."""

    @pytest.fixture
    def audit(self, monkeypatch):
        candidates = [
            {"listing_id": "LIVE", "latest_price": 300000, "latest_status_name": None, "last_checked_at": None},
            {"listing_id": "DRIFT", "latest_price": 300000, "latest_status_name": None, "last_checked_at": None},
            {"listing_id": "BLANK", "latest_price": 300000, "latest_status_name": None, "last_checked_at": None},
            {"listing_id": "GONE", "latest_price": 300000, "latest_status_name": None, "last_checked_at": None},
            {"listing_id": "DOWN", "latest_price": 300000, "latest_status_name": None, "last_checked_at": None},
        ]
        signals = {
            "LIVE": _signal(listing_id="LIVE", current_price=300000, current_status_text=""),
            "DRIFT": _signal(listing_id="DRIFT", current_price=300000, current_status_text="SOLD_STC"),
            "BLANK": _signal(listing_id="BLANK", unreadable=True),
            # Removed pages are often unreadable too; they are not counted.
            "GONE": _signal(listing_id="GONE", removed=True, unreadable=True),
            "DOWN": _signal(listing_id="DOWN", http_status=503, error="HTTP 503"),
        }

        conn = MagicMock()
        conn.execute = AsyncMock()
        conn.close = AsyncMock()

        async def fetch(sql, *args):
            if "from statuses" in sql.lower():
                return [{"name": "SOLD STC"}, {"name": "OFF THE MARKET"}]
            return candidates

        conn.fetch = AsyncMock(side_effect=fetch)
        monkeypatch.setattr(freshness_audit.asyncpg, "create_pool", AsyncMock(return_value=_pool(conn)))

        seen_statuses = []

        async def fake_check(session, listing_id, semaphore, timeout_seconds=15, known_statuses=None):
            seen_statuses.append(known_statuses)
            return signals[listing_id]

        monkeypatch.setattr(freshness_audit, "check_property", fake_check)
        return {"conn": conn, "signals": signals, "seen_statuses": seen_statuses}

    async def test_counts_add_up_and_unreadable_is_reported(self, audit):
        stats = await run_freshness_audit(batch_size=5, concurrency=2)

        assert stats == {
            "checked": 5,
            "re_queued_removed": 1,
            "re_queued_drift": 1,
            "unchanged": 2,
            "errors": 1,
            "unreadable": 1,
            "agents_recorded": 0,
            "sizes_corrected": 0,
            "floorplans_queued": 0,
        }
        buckets = (
            stats["re_queued_removed"] + stats["re_queued_drift"]
            + stats["unchanged"] + stats["errors"]
        )
        assert buckets == stats["checked"]

    async def test_status_names_loaded_once_and_passed_to_every_check(self, audit):
        await run_freshness_audit(batch_size=5, concurrency=2)

        assert audit["seen_statuses"] == [frozenset({"SOLDSTC"})] * 5
        status_queries = [
            c for c in audit["conn"].fetch.await_args_list
            if "from statuses" in c.args[0].lower()
        ]
        assert len(status_queries) == 1

    async def test_warns_when_most_pages_are_unreadable(self, audit, caplog):
        for key in ("LIVE", "DRIFT"):
            audit["signals"][key] = _signal(listing_id=key, unreadable=True)

        with caplog.at_level(logging.WARNING, logger="workers.freshness_audit"):
            stats = await run_freshness_audit(batch_size=5, concurrency=2)

        assert stats["unreadable"] == 3
        assert any("page format may have changed" in r.getMessage() for r in caplog.records)

    async def test_no_warning_when_pages_are_read(self, audit, caplog):
        with caplog.at_level(logging.WARNING, logger="workers.freshness_audit"):
            await run_freshness_audit(batch_size=5, concurrency=2)

        assert not any("page format may have changed" in r.getMessage() for r in caplog.records)

    async def test_empty_batch_reports_zero_unreadable(self, monkeypatch):
        conn = MagicMock()
        conn.fetch = AsyncMock(return_value=[])
        conn.close = AsyncMock()
        monkeypatch.setattr(freshness_audit.asyncpg, "create_pool", AsyncMock(return_value=_pool(conn)))

        stats = await run_freshness_audit(batch_size=5)

        assert stats["checked"] == 0
        assert stats["unreadable"] == 0


# ---------------------------------------------------------------------------
# record_agent — FR-9.6, the agent from the page the check already read
# ---------------------------------------------------------------------------


class TestRecordAgent:
    @pytest.fixture
    def listings(self, monkeypatch):
        repo = MagicMock()
        repo.record_checked_agent = AsyncMock(return_value="agent_set")
        monkeypatch.setattr(freshness_audit, "ListingRepository", MagicMock(return_value=repo))
        return repo

    @pytest.mark.parametrize("signal", [
        _signal(branch_id=None),                               # page has no agent
        _signal(removed=True, branch_id=245048),               # removed page: not a live listing
        _signal(error="HTTP 503", http_status=503, branch_id=6443),
    ])
    async def test_nothing_recorded_without_a_live_agent(self, listings, signal):
        assert await freshness_audit.record_agent(MagicMock(), signal) is False
        listings.record_checked_agent.assert_not_awaited()

    async def test_live_page_records_the_branch_as_text(self, listings):
        signal = _signal(listing_id="94556889", current_price=350000, current_status_text="SOLD_STC",
                         branch_id=6443, branch_name="Parkers, Woodley")

        assert await freshness_audit.record_agent(MagicMock(), signal) is True
        listings.record_checked_agent.assert_awaited_once_with("94556889", "6443", "Parkers, Woodley")

    @pytest.mark.parametrize("outcome", ["unchanged", "no_row"])
    async def test_only_a_set_agent_counts(self, listings, outcome):
        listings.record_checked_agent.return_value = outcome
        assert await freshness_audit.record_agent(MagicMock(), _signal(branch_id=6443)) is False

    async def test_database_error_is_logged_not_raised(self, listings, caplog):
        listings.record_checked_agent.side_effect = RuntimeError("connection lost")

        with caplog.at_level(logging.WARNING, logger="workers.freshness_audit"):
            assert await freshness_audit.record_agent(MagicMock(), _signal(branch_id=6443)) is False

        assert any("Could not record the agent" in r.getMessage() for r in caplog.records)

    async def test_audit_counts_agents_recorded(self, monkeypatch):
        candidates = [
            {"listing_id": "A", "latest_price": 300000, "latest_status_name": None, "last_checked_at": None},
            {"listing_id": "B", "latest_price": 300000, "latest_status_name": None, "last_checked_at": None},
        ]
        conn = MagicMock()
        conn.execute = AsyncMock()
        conn.fetch = AsyncMock(side_effect=lambda sql, *a: [] if "from statuses" in sql.lower() else candidates)
        monkeypatch.setattr(freshness_audit.asyncpg, "create_pool", AsyncMock(return_value=_pool(conn)))

        async def fake_check(session, listing_id, semaphore, timeout_seconds=15, known_statuses=None):
            return _signal(listing_id=listing_id, current_price=300000, current_status_text="",
                           branch_id=6443 if listing_id == "A" else None)

        monkeypatch.setattr(freshness_audit, "check_property", fake_check)
        recorded = AsyncMock(side_effect=lambda pool, signal: signal.branch_id is not None)
        monkeypatch.setattr(freshness_audit, "record_agent", recorded)

        stats = await run_freshness_audit(batch_size=2)

        assert stats["agents_recorded"] == 1
        assert stats["unchanged"] == 2
        assert recorded.await_count == 2


# ---------------------------------------------------------------------------
# record_size — FR-4.14, the size from the page the check already read
# ---------------------------------------------------------------------------


class TestRecordSize:
    @pytest.fixture
    def snapshots(self, monkeypatch):
        repo = MagicMock()
        repo.correct_size = AsyncMock(return_value=True)
        monkeypatch.setattr(freshness_audit, "SnapshotRepository", MagicMock(return_value=repo))
        return repo

    @pytest.mark.parametrize("signal", [
        _signal(size=928, size_read=False),                    # no sizings list: says nothing
        _signal(removed=True, size=928, size_read=True),       # removed page: not a live listing
        _signal(error="HTTP 503", http_status=503, size=928, size_read=True),
    ])
    async def test_nothing_written_without_a_live_size(self, snapshots, signal):
        assert await freshness_audit.record_size(MagicMock(), signal) is False
        snapshots.correct_size.assert_not_awaited()

    @pytest.mark.parametrize("size", [928, None])
    async def test_live_page_writes_its_size(self, snapshots, size):
        signal = _signal(listing_id="94556889", size=size, size_read=True)

        assert await freshness_audit.record_size(MagicMock(), signal) is True
        snapshots.correct_size.assert_awaited_once_with("94556889", size)

    async def test_only_a_changed_size_counts(self, snapshots):
        snapshots.correct_size.return_value = False
        assert await freshness_audit.record_size(MagicMock(), _signal(size=928, size_read=True)) is False

    async def test_database_error_is_logged_not_raised(self, snapshots, caplog):
        snapshots.correct_size.side_effect = RuntimeError("connection lost")

        with caplog.at_level(logging.WARNING, logger="workers.freshness_audit"):
            assert await freshness_audit.record_size(MagicMock(), _signal(size=928, size_read=True)) is False

        assert any("Could not correct the size" in r.getMessage() for r in caplog.records)

    async def test_audit_counts_sizes_corrected(self, monkeypatch):
        candidates = [
            {"listing_id": "A", "latest_price": 300000, "latest_status_name": None, "last_checked_at": None},
            {"listing_id": "B", "latest_price": 300000, "latest_status_name": None, "last_checked_at": None},
        ]
        conn = MagicMock()
        conn.execute = AsyncMock()
        conn.fetch = AsyncMock(side_effect=lambda sql, *a: [] if "from statuses" in sql.lower() else candidates)
        monkeypatch.setattr(freshness_audit.asyncpg, "create_pool", AsyncMock(return_value=_pool(conn)))

        async def fake_check(session, listing_id, semaphore, timeout_seconds=15, known_statuses=None):
            return _signal(listing_id=listing_id, current_price=300000, current_status_text="",
                           size=928, size_read=listing_id == "A")

        monkeypatch.setattr(freshness_audit, "check_property", fake_check)
        written = AsyncMock(side_effect=lambda pool, signal: signal.size_read)
        monkeypatch.setattr(freshness_audit, "record_size", written)

        stats = await run_freshness_audit(batch_size=2)

        assert stats["sizes_corrected"] == 1
        assert stats["unchanged"] == 2
        assert written.await_count == 2


# ---------------------------------------------------------------------------
# record_floorplans — FR-7.15, the floorplans from the page the check read
# ---------------------------------------------------------------------------


class TestRecordFloorplans:
    PLANS = ["https://media/a.png", "https://media/b.jpeg"]

    @pytest.fixture
    def queued(self, monkeypatch):
        import workers.task_queue as task_queue
        monkeypatch.setattr(freshness_audit, "new_urls", AsyncMock(side_effect=lambda conn, lid, urls: urls[1:]))
        trigger = AsyncMock(return_value=11)
        monkeypatch.setattr(task_queue, "trigger_floorplan_download", trigger)
        return trigger

    @staticmethod
    def pool():
        conn = MagicMock()
        return _pool(conn)

    @pytest.mark.parametrize("signal", [
        _signal(floorplans=None),
        _signal(floorplans=[]),
        _signal(removed=True, floorplans=["https://media/a.png"]),
        _signal(error="HTTP 503", http_status=503, floorplans=["https://media/a.png"]),
    ])
    async def test_nothing_queued_without_live_floorplans(self, queued, signal):
        assert await freshness_audit.record_floorplans(self.pool(), signal) is False
        queued.assert_not_awaited()

    async def test_new_floorplans_are_queued(self, queued):
        signal = _signal(listing_id="94253073", floorplans=self.PLANS)
        assert await freshness_audit.record_floorplans(self.pool(), signal) is True
        queued.assert_awaited_once_with("94253073", self.PLANS[1:])

    async def test_all_stored_or_already_waiting_counts_as_none(self, queued, monkeypatch):
        assert await freshness_audit.record_floorplans(self.pool(), _signal(floorplans=self.PLANS[:1])) is False
        queued.return_value = None                       # the same task is waiting
        assert await freshness_audit.record_floorplans(self.pool(), _signal(floorplans=self.PLANS)) is False

    async def test_a_failure_is_logged_not_raised(self, queued, monkeypatch, caplog):
        monkeypatch.setattr(freshness_audit, "new_urls", AsyncMock(side_effect=RuntimeError("db down")))
        with caplog.at_level(logging.WARNING, logger="workers.freshness_audit"):
            assert await freshness_audit.record_floorplans(self.pool(), _signal(floorplans=self.PLANS)) is False
        assert any("Could not queue the floorplans" in r.getMessage() for r in caplog.records)
