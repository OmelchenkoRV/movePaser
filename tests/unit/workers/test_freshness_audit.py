"""
Unit tests for workers/freshness_audit.py.

Covers:
- Pure helpers (`detect_removal`, `parse_property_data`,
  `extract_price_and_status`) - no network, no DB.
- `decide_and_apply()` outcomes for the four code paths:
    - removal signal -> re_queued_removed (UPDATE to idle)
    - price drift    -> re_queued_drift   (UPDATE to idle)
    - status drift   -> re_queued_drift   (UPDATE to idle)
    - no drift       -> unchanged         (UPDATE last_checked_at)
    - error          -> error             (no UPDATE)
- `check_property()` short-circuit on 404/410 returning removed=True
  without parsing HTML.
- Signatures: the handler is a coroutine and registered in TASK_HANDLERS.
"""
import inspect
import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from workers.freshness_audit import (
    FreshnessSignal,
    detect_removal,
    parse_property_data,
    extract_price_and_status,
    decide_and_apply,
    check_property,
    fetch_candidates,
)
from workers.task_handlers import TASK_HANDLERS, freshness_audit_handler


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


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


class TestParsePropertyData:
    def test_extracts_propertydata_object(self):
        html = (
            '<script>window.PAGE_MODEL.propertyData = '
            '{"prices":{"primaryPrice":"£300,000"},"status":"FOR_SALE"};</script>'
        )
        result = parse_property_data(html)
        assert result is not None
        assert result["prices"]["primaryPrice"] == "£300,000"
        assert result["status"] == "FOR_SALE"

    def test_returns_none_when_pattern_absent(self):
        html = "<html><body>no page model here</body></html>"
        assert parse_property_data(html) is None

    def test_returns_none_on_invalid_json(self):
        html = "<script>window.PAGE_MODEL.propertyData = {invalid json};</script>"
        assert parse_property_data(html) is None


class TestExtractPriceAndStatus:
    def test_price_parsed_from_primary_price_string(self):
        price, status = extract_price_and_status(
            {"prices": {"primaryPrice": "£300,000"}}
        )
        assert price == 300000

    def test_price_strips_non_digit_characters(self):
        price, _ = extract_price_and_status(
            {"prices": {"primaryPrice": "  £1,250,000 pcm"}}
        )
        assert price == 1250000

    def test_price_none_when_missing(self):
        price, _ = extract_price_and_status({"prices": {}})
        assert price is None

    def test_status_from_dict_field(self):
        _, status = extract_price_and_status(
            {"status": {"publishedStatus": "SOLD_STC"}}
        )
        assert status == "SOLD_STC"

    def test_status_from_string_field(self):
        _, status = extract_price_and_status({"status": "UNDER_OFFER"})
        assert status == "UNDER_OFFER"

    def test_status_none_when_absent(self):
        _, status = extract_price_and_status({})
        assert status is None


# ---------------------------------------------------------------------------
# decide_and_apply — DB write decisions
# ---------------------------------------------------------------------------


def _signal(**kwargs):
    """Build a FreshnessSignal with sensible defaults."""
    defaults = dict(
        property_id="P1",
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
        property_id="P1",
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
        # The bump took the property_id as its parameter.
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
        import asyncio
        html = (
            '<script>window.PAGE_MODEL.propertyData = '
            '{"prices":{"primaryPrice":"£300,000"}};</script>'
        )
        response = _MockResponse(status=200, text=html)
        session = _mock_session(response)
        semaphore = asyncio.Semaphore(1)

        signal = await check_property(session, "P1", semaphore)

        assert signal.http_status == 200
        assert signal.removed is False
        assert signal.current_price == 300000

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

    Removal is terminal under the same property_id - Rightmove gives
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
        # v_property_latest refactor the filter is on the joined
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
        # The query must read from the v_property_latest view (Alembic
        # 014) rather than re-inlining the DISTINCT ON.
        assert "from v_property_latest" in normalised
        # And it must still be ordered by last_checked_at NULLS first.
        assert "last_checked_at nulls first" in normalised
