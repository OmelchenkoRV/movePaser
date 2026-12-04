"""Unit tests for db/repositories/relations.py and the split grouping in
db/repositories/dwellings.py (FR-4.8, FR-4.9, FR-4.11)."""
from datetime import datetime, timedelta

import pytest

from db.repositories.dwellings import _components
from db.repositories.relations import (
    DUPLICATE_LISTING, RELISTED, completed_sale, relations_of, relisted_from,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 6, 1)


def day(n):
    return T0 + timedelta(days=n)


def member(listing_id, agent_id=1, first_seen=day(0), live=True, off_market_at=None, completed=False,
           last_price=None):
    return dict(listing_id=listing_id, agent_id=agent_id, first_seen=first_seen, live=live,
                off_market_at=off_market_at, completed_sale=completed, last_price=last_price)


class TestCompletedSale:
    def test_sold_stc_then_off_the_market_45_days_later(self):
        assert completed_sale([(day(0), ""), (day(10), "SOLD STC"), (day(55), "OFF THE MARKET")])

    def test_too_soon_after_the_sale_was_agreed(self):
        assert not completed_sale([(day(10), "SOLD STC"), (day(40), "OFF THE MARKET")])

    def test_withdrawn_while_available(self):
        assert not completed_sale([(day(0), ""), (day(100), "OFF THE MARKET")])

    def test_counts_from_the_last_run_of_agreed_sales(self):
        history = [(day(0), "UNDER OFFER"), (day(20), ""), (day(30), "SOLD STC"), (day(60), "OFF THE MARKET")]
        assert not completed_sale(history)          # 30 days since the sale agreed again

    def test_still_live(self):
        assert not completed_sale([(day(0), "SOLD STC")]) and not completed_sale([])


class TestRelations:
    def test_duplicate_two_live_from_different_agents(self):
        assert relations_of(member("2", agent_id=2), [member("1", agent_id=1)]) == [DUPLICATE_LISTING]

    def test_not_a_duplicate_when_the_other_is_off_the_market(self):
        other = member("1", live=False, off_market_at=day(20))
        assert DUPLICATE_LISTING not in relations_of(member("2", agent_id=2, first_seen=day(10)), [other])

    def test_relisted_after_the_other_went_off_the_market(self):
        other = member("1", live=False, off_market_at=day(5))
        assert relations_of(member("2", first_seen=day(10)), [other]) == [RELISTED]

    def test_fr411_no_relist_after_a_completed_sale(self):
        other = member("1", live=False, off_market_at=day(5), completed=True)
        assert relations_of(member("2", first_seen=day(10)), [other]) == []

    def test_unknown_agent_counts_as_another_agent(self):
        assert relations_of(member("2", agent_id=None), [member("1")]) == [DUPLICATE_LISTING]


def test_components_split_by_match_edges():
    groups = _components(["A", "B", "C", "D"], [("A", "B"), ("C", "D"), ("B", "X")])
    assert sorted(map(sorted, groups)) == [["A", "B"], ["C", "D"]]


class TestRelistedFrom:
    def test_names_the_listing_that_went_off_the_market_last(self):
        older = member("1", live=False, off_market_at=day(2), last_price=420000)
        newer = member("2", live=False, off_market_at=day(5), last_price=410000)
        assert relisted_from(member("3", first_seen=day(10)), [older, newer]) == {
            "listing_id": "2", "off_market_at": day(5), "price": 410000}

    def test_skips_a_completed_sale_and_one_still_live(self):
        sold = member("1", live=False, off_market_at=day(5), completed=True)
        live = member("2", agent_id=2)
        assert relisted_from(member("3", first_seen=day(10)), [sold, live]) is None

    def test_skips_one_that_went_off_the_market_after(self):
        later = member("1", live=False, off_market_at=day(12))
        assert relisted_from(member("2", first_seen=day(10)), [later]) is None
