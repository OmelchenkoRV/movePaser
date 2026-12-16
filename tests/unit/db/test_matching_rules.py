"""
Unit tests for the matching rules in db/matching.py (FR-4.3, FR-4.4,
FR-4.6, FR-8.5): pure functions, no database.
"""
import pytest

from db.matching import (
    BEDROOMS_DIFFER, address_match, bedroom_count, bedrooms_near, blocked, held_for_review, house_number, judge,
    location_match,
)

pytestmark = pytest.mark.unit


def listing(**kw):
    base = dict(listing_id="1", agent_id=1, bedrooms="3", property_type_id=1, latitude=51.45000,
                longitude=-1.02000, size=None, address_id=10, building="Heron Way", status=None,
                paon=None, dwelling_postcode=None, address_postcode=None)
    base.update(kw)
    return base


A = listing(listing_id="1", agent_id=1, address_id=10)
B = listing(listing_id="2", agent_id=2, address_id=11, latitude=51.45020, longitude=-1.02040)


class TestLocation:
    def test_same_street_beds_type_and_close_pins(self):
        assert location_match(A, B)
        assert judge(A, B) == ("POSSIBLE", "LOCATION")

    @pytest.mark.parametrize("change", [
        dict(bedrooms="4"),
        dict(bedrooms=None),
        dict(property_type_id=2),
        dict(building="Heron Close"),
        dict(latitude=51.45030),           # 0.0003 apart: not less than the tolerance
        dict(longitude=-1.02050),          # 0.0005 apart
        dict(latitude=None),
    ])
    def test_any_difference_breaks_it(self, change):
        assert not location_match(A, listing(**{**B, **change}))

    def test_street_spelling_does_not_matter(self):
        assert location_match(listing(building="Tyle Rd"), listing(listing_id="2", agent_id=2, address_id=11,
                                                                   building="14 Tyle Road"))

    def test_shared_address_row_counts_as_same_street_and_position(self):
        far = listing(listing_id="2", agent_id=2, address_id=10, building="Somewhere else",
                      latitude=52.0, longitude=0.0)
        assert location_match(A, far)

    @pytest.mark.parametrize("size_b, matches", [(1000, True), (1040, True), (1060, False), (None, True)])
    def test_sizes_within_five_percent_when_both_known(self, size_b, matches):
        assert location_match(listing(size=1000), listing(**{**B, "size": size_b})) is matches

    def test_fr419_the_printed_area_is_compared_before_the_agent_s(self):
        # The agents' figures differ by 17% (one counts a garage); the plans agree.
        a = listing(size=874, measured_size=874)
        b = listing(**{**B, "size": 1020, "measured_size": 880})
        assert location_match(a, b)
        assert not location_match(a, listing(**{**B, "size": 1020}))

    def test_alembic043_a_plan_counting_its_garage_agrees_with_the_agent_by_its_living_area(self):
        # The plan prints 1,181 sq ft with a 269 sq ft garage; the other agent gives 893.
        a = listing(size=None, measured_size=1181, measured_living=912)
        assert location_match(a, listing(**{**B, "size": 893}))
        assert not location_match(listing(size=None, measured_size=1181), listing(**{**B, "size": 893}))
        # Two plans of one house still agree on their totals.
        assert location_match(a, listing(**{**B, "measured_size": 1181, "measured_living": None}))

    def test_a_plan_printing_its_garage_apart_agrees_with_the_agent_by_its_size_with_the_garage(self):
        # "Approximate Area = 935 sq ft / Garage = 268 sq ft / Total = 1203 sq ft"; the other agent gives 1,203.
        a = listing(size=None, measured_size=935, measured_living=935, measured_gross=1203)
        assert location_match(a, listing(**{**B, "size": 1203}))
        assert location_match(a, listing(**{**B, "size": 930}))
        assert not location_match(listing(size=None, measured_size=935), listing(**{**B, "size": 1203}))

    @pytest.mark.parametrize("size_b", [81, 9280])
    def test_ac46_an_implausible_size_is_not_compared(self, size_b):
        # 81 is square metres typed as square feet; 9280 a digit too many.
        assert location_match(listing(size=872), listing(**{**B, "size": size_b}))


class TestBedroomsApart:
    """Photo and floorplan matching compare bedroom counts one apart, as
    agents disagree about a box room, and hold such a pair for review."""

    @pytest.mark.parametrize("value, count", [("3", 3), (3, 3), (" 4 ", 4), ("", None), (None, None)])
    def test_a_count(self, value, count):
        assert bedroom_count(value) == count

    @pytest.mark.parametrize("beds, near", [("3", True), ("4", True), ("2", True), ("5", False), (None, False)])
    def test_one_apart_at_most(self, beds, near):
        assert bedrooms_near(A, listing(**{**B, "bedrooms": beds})) is near

    def test_counts_that_differ_are_held_for_review(self):
        assert held_for_review(A, B) is None
        assert held_for_review(A, listing(**{**B, "bedrooms": "4"})) == BEDROOMS_DIFFER
        assert held_for_review(A, listing(**{**B, "bedrooms": "4", "agent_id": 1})) == "same_agent"    # its own first
        assert blocked(A, listing(**{**B, "bedrooms": "4"})) is None     # the address rule may still match them


class TestNeverMatched:
    def test_ac22_two_live_listings_of_one_agent(self):
        same_agent = listing(**{**B, "agent_id": 1})
        assert blocked(A, same_agent) == "same_agent"
        assert judge(A, same_agent) is None

    def test_same_agent_relisting_after_removal_can_match(self):
        removed = listing(**{**B, "agent_id": 1, "status": "OFF THE MARKET"})
        assert blocked(A, removed) is None and judge(A, removed) == ("POSSIBLE", "LOCATION")

    def test_unknown_agents_do_not_block(self):
        assert blocked(listing(agent_id=None), listing(**{**B, "agent_id": None})) is None

    def test_different_known_house_numbers(self):
        assert blocked(listing(building="12 Heron Way"), listing(**{**B, "building": "14 Heron Way"})) \
            == "different_house_numbers"
        assert blocked(listing(paon="12"), listing(**{**B, "paon": "14"})) == "different_house_numbers"


class TestAddress:
    def test_fr85_same_number_street_and_postcode_is_a_match(self):
        a = listing(building="14 Tyle Road", dwelling_postcode="RG30 4TF")
        b = listing(listing_id="2", agent_id=2, bedrooms="4", building="Tyle Rd", paon="14",
                    address_postcode="rg304tf", latitude=None)
        assert address_match(a, b)
        assert judge(a, b) == ("MATCH", "ADDRESS")

    @pytest.mark.parametrize("change", [dict(dwelling_postcode=None), dict(dwelling_postcode="RG30 4TG"),
                                        dict(building="14 Tyle Close"), dict(building="Tyle Road")])
    def test_needs_all_three(self, change):
        a = listing(building="14 Tyle Road", dwelling_postcode="RG30 4TF")
        b = listing(**{**a, "listing_id": "2", "agent_id": 2, **change})
        assert not address_match(a, b)

    def test_house_number_from_dwelling_first(self):
        assert house_number(listing(paon="14", building="2 Tyle Road")) == "14"
        assert house_number(listing(building="2 Tyle Road")) == "2"
        assert house_number(listing()) is None
