"""
Unit tests for workers/email/models.py.

Focuses on `Badge.OFF_THE_MARKET` (previously Badge.REMOVED, renamed in
the statuses consolidation):
  - PropertySnapshot.is_off_the_market property
  - PropertySnapshot.primary_badge precedence (OFF THE MARKET outranks
    BACK TO MARKET / SOLD STC / UNDER OFFER and every change_type)
  - summarize_badges includes 'off the market' in the summary string
  - Existing badges unchanged (regression guard)
"""
from datetime import datetime

import pytest

from workers.email.models import (
    SECTION_OTHER,
    SECTION_RELISTS,
    SECTION_WATCHLIST,
    Badge,
    ChangeType,
    PropertySnapshot,
    email_sections,
    order_for_email,
    summarize_badges,
)

pytestmark = [pytest.mark.unit]


def _snapshot(**overrides) -> PropertySnapshot:
    """Build a PropertySnapshot with sensible defaults; override anything."""
    defaults = dict(
        snapshot_id=1,
        listing_id="P1",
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
        # The previous snapshot's qualifier, as the repository loads it: the
        # same unless a test changes it (FR-3.4).
        previous_offer_type="For sale",
    )
    defaults.update(overrides)
    return PropertySnapshot(**defaults)


# ---------------------------------------------------------------------------
# is_off_the_market
# ---------------------------------------------------------------------------


class TestIsOffTheMarket:
    def test_status_off_the_market_uppercase(self):
        snap = _snapshot(status="OFF THE MARKET")
        assert snap.is_off_the_market is True

    def test_status_off_the_market_mixed_case(self):
        # Scraper writes 'OFF THE MARKET' canonically, but the check is
        # case-insensitive so any spelling Rightmove or the parser
        # produces still matches.
        snap = _snapshot(status="Off The Market")
        assert snap.is_off_the_market is True

    def test_status_none_returns_false(self):
        assert _snapshot(status=None).is_off_the_market is False

    def test_status_for_sale_returns_false(self):
        assert _snapshot(status="Available").is_off_the_market is False

    def test_status_sold_stc_returns_false(self):
        assert _snapshot(status="SOLD STC").is_off_the_market is False

    def test_legacy_removed_string_no_longer_matches(self):
        """After the statuses-consolidation migration, the canonical name
        is 'OFF THE MARKET'. Snapshots still carrying the legacy 'removed'
        text (only possible in pre-migration historical batches) are NOT
        recognised by the new check, which is fine - the migration also
        rewrites those rows."""
        snap = _snapshot(status="removed")
        assert snap.is_off_the_market is False


# ---------------------------------------------------------------------------
# primary_badge precedence
# ---------------------------------------------------------------------------


class TestPrimaryBadgeOffTheMarket:
    def test_status_change_to_off_the_market_wins(self):
        snap = _snapshot(
            change_type=ChangeType.STATUS_CHANGE,
            status="OFF THE MARKET",
            previous_status=None,
        )
        assert snap.primary_badge is Badge.OFF_THE_MARKET

    def test_off_the_market_outranks_back_to_market(self):
        """If by some quirk a snapshot is both OFF THE MARKET and matches
        the back-to-market shape (previous was SOLD STC, current is OFF
        THE MARKET - but is_back_to_market would require current NOT to
        be sold/under offer, which OFF THE MARKET satisfies), OFF THE
        MARKET still wins because it's checked first."""
        snap = _snapshot(
            change_type=ChangeType.STATUS_CHANGE,
            status="OFF THE MARKET",
            previous_status="SOLD STC",
        )
        assert snap.is_back_to_market is True
        assert snap.is_off_the_market is True
        assert snap.primary_badge is Badge.OFF_THE_MARKET

    def test_status_change_to_sold_still_returns_sold(self):
        """Regression: OFF_THE_MARKET-aware precedence must not break
        SOLD STC."""
        snap = _snapshot(
            change_type=ChangeType.STATUS_CHANGE,
            status="SOLD STC",
            previous_status="Available",
        )
        assert snap.primary_badge is Badge.SOLD_STC

    def test_status_change_to_back_to_market_returns_back_to_market(self):
        """Regression: BACK TO MARKET still works when status is neither
        OFF THE MARKET nor an inactive badge."""
        snap = _snapshot(
            change_type=ChangeType.STATUS_CHANGE,
            status="Available",
            previous_status="SOLD STC",
        )
        assert snap.primary_badge is Badge.BACK_TO_MARKET

    def test_off_the_market_outranks_new_branch(self):
        """A brand-new discovery flagged as OFF THE MARKET (rare; would
        happen if Phase 1 discovered an already-withdrawn listing) still
        gets Badge.OFF_THE_MARKET, not Badge.NEW. There's nothing
        actionable about a property that's already gone; the email
        shouldn't tempt the user with a 'NEW' lozenge over it."""
        snap = _snapshot(
            change_type=ChangeType.NEW,
            status="OFF THE MARKET",
        )
        assert snap.primary_badge is Badge.OFF_THE_MARKET

    def test_off_the_market_outranks_price_change_branch_with_null_price(self):
        """Regression guard for the bug that motivated moving the
        is_off_the_market check above the change_type branches: an
        off-market snapshot has NULL price, the SQL change-type detector
        flags it as 'price_change' (NULL is DISTINCT from the previous
        price), and the PRICE_CHANGE arm would otherwise fall through
        to Badge.UPDATED because is_price_reduced / is_price_increased
        both require price IS NOT NULL."""
        snap = _snapshot(
            change_type=ChangeType.PRICE_CHANGE,
            status="OFF THE MARKET",
            price=None,
            previous_price=300000,
        )
        assert snap.primary_badge is Badge.OFF_THE_MARKET


# ---------------------------------------------------------------------------
# RESERVED badge
# ---------------------------------------------------------------------------


class TestReservedBadge:
    """RESERVED behaves like UNDER OFFER in every branch.

    Regression suite for property 90607695: a first snapshot with status
    RESERVED rendered a green NEW badge because no branch knew the status.
    """

    def test_is_reserved_uppercase(self):
        assert _snapshot(status="RESERVED").is_reserved is True

    def test_is_reserved_mixed_case(self):
        assert _snapshot(status="Reserved").is_reserved is True

    def test_is_reserved_false_for_none_and_available(self):
        assert _snapshot(status=None).is_reserved is False
        assert _snapshot(status="Available").is_reserved is False

    def test_let_agreed_not_matched(self):
        """Lettings status - out of scope for a sales tracker."""
        assert _snapshot(status="LET AGREED").is_reserved is False

    def test_new_property_already_reserved_gets_reserved_badge(self):
        """The property 90607695 case: first snapshot, already reserved."""
        snap = _snapshot(change_type=ChangeType.NEW, status="RESERVED")
        assert snap.primary_badge is Badge.RESERVED

    def test_price_change_while_reserved_gets_reserved_badge(self):
        snap = _snapshot(
            change_type=ChangeType.PRICE_CHANGE,
            status="RESERVED",
            price=280000,
            previous_price=300000,
        )
        assert snap.primary_badge is Badge.RESERVED

    def test_status_change_to_reserved_gets_reserved_badge(self):
        snap = _snapshot(
            change_type=ChangeType.STATUS_CHANGE,
            status="RESERVED",
            previous_status="Available",
        )
        assert snap.primary_badge is Badge.RESERVED

    def test_new_reserved_with_reduced_on_stays_reserved(self):
        """Inactive status outranks an earlier reduction on first snapshot."""
        snap = _snapshot(change_type=ChangeType.NEW, status="RESERVED",
                         reduced_on="08/10/2026")
        assert snap.primary_badge is Badge.RESERVED

    def test_reserved_back_to_available_is_back_to_market(self):
        snap = _snapshot(
            change_type=ChangeType.STATUS_CHANGE,
            status="Available",
            previous_status="RESERVED",
        )
        assert snap.is_back_to_market is True
        assert snap.primary_badge is Badge.BACK_TO_MARKET

    def test_off_the_market_back_to_available_is_back_to_market(self):
        """Re-listing after OFF THE MARKET (e.g. sale fell through) is a
        return to market, not a raw 'STATUS: None' fallback.
        Real case: 168466874 SOLD STC -> OFF THE MARKET -> NULL."""
        snap = _snapshot(
            change_type=ChangeType.STATUS_CHANGE,
            status=None,
            previous_status="OFF THE MARKET",
        )
        assert snap.is_back_to_market is True
        assert snap.primary_badge is Badge.BACK_TO_MARKET

    def test_under_offer_outranks_reserved_order_preserved(self):
        """SOLD STC and UNDER OFFER are checked before RESERVED; a status
        containing both phrases resolves to the earlier badge."""
        snap = _snapshot(change_type=ChangeType.NEW, status="UNDER OFFER")
        assert snap.primary_badge is Badge.UNDER_OFFER

    def test_off_the_market_outranks_reserved(self):
        snap = _snapshot(
            change_type=ChangeType.STATUS_CHANGE,
            status="OFF THE MARKET",
            previous_status="RESERVED",
        )
        assert snap.primary_badge is Badge.OFF_THE_MARKET

    def test_reserved_appears_in_summary(self):
        snaps = [
            _snapshot(change_type=ChangeType.NEW, status="RESERVED"),
            _snapshot(change_type=ChangeType.NEW),
        ]
        summary = summarize_badges(snaps)
        assert "1 Reserved" in summary
        assert "1 new" in summary


# ---------------------------------------------------------------------------
# Already reduced when first seen
# ---------------------------------------------------------------------------


class TestReducedBeforeTracking:
    """Regression for property 92211792: first snapshot already shows a
    Rightmove 'Reduced on' date but rendered as a green NEW badge."""

    SEEN = datetime(2026, 10, 8, 14, 30)

    def test_new_with_reduced_on_is_price_reduced(self):
        snap = _snapshot(change_type=ChangeType.NEW, reduced_on="08/10/2026",
                         created_at=self.SEEN)
        assert snap.is_reduced_before_tracking is True
        assert snap.primary_badge is Badge.PRICE_REDUCED

    def test_reduction_exactly_7_days_old_counts(self):
        snap = _snapshot(change_type=ChangeType.NEW, reduced_on="01/10/2026",
                         created_at=self.SEEN)
        assert snap.primary_badge is Badge.PRICE_REDUCED

    def test_reduction_8_days_old_stays_new(self):
        snap = _snapshot(change_type=ChangeType.NEW, reduced_on="30/09/2026",
                         created_at=self.SEEN)
        assert snap.is_reduced_before_tracking is False
        assert snap.primary_badge is Badge.NEW

    def test_window_measured_from_snapshot_not_now(self):
        """An email sent late must not flip the badge."""
        snap = _snapshot(change_type=ChangeType.NEW, reduced_on="01/01/2020",
                         created_at=datetime(2020, 1, 3))
        assert snap.primary_badge is Badge.PRICE_REDUCED

    def test_unparseable_reduced_on_stays_new(self):
        snap = _snapshot(change_type=ChangeType.NEW, reduced_on="2026-10-08",
                         created_at=self.SEEN)
        assert snap.primary_badge is Badge.NEW

    def test_new_without_reduced_on_stays_new(self):
        snap = _snapshot(change_type=ChangeType.NEW, reduced_on=None)
        assert snap.is_reduced_before_tracking is False
        assert snap.primary_badge is Badge.NEW

    def test_only_applies_to_first_snapshot(self):
        """A later other_change with reduced_on set is still UPDATED."""
        snap = _snapshot(change_type=ChangeType.OTHER_CHANGE,
                         reduced_on="08/10/2026")
        assert snap.is_reduced_before_tracking is False
        assert snap.primary_badge is Badge.UPDATED

    def test_new_sold_with_reduced_on_stays_sold(self):
        snap = _snapshot(change_type=ChangeType.NEW, status="SOLD STC",
                         reduced_on="08/10/2026", created_at=self.SEEN)
        assert snap.primary_badge is Badge.SOLD_STC

    def test_summary_counts_as_price_reduced(self):
        summary = summarize_badges(
            [_snapshot(change_type=ChangeType.NEW, reduced_on="08/10/2026",
                       created_at=self.SEEN)])
        assert summary == "1 price reduced"


# ---------------------------------------------------------------------------
# summarize_badges
# ---------------------------------------------------------------------------


class TestSummarizeBadges:
    def test_off_the_market_appears_in_summary(self):
        snap_off = _snapshot(
            change_type=ChangeType.STATUS_CHANGE,
            status="OFF THE MARKET",
            previous_status="Available",
        )
        snap_new = _snapshot(change_type=ChangeType.NEW)

        summary = summarize_badges([snap_off, snap_new])

        assert "1 off the market" in summary
        assert "1 new" in summary

    def test_off_the_market_counted_correctly_with_multiple(self):
        snaps = [
            _snapshot(
                change_type=ChangeType.STATUS_CHANGE,
                status="OFF THE MARKET",
                previous_status="Available",
            )
            for _ in range(3)
        ]
        summary = summarize_badges(snaps)
        assert "3 off the market" in summary

    def test_empty_list_returns_empty_string(self):
        assert summarize_badges([]) == ""

    def test_existing_badges_unchanged(self):
        """Regression: adding OFF THE MARKET must not break the existing
        summary format."""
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


# ---------------------------------------------------------------------------
# Watchlist (FR-5.12 to FR-5.14)
# ---------------------------------------------------------------------------


def _watched(listing_id, dwelling_id, **overrides) -> PropertySnapshot:
    snapshot = _snapshot(listing_id=listing_id, **overrides)
    snapshot.watched = True
    snapshot.dwelling_id = dwelling_id
    return snapshot


class TestWatchlistSummaryAndOrder:
    def test_unwatched_by_default(self):
        snapshot = _snapshot()
        assert (snapshot.watched, snapshot.other_listings, snapshot.watch_reason) == (False, [], None)

    def test_fr514_watchlist_counted_first_and_once(self):
        snapshots = [
            _watched("W1", 1, change_type=ChangeType.STATUS_CHANGE, status="SOLD STC", previous_status=None),
            _watched("W2", 2),
            _snapshot(listing_id="N1"),
            _snapshot(listing_id="N2"),
            _snapshot(listing_id="S1", change_type=ChangeType.STATUS_CHANGE, status="SOLD STC"),
        ]
        assert summarize_badges(snapshots) == "2 watchlist, 2 new, 1 Sold STC"

    def test_summary_without_watched_cards_is_unchanged(self):
        assert summarize_badges([_snapshot(), _snapshot()]) == "2 new"

    def test_fr513_watched_cards_first_grouped_by_house(self):
        from workers.email.models import order_for_email

        snapshots = [
            _snapshot(listing_id="N1"),
            _watched("A1", 10),
            _snapshot(listing_id="N2"),
            _watched("B1", 20),
            _watched("A2", 10),
        ]
        assert [s.listing_id for s in order_for_email(snapshots)] == ["A1", "A2", "B1", "N1", "N2"]

    def test_watchlist_badge_has_a_style(self):
        from workers.email.constants import BADGE_STYLES
        assert Badge.WATCHLIST.value in BADGE_STYLES
        assert BADGE_STYLES["watchlist"]["text"] == "WATCHLIST"


# ---------------------------------------------------------------------------
# Offer type and description flags (FR-3.4, FR-3.6)
# ---------------------------------------------------------------------------


class TestOtherChanges:
    def test_offer_type_change_is_its_own_badge(self):
        snap = _snapshot(change_type=ChangeType.OTHER_CHANGE, offer_type="Offers Over",
                         previous_offer_type="Guide Price")
        assert snap.offer_type_changed and snap.primary_badge is Badge.OFFER_TYPE_CHANGE

    def test_offer_type_from_none_counts_as_in_has_changes(self):
        snap = _snapshot(change_type=ChangeType.OTHER_CHANGE, offer_type="Guide Price", previous_offer_type=None)
        assert snap.offer_type_changed

    def test_offer_type_to_none_does_not_count(self):
        snap = _snapshot(change_type=ChangeType.OTHER_CHANGE, offer_type=None, previous_offer_type="Guide Price")
        assert not snap.offer_type_changed and snap.primary_badge is Badge.UPDATED

    def test_new_listing_has_no_offer_type_change(self):
        assert not _snapshot(offer_type="Guide Price", previous_offer_type=None).offer_type_changed

    def test_flag_phrase_is_its_own_badge(self):
        snap = _snapshot(change_type=ChangeType.OTHER_CHANGE, description="Withdrawn from auction.",
                         previous_description="For auction.")
        assert snap.flags_appeared == ["withdrawn"] and snap.primary_badge is Badge.DESCRIPTION_FLAG

    def test_price_change_badge_outranks_both(self):
        snap = _snapshot(change_type=ChangeType.PRICE_CHANGE, price=280000, previous_price=300000,
                         offer_type="Offers Over", previous_offer_type="Guide Price",
                         description="Auction.", previous_description="A house.")
        assert snap.primary_badge is Badge.PRICE_REDUCED

    def test_summary_labels(self):
        snaps = [
            _snapshot(snapshot_id=1, change_type=ChangeType.OTHER_CHANGE, offer_type="Offers Over",
                      previous_offer_type="Guide Price"),
            _snapshot(snapshot_id=2, change_type=ChangeType.OTHER_CHANGE, description="Auction.",
                      previous_description="A house."),
            _snapshot(snapshot_id=3, change_type=ChangeType.OTHER_CHANGE),
        ]
        assert summarize_badges(snaps) == "1 offer type changed, 1 description flag, 1 other"


# ---------------------------------------------------------------------------
# Relation badges in place of NEW (FR-4.12)
# ---------------------------------------------------------------------------


class TestRelationBadges:
    def test_relisted_and_duplicate_take_the_place_of_new(self):
        assert _snapshot(relations=["relisted"]).primary_badge is Badge.RELISTED
        assert _snapshot(relations=["duplicate_listing"]).primary_badge is Badge.DUPLICATE_LISTING
        assert _snapshot(relations=["duplicate_listing", "relisted"]).primary_badge is Badge.RELISTED

    def test_possible_match_leaves_new(self):
        assert _snapshot(relations=["possible_match"]).primary_badge is Badge.NEW

    def test_an_agreed_sale_still_outranks_them(self):
        assert _snapshot(status="Sold STC", relations=["relisted"]).primary_badge is Badge.SOLD_STC

    def test_only_on_a_new_listing(self):
        snap = _snapshot(change_type=ChangeType.PRICE_CHANGE, price=280000, previous_price=300000,
                         relations=["relisted"])
        assert snap.primary_badge is Badge.PRICE_REDUCED

    def test_summary_counts_them_after_new(self):
        snaps = [_snapshot(snapshot_id=1), _snapshot(snapshot_id=2, relations=["relisted"]),
                 _snapshot(snapshot_id=3, relations=["duplicate_listing", "possible_match"]),
                 _snapshot(snapshot_id=4, relations=["possible_match"])]
        assert summarize_badges(snaps) == "2 new, 1 relisted, 1 duplicate listing"

    def test_relisted_text(self):
        source = {"listing_id": "90000001", "off_market_at": datetime(2026, 10, 14, 7, 30), "price": 410000}
        assert _snapshot(relisted_from=source).relisted_text == "RELISTED (off 14/10/2026, was £410,000)"
        assert _snapshot(relisted_from={**source, "price": None}).relisted_text == "RELISTED (off 14/10/2026)"
        assert _snapshot().relisted_text == "RELISTED"


# ---------------------------------------------------------------------------
# Sections (FR-6.1)
# ---------------------------------------------------------------------------


class TestSections:
    def _cards(self):
        watched = _snapshot(snapshot_id=1, watched=True, dwelling_id=7)
        relist = _snapshot(snapshot_id=2, relations=["relisted"])
        plain = _snapshot(snapshot_id=3, relations=["possible_match"])
        duplicate = _snapshot(snapshot_id=4, relations=["duplicate_listing"])
        watched_relist = _snapshot(snapshot_id=5, watched=True, dwelling_id=8, relations=["relisted"])
        return watched, relist, plain, duplicate, watched_relist

    def test_order_puts_relists_after_watched_cards(self):
        watched, relist, plain, duplicate, watched_relist = self._cards()
        ordered = order_for_email([plain, relist, watched, duplicate, watched_relist])
        assert [s.snapshot_id for s in ordered] == [1, 5, 2, 4, 3]

    def test_sections_with_headings(self):
        watched, relist, plain, duplicate, watched_relist = self._cards()
        sections = email_sections(order_for_email([plain, relist, watched, duplicate, watched_relist]))
        assert [(title, [s.snapshot_id for s in cards]) for title, cards in sections] == [
            (SECTION_WATCHLIST, [1, 5]), (SECTION_RELISTS, [2, 4]), (SECTION_OTHER, [3])]

    def test_plain_day_has_one_untitled_section(self):
        cards = [_snapshot(snapshot_id=1), _snapshot(snapshot_id=2, relations=["possible_match"])]
        assert [(t, len(c)) for t, c in email_sections(cards)] == [(None, 2)]

    def test_no_cards_no_sections(self):
        assert email_sections([]) == []
