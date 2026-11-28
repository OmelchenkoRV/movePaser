"""
Unit tests for workers/push/content.py: what a watchlist push says
(FR-5.3 to FR-5.6, NFR-13). Covers the message side of AC-1, AC-2, AC-3,
AC-20, AC-21 and AC-33.
"""
from datetime import datetime, timezone

import pytest

from utils.description_flags import FlagPhrases

from workers.push.content import (
    MAX_MESSAGE_BYTES,
    PRIORITY_DEFAULT,
    PRIORITY_HOT,
    build_backoff_push,
    build_check_failing_push,
    build_push,
    describe_change,
    lowest_live,
    street_without_number,
)

pytestmark = pytest.mark.unit


def listing(listing_id, agent, price, status=None, live=None):
    if live is None:
        live = (status or "").upper() != "OFF THE MARKET"
    return {"listing_id": listing_id, "agent": agent, "price": price, "status": status, "live": live}


def event(**kw):
    base = dict(
        listing_id="100", has_previous=True, price=300000, previous_price=300000,
        status=None, previous_status=None, offer_type=None, street="14 Tyle Road",
        display_address="Tyle Road, Tilehurst", agent="Romans, Reading", reason=None, hot=False,
    )
    base.update(kw)
    # The previous snapshot's qualifier: the same unless a test says (FR-3.4).
    base.setdefault("previous_offer_type", base["offer_type"])
    base.setdefault("house_listings", [listing("100", base["agent"], base["price"], base["status"])])
    return base


class TestStreet:
    @pytest.mark.parametrize("text, street", [
        ("67 Cumberland Road", "Cumberland Road"),
        ("14a Tyle Rd, Tilehurst", "Tyle Rd"),
        ("12-14 High Street", "High Street"),
        ("Flat 2, 10 High Street, Reading", "High Street"),
        ("Plot 5 Meadow View", "Meadow View"),
        ("Flat A, Crown House", "Crown House"),
        ("Tyle Road", "Tyle Road"),
        ("", None),
        (None, None),
    ])
    def test_house_and_flat_numbers_are_removed(self, text, street):
        assert street_without_number(text) == street


class TestAcceptanceMessages:
    def test_ac1_price_rise_in_a_hot_window(self):
        push = build_push(event(price=330000, previous_price=230000, offer_type="Guide Price", hot=True))

        assert push.title == "Watchlist: Tyle Road, guide £230,000 → £330,000 (+43.5%)"
        assert push.priority == PRIORITY_HOT
        assert push.click == "https://www.rightmove.co.uk/properties/100"
        assert "chart_with_upwards_trend" in push.tags

    def test_ac2_sold_stc_says_the_house_is_under_offer(self):
        push = build_push(event(status="SOLD STC"))

        assert push.title == "Watchlist: Tyle Road, now Sold STC; house under offer"
        assert "House under offer: Sold STC with Romans, Reading" in push.message
        assert push.priority == PRIORITY_DEFAULT

    def test_fr55_under_offer_even_when_another_listing_is_live(self):
        house = [listing("100", "Romans, Reading", 345000), listing("200", "Davis Tate", 360000, "UNDER OFFER")]
        push = build_push(event(price=345000, previous_price=360000, house_listings=house))

        assert push.title.endswith("£360,000 → £345,000 (-4.2%); house under offer")
        assert "House under offer: Under Offer with Davis Tate" in push.message

    def test_ac3_back_on_the_market_after_sold_stc(self):
        push = build_push(event(previous_status="SOLD STC"))

        assert push.title == "Watchlist: Tyle Road, back on the market at £300,000"
        assert "Status: available" in push.message

    def test_ac20_cut_by_one_agent_lists_the_other_and_the_lowest_price(self):
        house = [listing("100", "Romans, Reading", 345000), listing("200", "Davis Tate", 360000)]
        push = build_push(event(price=345000, previous_price=360000, house_listings=house))

        assert push.title == "Watchlist: Tyle Road, £360,000 → £345,000 (-4.2%)"
        assert push.message.splitlines() == [
            "Agent: Romans, Reading",
            "Status: available",
            "Other listings:",
            "- Davis Tate: £360,000, available",
            "Lowest live price: £345,000 (Romans, Reading)",
        ]

    def test_ac21_off_market_listing_back_on_the_market(self):
        push = build_push(event(previous_status="OFF THE MARKET", previous_price=None, price=310000))
        assert push.title == "Watchlist: Tyle Road, back on the market at £310,000"
        assert "repeat" in push.tags

    def test_ac33_removal_after_sold_stc_names_the_status_before(self):
        push = build_push(event(status="OFF THE MARKET", previous_status="SOLD STC", price=None,
                                house_listings=[listing("100", "Romans, Reading", None, "OFF THE MARKET")]))

        assert push.title == "Watchlist: Tyle Road, off the market (was Sold STC)"
        assert "Status: off the market (before removal: Sold STC)" in push.message
        assert "No live listing" in push.message

    def test_withdrawn_while_available(self):
        push = build_push(event(status="OFF THE MARKET", price=None,
                                house_listings=[listing("100", "Romans, Reading", None, "OFF THE MARKET")]))
        assert push.title == "Watchlist: Tyle Road, off the market (was available)"


class TestOtherChanges:
    def test_first_snapshot_is_a_new_listing(self):
        assert describe_change(event(has_previous=False, previous_price=None))[0] == "new listing at £300,000"
        assert describe_change(event(has_previous=False, status="SOLD STC"))[0] == "new listing, Sold STC"

    def test_status_and_price_together(self):
        change, tags = describe_change(event(status="SOLD STC", price=290000))
        assert change == "now Sold STC, £300,000 → £290,000 (-3.3%)"
        assert tags == ["handshake", "chart_with_downwards_trend"]

    def test_any_other_change_is_still_pushed(self):
        assert describe_change(event())[0] == "listing updated"

    @pytest.mark.parametrize("offer_type, prefix", [
        ("Guide Price", "guide "), ("Offers in Excess of", "OIEO "), ("Offers Over", "offers over "),
        ("Offers in Region of", "OIRO "), ("Fixed Price", "fixed "), (None, ""), ("For sale", ""),
    ])
    def test_price_qualifier(self, offer_type, prefix):
        change, _ = describe_change(event(price=310000, offer_type=offer_type))
        assert change == f"{prefix}£300,000 → £310,000 (+3.3%)"

    def test_reason_is_included(self):
        assert "Reason: Auction 2 Dec" in build_push(event(reason="Auction 2 Dec")).message


class TestPrivacyAndSize:
    def test_nfr13_no_house_number_anywhere(self):
        push = build_push(event(street="14 Tyle Road", display_address="14 Tyle Road, Tilehurst"))
        assert "14" not in push.title and "14" not in push.message

    def test_falls_back_to_the_display_address_then_the_listing(self):
        assert build_push(event(street=None)).title.startswith("Watchlist: Tyle Road,")
        assert build_push(event(street=None, display_address=None)).title.startswith("Watchlist: listing 100,")

    def test_long_message_is_cut_to_fit(self):
        house = [listing(str(i), "A very long agent name, Somewhere " * 3, 300000 + i) for i in range(200)]
        push = build_push(event(listing_id="0", house_listings=house))
        assert len(push.message.encode("utf-8")) <= MAX_MESSAGE_BYTES
        assert push.message.endswith("…")

    def test_lowest_live_ignores_off_market_and_missing_prices(self):
        house = [listing("1", "A", 200000, "OFF THE MARKET"), listing("2", "B", None), listing("3", "C", 350000)]
        assert lowest_live(house)["agent"] == "C"
        assert lowest_live([]) is None


class TestMatchPush:
    @staticmethod
    def match_event(confidence="POSSIBLE", basis="LOCATION", house=None, hot=False):
        a = {"listing_id": "100", "agent": "Romans, Reading", "price": 345000, "status": None,
             "first_seen": "2026-10-01"}
        b = {"listing_id": "200", "agent": "Davis Tate, Reading", "price": 360000, "status": None,
             "first_seen": "2026-11-18"}
        return dict(event_key=f"match:100:200:{confidence}", listing_id_a="100", listing_id_b="200",
                    confidence=confidence, match_basis=basis, street="14 Tyle Road", reason="Auction",
                    hot=hot, listing_a=a, listing_b=b,
                    house_listings=house if house is not None else [listing("100", "Romans, Reading", 345000)])

    def test_fr58_possible_match_with_the_other_listing(self):
        from workers.push.content import build_match_push
        push = build_match_push(self.match_event())

        assert push.title == "Watchlist: Tyle Road, possible second listing (Davis Tate, Reading, £360,000)"
        assert push.click == "https://www.rightmove.co.uk/properties/200"
        assert push.message.splitlines() == [
            "Possible match: same street, bedrooms and type, pins within about 35 m",
            "Other listing: Davis Tate, Reading, £360,000, available",
            "Reason: Auction",
            "Listings of the house:",
            "- Romans, Reading: £345,000, available",
            "Lowest live price: £345,000 (Romans, Reading)",
            "Same house? manage_dwellings.py confirm 100 200, reject 100 200, or neighbours 100 200",
        ]
        assert "14" not in push.title

    def test_confirmed_match_inside_the_house_names_the_newer_listing(self):
        from workers.push.content import build_match_push
        house = [listing("100", "Romans, Reading", 345000), listing("200", "Davis Tate, Reading", 360000)]
        push = build_match_push(self.match_event("MATCH", "ADDRESS", house=house, hot=True))

        assert push.title == "Watchlist: Tyle Road, another listing of the house (Davis Tate, Reading, £360,000)"
        assert push.message.startswith("Matched: same house number, street and postcode")
        assert "confirm" not in push.message
        assert push.priority == PRIORITY_HOT

    # FR-4.13: the watched house's neighbours, as comparables.

    NEIGHBOUR = {"dwelling_id": 7, "listings": [
        listing("300", "Haslams, Reading", 340000, "SOLD STC"),
        listing("301", "Romans, Reading", 330000, "OFF THE MARKET"),
    ]}

    def test_fr413_the_neighbour_with_its_price_and_status(self):
        from workers.push.content import build_match_push
        push = build_match_push({**self.match_event(), "neighbours": [self.NEIGHBOUR]})

        lines = push.message.splitlines()
        at = lines.index("Neighbour, as a comparable:")
        assert lines[at - 1].startswith("Lowest live price:")
        assert lines[at + 1:at + 3] == [
            "- Haslams, Reading: £340,000, Sold STC",
            "- Romans, Reading: £330,000, off the market",       # its last price, as a comparable
        ]
        assert lines[-1].startswith("Same house?")
        assert "marked as a neighbour" not in push.message

    def test_fr413_a_match_to_the_neighbour_says_so(self):
        from workers.push.content import build_match_push
        event = self.match_event()
        event["listing_b"] = {**event["listing_b"], "dwelling_id": 7}
        push = build_match_push({**event, "neighbours": [self.NEIGHBOUR]})

        assert "The other listing is of a house marked as a neighbour." in push.message.splitlines()

    def test_no_neighbours_no_lines(self):
        from workers.push.content import build_match_push
        assert "Neighbour" not in build_match_push({**self.match_event(), "neighbours": []}).message


# ---------------------------------------------------------------------------
# Offer type and description flags (FR-3.4 to FR-3.6, AC-13)
# ---------------------------------------------------------------------------


class TestOfferTypeAndFlags:
    def test_offer_type_change_names_old_and_new(self):
        change, tags = describe_change(event(offer_type="Offers Over", previous_offer_type="Guide Price"))
        assert change == "now Offers Over (was Guide Price)" and tags == ["label"]

    def test_offer_type_with_a_price_change(self):
        change, _ = describe_change(event(price=280000, offer_type="Offers Over", previous_offer_type="Guide Price"))
        assert change == "offers over £300,000 → £280,000 (-6.7%), now Offers Over (was Guide Price)"

    def test_unknown_new_offer_type_is_no_change(self):
        assert describe_change(event(offer_type=None, previous_offer_type="Guide Price"))[0] == "listing updated"

    def test_ac13_push_names_the_phrase(self):
        push = build_push(event(description="A house. Sold at auction.", previous_description="A house."))
        assert push.title == "Watchlist: Tyle Road, description now says “sold at auction”"
        assert "loudspeaker" in push.tags

    def test_phrase_gone(self):
        change, _ = describe_change(event(description="A house.", previous_description="A house. No onward chain."))
        assert change == "description no longer says “no onward chain”"

    def test_other_description_edits_say_updated(self):
        change, _ = describe_change(event(description="A big house.", previous_description="A house."))
        assert change == "listing updated"

    def test_the_run_s_phrases_apply(self):
        """FR-10.4: build_push() names the phrases the push step read from app_settings."""
        flags = FlagPhrases.parse(["chain-free"])
        changed = event(description="A chain-free house. Sold at auction.", previous_description="A house.")
        assert build_push(changed, flags).title == "Watchlist: Tyle Road, description now says “chain-free”"


# ---------------------------------------------------------------------------
# Alerts (FR-2.13, NFR-2; the message side of AC-9, AC-10 and AC-34)
# ---------------------------------------------------------------------------


class TestAlerts:
    def test_check_failing(self):
        push = build_check_failing_push(dict(
            listing_id="100", check_errors=5, street="14 Tyle Road", display_address=None,
            agent="Romans, Reading", reason="Auction 2 Dec", hot=True))
        assert push.title == "Watchlist: Tyle Road, checks failing"
        assert push.message.startswith("The last 5 checks of this listing failed in a row.")
        assert "Reason: Auction 2 Dec" in push.message and "14" not in push.title + push.message
        assert (push.priority, push.tags) == (PRIORITY_HOT, ["warning"])
        assert push.click == "https://www.rightmove.co.uk/properties/100"

    def test_check_failing_default_priority(self):
        push = build_check_failing_push(dict(listing_id="100", check_errors=6, street=None, display_address=None))
        assert push.priority == PRIORITY_DEFAULT and push.title == "Watchlist: listing 100, checks failing"

    def test_backoff_in_london_time(self):
        until = datetime(2026, 11, 18, 15, 15, tzinfo=timezone.utc)
        push = build_backoff_push({"until": until, "http_status": 429})
        assert push.title == "Watchlist paused: Rightmove returned HTTP 429"
        assert "until 15:15 on Wed 18 Nov (London time)" in push.message
        assert "The daily scrape is not affected." in push.message
        assert push.priority == PRIORITY_HOT and push.click is None

    def test_backoff_in_summer_time(self):
        push = build_backoff_push({"until": datetime(2026, 7, 1, 15, 15, tzinfo=timezone.utc), "http_status": 403})
        assert "until 16:15 on Wed 01 Jul" in push.message


class TestPhotoMatchPush:
    def test_names_the_number_of_matching_photos(self):
        from workers.push.content import build_match_push
        side = lambda i, agent: {"listing_id": i, "agent": agent, "price": 345000, "status": None,  # noqa: E731
                                 "first_seen": "2026-11-18"}
        push = build_match_push(dict(
            listing_id_a="1", listing_id_b="2", confidence="MATCH", match_basis="PHOTO_HASH", photo_matches=24,
            street="Heron Way", display_address=None, reason=None, hot=False,
            house_listings=[{"listing_id": "1", "agent": "Romans", "price": 360000, "status": None, "live": True}],
            listing_a=side("1", "Romans"), listing_b=side("2", "Davis Tate")))
        assert push.message.startswith("Matched: 24 matching photos")

    def test_names_the_share_when_the_number_compared_is_known(self):
        from workers.push.content import build_match_push
        side = lambda i, agent: {"listing_id": i, "agent": agent, "price": 345000, "status": None,  # noqa: E731
                                 "first_seen": "2026-11-18"}
        push = build_match_push(dict(
            listing_id_a="1", listing_id_b="2", confidence="POSSIBLE", match_basis="PHOTO_HASH", photo_matches=4,
            photos_compared=8, street="Heron Way", display_address=None, reason=None, hot=False,
            house_listings=[{"listing_id": "1", "agent": "Romans", "price": 360000, "status": None, "live": True}],
            listing_a=side("1", "Romans"), listing_b=side("2", "Romans")))
        assert push.message.startswith("Possible match: 4 of 8 photos match (50%)")


class TestFloorplanMatchPush:
    """FR-7.18: the floorplan score shows in the match push."""

    @staticmethod
    def push(**kw):
        from workers.push.content import build_match_push
        side = lambda i, agent: {"listing_id": i, "agent": agent, "price": 345000, "status": None,  # noqa: E731
                                 "first_seen": "2026-11-18"}
        event = dict(
            listing_id_a="1", listing_id_b="2", confidence="POSSIBLE", match_basis="FLOORPLAN", photo_matches=None,
            photos_compared=None, floorplan_score=0.9731, street="Heron Way", display_address=None, reason=None,
            hot=False, house_listings=[{"listing_id": "1", "agent": "Romans", "price": 360000, "status": None,
                                        "live": True}],
            listing_a=side("1", "Romans"), listing_b=side("2", "Davis Tate"))
        event.update(kw)
        return build_match_push(event)

    def test_names_the_score(self):
        assert self.push().message.startswith("Possible match: floorplans overlay at 0.97 of 1.00\n")

    def test_names_the_matching_photos_too(self):
        push = self.push(photo_matches=1, photos_compared=12)
        assert push.message.startswith("Possible match: floorplans overlay at 0.97 of 1.00; 1 of 12 photos match (8%)")

    def test_another_basis_keeps_its_text_and_adds_the_score(self):
        push = self.push(confidence="MATCH", match_basis="ADDRESS")
        assert push.message.startswith(
            "Matched: same house number, street and postcode; floorplans overlay at 0.97 of 1.00")

    def test_a_photo_match_names_both(self):
        push = self.push(match_basis="PHOTO_HASH", photo_matches=2, photos_compared=19)
        assert push.message.startswith("Possible match: floorplans overlay at 0.97 of 1.00; 2 of 19 photos match")


class TestTier2MatchPush:
    """FR-7.11: a tier 2 match names its score."""

    def test_names_the_score(self):
        push = TestFloorplanMatchPush.push(match_basis="PHOTO_EMBEDDING", floorplan_score=None, embedding_score=0.9012)
        assert push.message.startswith("Possible match: other photos alike at 0.90 by tier 2\n")

    def test_names_a_matching_photo_and_the_plans_too(self):
        push = TestFloorplanMatchPush.push(match_basis="PHOTO_EMBEDDING", photo_matches=1, photos_compared=12,
                                           embedding_score=0.9012)
        assert push.message.startswith("Possible match: floorplans overlay at 0.97 of 1.00; 1 of 12 photos match "
                                       "(8%); other photos alike at 0.90 by tier 2\n")

    def test_without_a_score_it_names_the_basis(self):
        push = TestFloorplanMatchPush.push(match_basis="PHOTO_EMBEDDING", floorplan_score=None)
        assert push.message.startswith("Possible match: photos alike by tier 2\n")


class TestAuction:
    """FR-3.8, FR-3.9, AC-40: an auction listing is named wherever it
    appears, and a listing that goes to auction or comes off it says so."""

    @staticmethod
    def auction_event(**kw):
        base = dict(agent="First for Auctions, Nationwide", street="Foxhays Road", offer_type="Guide Price",
                    price=265000, previous_price=275000, is_auction=True, previous_is_auction=True)
        base.update(kw)
        lot = dict(listing("100", base["agent"], base["price"], base.get("status")), is_auction=True)
        other = dict(listing("200", "Romans, Reading", 275000), is_auction=False)
        base.setdefault("house_listings", [lot, other])
        return event(**base)

    def test_a_change_to_an_auction_listing_says_auction(self):
        push = build_push(self.auction_event())

        assert push.title == "Watchlist: Foxhays Road, guide £275,000 → £265,000 (-3.6%); auction"
        assert push.message.splitlines() == [
            "Agent: First for Auctions, Nationwide",
            "Status: available",
            "Sale: by auction, buyer's fees may apply",
            "Other listings:",
            "- Romans, Reading: £275,000, available",
            "Lowest live price: £265,000 (First for Auctions, Nationwide, auction)",
        ]

    def test_another_listing_at_auction_is_named_in_its_line(self):
        lot = dict(listing("200", "First for Auctions, Nationwide", 250000), is_auction=True)
        mine = dict(listing("100", "Romans, Reading", 275000), is_auction=False)
        push = build_push(event(price=275000, previous_price=280000, is_auction=False, previous_is_auction=False,
                                house_listings=[mine, lot]))

        assert "auction" not in push.title
        assert "Sale: by auction, buyer's fees may apply" not in push.message
        assert "- First for Auctions, Nationwide: £250,000, available, auction" in push.message.splitlines()
        assert "Lowest live price: £250,000 (First for Auctions, Nationwide, auction)" in push.message

    def test_ac40_a_listing_going_to_auction(self):
        push = build_push(self.auction_event(price=275000, previous_is_auction=False))

        assert push.title == "Watchlist: Foxhays Road, now for sale by auction"
        assert "hammer" in push.tags

    def test_a_listing_coming_off_auction(self):
        push = build_push(self.auction_event(price=275000, is_auction=False, previous_is_auction=True))

        assert push.title == "Watchlist: Foxhays Road, no longer for sale by auction"
        assert "Sale: by auction" not in push.message

    @pytest.mark.parametrize("previous", [None, True])
    def test_a_flag_read_for_the_first_time_or_unchanged_is_no_turn(self, previous):
        change, tags = describe_change(self.auction_event(price=275000, previous_is_auction=previous))
        assert "for sale by auction" not in change
        assert "hammer" not in tags

    def test_an_auction_listing_going_off_the_market_is_not_called_an_auction(self):
        push = build_push(self.auction_event(price=275000, status="OFF THE MARKET", previous_status=None))

        assert push.title == "Watchlist: Foxhays Road, off the market (was available)"
        assert "Sale: by auction" not in push.message

    def test_a_new_auction_listing(self):
        push = build_push(self.auction_event(has_previous=False, price=275000, previous_price=None,
                                             previous_is_auction=None))
        assert push.title == "Watchlist: Foxhays Road, new listing at £275,000; auction"

    def test_a_match_names_an_auction_listing(self):
        from workers.push.content import build_match_push
        match = TestMatchPush.match_event()
        match["listing_b"]["is_auction"] = True
        push = build_match_push(match)
        assert "Other listing: Davis Tate, Reading, £360,000, available, auction" in push.message.splitlines()
