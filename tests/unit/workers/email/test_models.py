"""
Unit tests for workers/email/models.py.

Focuses on the new `Badge.REMOVED` work:
  - PropertySnapshot.is_removed property
  - PropertySnapshot.primary_badge precedence (REMOVED outranks BACK TO
    MARKET / SOLD STC / UNDER OFFER inside a status_change)
  - summarize_badges includes 'removed' in the summary string
  - Existing badges unchanged (regression guard)
"""
from datetime import datetime

import pytest

from workers.email.models import (
    Badge,
    ChangeType,
    PropertySnapshot,
    summarize_badges,
)

pytestmark = [pytest.mark.unit]


def _snapshot(**overrides) -> PropertySnapshot:
    """Build a PropertySnapshot with sensible defaults; override anything."""
    defaults = dict(
        snapshot_id=1,
        property_id="P1",
        url="https://www.rightmove.co.uk/properties/P1",
        price=300000,
        bedrooms="3",
        property_type="Terraced house",
        offer_type="For sale",
        status=None,
        display_address="Test St, Town, AB1 2CD",
        description="A house.",
        added_on=None,
        reduced_on=None,
        created_at=datetime.now(),
        change_type=ChangeType.NEW,
        previous_price=None,
        previous_status=None,
    )
    defaults.update(overrides)
    return PropertySnapshot(**defaults)


# ---------------------------------------------------------------------------
# is_removed
# ---------------------------------------------------------------------------


class TestIsRemoved:
    def test_status_removed_uppercase(self):
        snap = _snapshot(status="REMOVED")
        assert snap.is_removed is True

    def test_status_removed_lowercase(self):
        # Scraper writes 'removed' (lowercase) via _handle_removed_property.
        snap = _snapshot(status="removed")
        assert snap.is_removed is True

    def test_status_none_returns_false(self):
        assert _snapshot(status=None).is_removed is False

    def test_status_for_sale_returns_false(self):
        assert _snapshot(status="Available").is_removed is False

    def test_status_sold_stc_returns_false(self):
        assert _snapshot(status="SOLD STC").is_removed is False


# ---------------------------------------------------------------------------
# primary_badge precedence
# ---------------------------------------------------------------------------


class TestPrimaryBadgeRemoved:
    def test_status_change_to_removed_wins(self):
        snap = _snapshot(
            change_type=ChangeType.STATUS_CHANGE,
            status="removed",
            previous_status=None,
        )
        assert snap.primary_badge is Badge.REMOVED

    def test_removed_outranks_back_to_market(self):
        """If by some quirk a snapshot is both REMOVED and matches the
        back-to-market shape (previous was SOLD STC, current is REMOVED -
        but is_back_to_market would require current NOT to be sold/under
        offer, which REMOVED satisfies), REMOVED still wins."""
        snap = _snapshot(
            change_type=ChangeType.STATUS_CHANGE,
            status="removed",
            previous_status="SOLD STC",
        )
        # is_back_to_market checks: previous had SOLD/UNDER OFFER AND
        # current is not SOLD STC AND not UNDER OFFER. REMOVED satisfies
        # both NOTs, so back_to_market would be True - but REMOVED still
        # wins because it's checked first.
        assert snap.is_back_to_market is True   # the shape matches
        assert snap.is_removed is True
        assert snap.primary_badge is Badge.REMOVED   # but REMOVED wins

    def test_status_change_to_sold_still_returns_sold(self):
        """Regression: REMOVED-aware precedence must not break SOLD STC."""
        snap = _snapshot(
            change_type=ChangeType.STATUS_CHANGE,
            status="SOLD STC",
            previous_status="Available",
        )
        assert snap.primary_badge is Badge.SOLD_STC

    def test_status_change_to_back_to_market_returns_back_to_market(self):
        """Regression: BACK TO MARKET still works when status is neither
        REMOVED nor an inactive badge."""
        snap = _snapshot(
            change_type=ChangeType.STATUS_CHANGE,
            status="Available",
            previous_status="SOLD STC",
        )
        assert snap.primary_badge is Badge.BACK_TO_MARKET

    def test_removed_outranks_new_branch_too(self):
        """A brand-new discovery flagged as 'removed' (rare; would happen
        if Phase 1 discovered an already-withdrawn listing) still gets
        Badge.REMOVED, not Badge.NEW. There's nothing actionable about a
        property that's already gone; the email shouldn't tempt the user
        with a 'NEW' lozenge over a withdrawn listing.

        This is also what makes Issue-1 (the bug shipped in this rev)
        non-recurring: the precedence check sits above EVERY branch,
        not just status_change. A removed snapshot whose price went NULL
        and got classified as 'price_change' by the SQL still surfaces
        as Badge.REMOVED rather than falling through to Badge.UPDATED.
        """
        snap = _snapshot(
            change_type=ChangeType.NEW,
            status="removed",
        )
        assert snap.primary_badge is Badge.REMOVED

    def test_removed_outranks_price_change_branch_with_null_price(self):
        """Regression guard for the Issue-1 bug: a removed snapshot has
        NULL price, the SQL change-type detector flags it as
        'price_change' (NULL is DISTINCT from the previous price), and
        before this fix Badge.PRICE_CHANGE arm fell through to
        Badge.UPDATED because is_price_reduced/is_price_increased both
        require price IS NOT NULL."""
        snap = _snapshot(
            change_type=ChangeType.PRICE_CHANGE,
            status="removed",
            price=None,
            previous_price=300000,
        )
        assert snap.primary_badge is Badge.REMOVED


# ---------------------------------------------------------------------------
# summarize_badges
# ---------------------------------------------------------------------------


class TestSummarizeBadges:
    def test_removed_appears_in_summary(self):
        snap_removed = _snapshot(
            change_type=ChangeType.STATUS_CHANGE,
            status="removed",
            previous_status="Available",   # not in the suppressed set
        )
        snap_new = _snapshot(change_type=ChangeType.NEW)

        summary = summarize_badges([snap_removed, snap_new])

        assert "1 removed" in summary
        assert "1 new" in summary

    def test_removed_counted_correctly_with_multiple(self):
        snaps = [
            _snapshot(
                change_type=ChangeType.STATUS_CHANGE,
                status="removed",
                previous_status="Available",
            )
            for _ in range(3)
        ]
        summary = summarize_badges(snaps)
        assert "3 removed" in summary

    def test_empty_list_returns_empty_string(self):
        assert summarize_badges([]) == ""

    def test_existing_badges_unchanged(self):
        """Regression: adding REMOVED must not break the existing summary
        format. A NEW + SOLD STC mix still reads as it did before."""
        snaps = [
            _snapshot(change_type=ChangeType.NEW),
            _snapshot(
                change_type=ChangeType.STATUS_CHANGE,
                status="SOLD STC",
                previous_status="Available",
            ),
        ]
        summary = summarize_badges(snaps)
        assert "1 new" in summary
        assert "1 Sold STC" in summary
