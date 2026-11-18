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
    def test_badges_beside_the_change_badge(self, svc):
        snapshot = _snapshot()
        snapshot.relations = ["relisted", "possible_match"]
        html = svc.render_property_updates_email("R", [snapshot])
        assert ">RELISTED<" in html and ">POSSIBLE MATCH<" in html and ">NEW<" in html

    def test_duplicate_listing(self, svc):
        snapshot = _snapshot()
        snapshot.relations = ["duplicate_listing"]
        assert ">DUPLICATE LISTING<" in svc.render_property_updates_email("R", [snapshot])

    def test_none_by_default(self, svc):
        html = svc.render_property_updates_email("R", [_snapshot()])
        assert "RELISTED" not in html and "DUPLICATE LISTING" not in html and "POSSIBLE MATCH" not in html
