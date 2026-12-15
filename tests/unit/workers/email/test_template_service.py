"""
Extended unit tests for workers/email/template_service.py

Supplements test_services.py and test_templates.py with coverage of:
- _format_price edge cases (now without '+' prefix)
- _truncate_description edge cases
- render_property_updates_email context / output
- render_price_alert_email context / output
- TemplateService initialisation with custom template dir
"""
import pytest
from datetime import datetime
from pathlib import Path
from workers.email.template_service import TemplateService
from workers.email.models import PropertySnapshot, ChangeType

pytestmark = pytest.mark.unit


def _snapshot(change_type=ChangeType.NEW, price=300000, previous_price=None,
               previous_status=None, snapshot_id=1):
    return PropertySnapshot(
        snapshot_id=snapshot_id,
        listing_id=str(snapshot_id),
        url=f"https://rightmove.co.uk/properties/{snapshot_id}",
        price=price,
        bedrooms="3",
        property_type="Terraced house",
        offer_type="For sale",
        status="Available",
        display_address="Test Street, Town",
        description="Nice house.",
        added_on="2026-01-01",
        reduced_on=None,
        created_at=datetime.now(),
        change_type=change_type,
        previous_price=previous_price,
        previous_status=previous_status,
        previous_offer_type="For sale",
    )


@pytest.fixture
def svc():
    return TemplateService()


# ---------------------------------------------------------------------------
# _format_price
# ---------------------------------------------------------------------------

class TestFormatPrice:
    def test_positive_price_no_plus_prefix(self, svc):
        assert svc._format_price(450000) == "£450,000"

    def test_zero_price(self, svc):
        assert svc._format_price(0) == "£0"

    def test_negative_price(self, svc):
        assert svc._format_price(-30000) == "-£30,000"

    def test_none_returns_not_available(self, svc):
        assert svc._format_price(None) == "Price not available"

    def test_large_price_formatted_with_commas(self, svc):
        assert svc._format_price(1250000) == "£1,250,000"

    def test_small_price(self, svc):
        assert svc._format_price(1) == "£1"

    def test_negative_small(self, svc):
        assert svc._format_price(-1) == "-£1"


# ---------------------------------------------------------------------------
# _truncate_description
# ---------------------------------------------------------------------------

class TestTruncateDescription:
    def test_short_description_unchanged(self, svc):
        desc = "Short description."
        assert svc._truncate_description(desc) == desc

    def test_exact_max_length_unchanged(self, svc):
        desc = "A" * 500
        assert svc._truncate_description(desc) == desc

    def test_long_description_truncated(self, svc):
        desc = "B" * 600
        result = svc._truncate_description(desc)
        assert len(result) == 500
        assert result.endswith("...")

    def test_truncated_content_starts_correctly(self, svc):
        desc = "X" * 600
        result = svc._truncate_description(desc)
        assert result[:497] == "X" * 497

    def test_none_description_returns_placeholder(self, svc):
        assert svc._truncate_description(None) == "No description available"

    def test_empty_string_returns_placeholder(self, svc):
        assert svc._truncate_description("") == "No description available"

    def test_custom_max_length(self, svc):
        result = svc._truncate_description("A" * 100, max_length=50)
        assert len(result) == 50
        assert result.endswith("...")


# ---------------------------------------------------------------------------
# render_property_updates_email
# ---------------------------------------------------------------------------

class TestRenderPropertyUpdatesEmail:
    def test_returns_non_empty_html(self, svc):
        html = svc.render_property_updates_email(
            recipient_name="Alice",
            snapshots=[_snapshot()],
            generated_at="2026-04-01 12:00:00",
        )
        assert len(html) > 500

    def test_contains_recipient_name(self, svc):
        html = svc.render_property_updates_email(
            recipient_name="Bob",
            snapshots=[_snapshot()],
        )
        assert "Bob" in html

    def test_contains_listing_id(self, svc):
        html = svc.render_property_updates_email(
            recipient_name="Alice",
            snapshots=[_snapshot(snapshot_id=99999)],
        )
        assert "99999" in html

    def test_multiple_snapshots_all_appear(self, svc):
        snaps = [_snapshot(snapshot_id=i) for i in range(1, 4)]
        html = svc.render_property_updates_email(
            recipient_name="Alice", snapshots=snaps
        )
        for i in range(1, 4):
            assert str(i) in html

    def test_generated_at_defaults_when_none(self, svc):
        # Should not raise; generated_at defaults to now
        html = svc.render_property_updates_email(
            recipient_name="Alice",
            snapshots=[_snapshot()],
            generated_at=None,
        )
        assert len(html) > 0

    def test_price_rendered_without_plus_prefix(self, svc):
        html = svc.render_property_updates_email(
            recipient_name="Alice",
            snapshots=[_snapshot(price=450000)],
        )
        assert "£450,000" in html
        assert "+£450,000" not in html

    def test_price_reduced_snapshot(self, svc):
        snap = _snapshot(
            change_type=ChangeType.PRICE_CHANGE,
            price=420000,
            previous_price=450000,
        )
        html = svc.render_property_updates_email(
            recipient_name="Alice", snapshots=[snap]
        )
        assert "420,000" in html


# ---------------------------------------------------------------------------
# render_price_alert_email
# ---------------------------------------------------------------------------

class TestRenderPriceAlertEmail:
    def _property_data(self):
        return {
            "url": "https://rightmove.co.uk/properties/123",
            "bedrooms": "3",
            "property_type": "Semi-detached",
            "display_address": "5 Oak Lane, Town",
            "status": "For Sale",
        }

    def test_returns_non_empty_html(self, svc):
        html = svc.render_price_alert_email(
            listing_id="123",
            old_price=450000,
            new_price=420000,
            property_data=self._property_data(),
            generated_at="2026-04-01 12:00:00",
        )
        assert len(html) > 500

    def test_contains_listing_id(self, svc):
        html = svc.render_price_alert_email(
            listing_id="123456",
            old_price=450000,
            new_price=420000,
            property_data=self._property_data(),
        )
        assert "123456" in html

    def test_price_decreased_direction(self, svc):
        html = svc.render_price_alert_email(
            listing_id="1",
            old_price=450000,
            new_price=420000,
            property_data=self._property_data(),
        )
        assert "decreased" in html

    def test_price_increased_direction(self, svc):
        html = svc.render_price_alert_email(
            listing_id="1",
            old_price=400000,
            new_price=430000,
            property_data=self._property_data(),
        )
        assert "increased" in html

    def test_generated_at_defaults_when_none(self, svc):
        html = svc.render_price_alert_email(
            listing_id="1",
            old_price=400000,
            new_price=380000,
            property_data=self._property_data(),
            generated_at=None,
        )
        assert len(html) > 0


# ---------------------------------------------------------------------------
# TemplateService initialisation
# ---------------------------------------------------------------------------

class TestTemplateServiceInit:
    def test_default_template_dir_exists(self):
        svc = TemplateService()
        # If default dir doesn't exist Jinja2 would raise on template load
        assert svc.env is not None

    def test_custom_template_dir(self, tmp_path):
        # Create a minimal template in a temp dir
        tpl = tmp_path / "property_update_email.html"
        tpl.write_text("<html>{{ recipient_name }}</html>")

        svc = TemplateService(template_dir=str(tmp_path))
        assert svc.env is not None

    def test_filters_registered(self):
        svc = TemplateService()
        assert "format_price" in svc.env.filters
        assert "truncate_description" in svc.env.filters


# ---------------------------------------------------------------------------
# Watched cards (FR-5.12, FR-5.13; the email side of AC-7 and AC-25)
# ---------------------------------------------------------------------------


class TestWatchedCard:
    @pytest.fixture
    def watched(self):
        snapshot = _snapshot(change_type=ChangeType.PRICE_CHANGE, price=345000, previous_price=360000,
                             snapshot_id=94253073)
        snapshot.watched = True
        snapshot.dwelling_id = 3030
        snapshot.agent = "Romans, Reading"
        snapshot.watch_reason = "Waiting for a price cut"
        snapshot.other_listings = [
            {"listing_id": "94191036", "agent": "Davis Tate", "price": 360000, "status": None, "live": True},
            {"listing_id": "93000001", "agent": None, "price": None, "status": "OFF THE MARKET", "live": False},
        ]
        return snapshot

    def test_badge_beside_the_change_badge(self, svc, watched):
        html = svc.render_property_updates_email("R", [watched])
        assert ">WATCHLIST<" in html
        assert "PRICE REDUCED" in html

    def test_reason_agent_and_other_listings(self, svc, watched):
        html = " ".join(svc.render_property_updates_email("R", [watched]).split())
        assert "<strong>Agent:</strong> Romans, Reading" in html
        assert "<strong>Watching because:</strong> Waiting for a price cut" in html
        assert "Other listings of this house:" in html
        assert 'href="https://www.rightmove.co.uk/properties/94191036" style="color: #0066cc;">Davis Tate</a>: £360,000, available' in html
        assert "Agent not recorded</a>: off the market" in html

    def test_summary_counts_watchlist_first(self, svc, watched):
        html = svc.render_property_updates_email("R", [watched, _snapshot(snapshot_id=2)])
        assert "<strong>Summary:</strong> 1 watchlist, 1 new" in html

    def test_unwatched_card_has_none_of_it(self, svc):
        html = svc.render_property_updates_email("R", [_snapshot()])
        assert "WATCHLIST" not in html and "Other listings of this house" not in html
        assert "Watching because" not in html


# ---------------------------------------------------------------------------
# Relation badges on a new listing's card (FR-4.12)
# ---------------------------------------------------------------------------


class TestRelationBadges:
    def test_relisted_takes_the_place_of_new_and_names_the_earlier_listing(self, svc):
        snapshot = _snapshot()
        snapshot.relations = ["relisted", "possible_match"]
        snapshot.relisted_from = {"listing_id": "90000001", "off_market_at": datetime(2026, 10, 14, 7, 30),
                                  "price": 410000}
        html = svc.render_property_updates_email("R", [snapshot])
        assert ">RELISTED (off 14/10/2026, was £410,000)<" in html and ">POSSIBLE MATCH<" in html
        assert ">NEW<" not in html
        assert "<strong>Summary:</strong> 1 relisted" in html

    def test_relisted_without_details(self, svc):
        snapshot = _snapshot()
        snapshot.relations = ["relisted"]
        assert ">RELISTED<" in svc.render_property_updates_email("R", [snapshot])

    def test_duplicate_listing_takes_the_place_of_new(self, svc):
        snapshot = _snapshot()
        snapshot.relations = ["duplicate_listing"]
        html = svc.render_property_updates_email("R", [snapshot])
        assert ">DUPLICATE LISTING<" in html and ">NEW<" not in html
        assert "<strong>Summary:</strong> 1 duplicate listing" in html

    def test_possible_match_sits_beside_new(self, svc):
        snapshot = _snapshot()
        snapshot.relations = ["possible_match"]
        html = svc.render_property_updates_email("R", [snapshot])
        assert ">POSSIBLE MATCH<" in html and ">NEW<" in html
        assert "<strong>Summary:</strong> 1 new" in html

    def test_a_relisted_house_already_sold_stc_shows_both(self, svc):
        snapshot = _snapshot()
        snapshot.status = "Sold STC"
        snapshot.relations = ["relisted"]
        html = svc.render_property_updates_email("R", [snapshot])
        assert ">RELISTED<" in html and ">SOLD STC<" in html and ">NEW<" not in html
        assert "<strong>Summary:</strong> 1 Sold STC" in html

    def test_none_by_default(self, svc):
        html = svc.render_property_updates_email("R", [_snapshot()])
        assert "RELISTED" not in html and "DUPLICATE LISTING" not in html and "POSSIBLE MATCH" not in html


# ---------------------------------------------------------------------------
# Offer type and description flags (FR-3.4, FR-3.6; the email side of AC-13)
# ---------------------------------------------------------------------------


class TestOtherChangeBadges:
    def test_offer_type_badge_names_old_and_new(self, svc):
        snapshot = _snapshot(change_type=ChangeType.OTHER_CHANGE)
        snapshot.offer_type, snapshot.previous_offer_type = "Offers Over", "Guide Price"
        html = " ".join(svc.render_property_updates_email("R", [snapshot]).split())
        assert "OFFER TYPE: Offers Over (was Guide Price)" in html
        assert ">UPDATED<" not in html
        assert "<strong>Summary:</strong> 1 offer type changed" in html

    def test_offer_type_badge_beside_a_price_change(self, svc):
        snapshot = _snapshot(change_type=ChangeType.PRICE_CHANGE, price=280000, previous_price=300000)
        snapshot.offer_type, snapshot.previous_offer_type = "Offers Over", "Guide Price"
        html = " ".join(svc.render_property_updates_email("R", [snapshot]).split())
        assert "PRICE REDUCED" in html and "OFFER TYPE: Offers Over (was Guide Price)" in html

    def test_ac13_flag_badge_names_the_phrase_that_appeared(self, svc):
        snapshot = _snapshot(change_type=ChangeType.OTHER_CHANGE)
        snapshot.previous_description = "Nice house."
        snapshot.description = "Nice house. To be sold at auction."
        html = svc.render_property_updates_email("R", [snapshot])
        assert "DESCRIPTION: SOLD AT AUCTION" in html
        assert "DESCRIPTION: AUCTION<" not in html and ">UPDATED<" not in html
        assert "<strong>Summary:</strong> 1 description flag" in html

    def test_a_phrase_that_went_is_updated(self, svc):
        snapshot = _snapshot(change_type=ChangeType.OTHER_CHANGE)
        snapshot.previous_description = "Nice house. No onward chain."
        html = svc.render_property_updates_email("R", [snapshot])
        assert ">UPDATED<" in html and "DESCRIPTION:" not in html

    def test_new_listing_has_no_flag_badge(self, svc):
        snapshot = _snapshot()
        snapshot.description = "Sold at auction."
        html = svc.render_property_updates_email("R", [snapshot])
        assert "DESCRIPTION:" not in html and "OFFER TYPE" not in html


# ---------------------------------------------------------------------------
# Daily email additions (FR-6.1 to FR-6.3, FR-8.13)
# ---------------------------------------------------------------------------


class TestEmailAdditions:
    def test_fr61_relists_and_duplicates_get_their_own_section(self, svc):
        relist, duplicate, plain = _snapshot(snapshot_id=1), _snapshot(snapshot_id=2), _snapshot(snapshot_id=3)
        relist.relations, duplicate.relations = ["relisted"], ["duplicate_listing", "possible_match"]
        html = svc.render_property_updates_email("R", [relist, plain, duplicate])
        assert "Relists and duplicate listings (2)</h2>" in html and "Other updates (1)</h2>" in html
        assert html.index("properties/1") < html.index("properties/2") < html.index("Other updates")
        assert html.index("Other updates") < html.index("properties/3")

    def test_a_plain_day_has_no_headings(self, svc):
        html = svc.render_property_updates_email("R", [_snapshot(snapshot_id=1), _snapshot(snapshot_id=2)])
        assert "</h2>" not in html

    def test_fr62_failing_checks_line(self, svc):
        failing = [{"listing_id": "94253073", "check_errors": 7, "display_address": "Heron Way, Reading",
                    "street": "Heron Way"}]
        html = " ".join(svc.render_property_updates_email("R", [_snapshot()], failing_checks=failing).split())
        assert "<strong>Watchlist checks failing:</strong>" in html
        assert "Heron Way, Reading (<a" in html and ">94253073</a>, 7 in a row)" in html

    def test_no_failing_checks_no_line(self, svc):
        assert "checks failing" not in svc.render_property_updates_email("R", [_snapshot()])

    def test_fr63_possible_match_to_a_rejected_house_names_it(self, svc):
        snapshot = _snapshot()
        snapshot.relations = ["possible_match"]
        snapshot.rejected_matches = ["94000001"]
        html = " ".join(svc.render_property_updates_email("R", [snapshot]).split())
        assert "<strong>Possible match to a rejected house:</strong>" in html
        assert 'properties/94000001" style="color: #0066cc;">94000001</a>' in html

    def test_fr413_the_neighbour_is_named_with_its_price_and_status(self, svc):
        snapshot = _snapshot()
        snapshot.neighbours = [{"dwelling_id": 7, "listings": [
            {"listing_id": "91000001", "agent": "Haslams, Reading", "price": 340000, "status": "Sold STC",
             "live": True, "is_auction": False},
            {"listing_id": "91000002", "agent": None, "price": 330000, "status": "OFF THE MARKET",
             "live": False, "is_auction": False},
        ]}]
        html = " ".join(svc.render_property_updates_email("R", [snapshot]).split())
        assert "<strong>Neighbour:</strong>" in html
        assert ('properties/91000001" style="color: #0066cc;">Haslams, Reading</a>: £340,000, Sold STC' in html)
        assert ('properties/91000002" style="color: #0066cc;">Agent not recorded</a>: £330,000, off the market'
                in html)

    def test_no_neighbour_line_without_neighbours(self, svc):
        assert "Neighbour" not in svc.render_property_updates_email("R", [_snapshot()])

    def test_fr813_other_verdicts_show_on_the_card(self, svc):
        snapshot = _snapshot()
        snapshot.verdict = "SHORTLIST"
        assert "<strong>Verdict:</strong> SHORTLIST" in svc.render_property_updates_email("R", [snapshot])


class TestBadgeLayout:
    """The badges run across the whole card, above both columns, each on
    one line, so four of them do not crowd the left column."""

    def _html(self, svc):
        snapshot = _snapshot(change_type=ChangeType.PRICE_CHANGE, price=350000, previous_price=375000)
        snapshot.status = snapshot.previous_status = "SOLD STC"
        snapshot.offer_type, snapshot.previous_offer_type = "Offers in Excess of", None
        snapshot.previous_description = "Nice house."
        snapshot.description = "Nice house. No onward chain."
        return svc.render_property_updates_email("R", [snapshot])

    def test_badges_sit_above_the_column_table(self, svc):
        html = self._html(svc)
        card = html[html.index("PRICE REDUCED (was £375,000)") - 2000:]
        badges_end = card.index("DESCRIPTION: NO ONWARD CHAIN")
        assert card.index('<table role="presentation"') > badges_end
        for text in ("PRICE REDUCED (was £375,000)", ">SOLD STC<", "OFFER TYPE: Offers in Excess of (was none)"):
            assert card.index(text) < badges_end + 50

    def test_each_badge_stays_on_one_line_without_flex(self, svc):
        html = self._html(svc)
        spans = [s for s in html.split("<span ")[1:] if "font-weight: bold" in s]
        assert len(spans) == 4
        assert all("white-space: nowrap" in s and "display: inline-block" in s for s in spans)
        assert "display: flex" not in html

    def test_columns_stack_on_a_phone(self, svc):
        html = self._html(svc)
        assert "@media only screen and (max-width: 600px)" in html
        assert 'class="card-col card-col-left"' in html and 'class="card-col card-col-right"' in html


# ---------------------------------------------------------------------------
# Auction (FR-3.8, FR-3.9, the email side of AC-40)
# ---------------------------------------------------------------------------


class TestAuctionCard:
    @staticmethod
    def html(svc, *snapshots):
        return " ".join(svc.render_property_updates_email("R", list(snapshots)).split())

    def test_an_auction_listing_has_the_badge_and_the_sale_line(self, svc):
        snapshot = _snapshot(change_type=ChangeType.PRICE_CHANGE, price=265000, previous_price=275000)
        snapshot.is_auction, snapshot.previous_is_auction = True, True
        html = self.html(svc, snapshot)
        assert ">AUCTION<" in html
        assert "<strong>Sale:</strong> by auction, buyer's fees may apply" in html
        assert "PRICE REDUCED" in html

    def test_a_listing_going_to_auction(self, svc):
        snapshot = _snapshot(change_type=ChangeType.OTHER_CHANGE)
        snapshot.is_auction, snapshot.previous_is_auction = True, False
        html = self.html(svc, snapshot)
        assert ">AUCTION (was private sale)<" in html
        assert ">UPDATED<" not in html
        assert "1 auction changed" in html

    def test_a_listing_coming_off_auction(self, svc):
        snapshot = _snapshot(change_type=ChangeType.OTHER_CHANGE)
        snapshot.is_auction, snapshot.previous_is_auction = False, True
        html = self.html(svc, snapshot)
        assert ">NO LONGER AUCTION<" in html
        assert "<strong>Sale:</strong>" not in html

    @pytest.mark.parametrize("flag", [False, None])
    def test_a_private_or_unknown_sale_has_none_of_it(self, svc, flag):
        snapshot = _snapshot()
        snapshot.is_auction = flag
        html = self.html(svc, snapshot)
        assert "AUCTION" not in html and "<strong>Sale:</strong>" not in html

    def test_the_first_flag_read_is_no_change(self, svc):
        snapshot = _snapshot(change_type=ChangeType.OTHER_CHANGE)
        snapshot.is_auction, snapshot.previous_is_auction = True, None
        html = self.html(svc, snapshot)
        assert "(was private sale)" not in html and ">AUCTION<" in html

    def test_another_listing_of_a_watched_house_at_auction(self, svc):
        snapshot = _snapshot(change_type=ChangeType.PRICE_CHANGE, price=345000, previous_price=360000)
        snapshot.watched = True
        snapshot.other_listings = [
            {"listing_id": "95372238", "agent": "First for Auctions", "price": 275000, "status": None,
             "live": True, "is_auction": True},
        ]
        html = self.html(svc, snapshot)
        assert "First for Auctions</a>: £275,000, available, auction" in html


# ---------------------------------------------------------------------------
# The VIEWED badge (FR-11.8): a tooltip on a desktop, lines under it on a phone
# ---------------------------------------------------------------------------


def _viewing(**changes):
    from datetime import date
    viewing = {
        "last_viewed": date(2026, 12, 13), "impression": "maybe", "viewings": 2,
        "findings": [
            {"severity": "serious", "category": "roof", "description": "Flat roof at its end",
             "cost_low": 4000, "cost_high": 6000, "optional": False},
            {"severity": "moderate", "category": "garden_fences", "description": "Fences down",
             "cost_low": 2000, "cost_high": 2000, "optional": False},
            {"severity": "cosmetic", "category": "layout", "description": "Open up the kitchen",
             "cost_low": None, "cost_high": None, "optional": True},
        ],
        "deal_breakers": [],
        "estimate": {"low": 6000, "high": 8000, "findings": 2, "provisional": True, "why": ["serious: Flat roof"]},
    }
    viewing.update(changes)
    return viewing


class TestViewedCard:
    def test_the_badge_and_its_tooltip(self, svc):
        snapshot = _snapshot()
        snapshot.viewing = _viewing()
        html = svc.render_property_updates_email("R", [snapshot])
        assert ">VIEWED 13 DEC<" in html and "background: #1864ab" in html
        assert ('title="Viewed 13 Dec 2026 · maybe · 2 viewings\nEstimate: £6,000–£8,000 · provisional\n'
                'Serious:\n• roof: Flat roof at its end (£4,000–£6,000)\n'
                'Other findings, by category:\n• garden and fences (1): £2,000\n'
                'Optional, not counted (1): no cost yet"') in html
        assert "cursor: help" in html

    def test_a_phone_shows_the_same_lines_under_the_badges(self, svc):
        snapshot = _snapshot()
        snapshot.viewing = _viewing()
        html = svc.render_property_updates_email("R", [snapshot])
        assert 'class="viewing-details" style="display: none; max-height: 0; overflow: hidden; mso-hide: all;' in html
        assert "Viewed 13 Dec 2026 · maybe · 2 viewings<br>Estimate: £6,000–£8,000 · provisional<br>" in html
        assert ".viewing-details {" in html and "display: block !important;" in html

    def test_a_deal_breaker_is_named_on_the_badge_and_first(self, svc):
        snapshot = _snapshot()
        snapshot.viewing = _viewing(
            findings=[{"severity": "deal_breaker", "category": "cracks", "description": "Subsidence",
                       "cost_low": None, "cost_high": None, "optional": False}],
            deal_breakers=["Subsidence"], viewings=1, impression="no",
            estimate={"low": 0, "high": 0, "findings": 0, "provisional": False, "why": []})
        html = svc.render_property_updates_email("R", [snapshot])
        assert ">VIEWED 13 DEC · DEAL-BREAKER<" in html and "background: #a61e4d" in html
        assert 'title="Viewed 13 Dec 2026 · no\nEstimate: no works counted\nDeal-breaker: Subsidence"' in html

    def test_findings_short_of_serious_are_summed_by_category_the_costliest_first(self):
        def finding(severity, category, low=None, high=None, optional=False, description="x"):
            return {"severity": severity, "category": category, "description": description, "cost_low": low,
                    "cost_high": high, "optional": optional}
        snapshot = _snapshot()
        snapshot.viewing = _viewing(findings=[
            finding("serious", "damp", 1500, 5000, description="Damp in the rear bedroom"),
            finding("serious", "electrics", 5500, 8500, optional=True),
            finding("moderate", "windows", 5000, 9200), finding("moderate", "windows", 1200, 2500),
            finding("moderate", "roof", 1800, 4000), finding("cosmetic", "roof"),
            finding("moderate", "garden_fences"),
            finding("cosmetic", "other", 4000, 7500, optional=True)])
        assert snapshot.viewing_lines[2:] == [
            "Serious:", "• damp: Damp in the rear bedroom (£1,500–£5,000)",
            "Other findings, by category:",
            "• windows (2): £6,200–£11,700",
            "• roof (2): £1,800–£4,000 + 1 with no cost yet",
            "• garden and fences (1): no cost yet",
            "Optional, not counted (2): £9,500–£16,000"]

    def test_quotes_and_brackets_in_a_finding_are_escaped(self, svc):
        snapshot = _snapshot()
        snapshot.viewing = _viewing(findings=[{"severity": "serious", "category": "cracks",
                                               "description": 'A "wide" crack <5mm', "cost_low": None,
                                               "cost_high": None, "optional": False}])
        html = svc.render_property_updates_email("R", [snapshot])
        assert "A &#34;wide&#34; crack &lt;5mm" in html and 'A "wide" crack' not in html

    def test_a_card_of_a_house_never_viewed_has_none_of_it(self, svc):
        html = svc.render_property_updates_email("R", [_snapshot()])
        assert ">VIEWED" not in html and 'class="viewing-details"' not in html
