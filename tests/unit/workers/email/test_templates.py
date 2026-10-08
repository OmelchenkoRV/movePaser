"""
Test suite for Jinja2 email templates

Run with pytest:
    pytest tests/workers/email/test_templates.py -v
"""
import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape
from pathlib import Path
from datetime import datetime
from enum import Enum

pytestmark = pytest.mark.unit


class ChangeType(str, Enum):
    """Temporary enum for testing"""
    NEW = 'new'
    PRICE_CHANGE = 'price_change'
    STATUS_CHANGE = 'status_change'
    OTHER_CHANGE = 'other_change'


class MockSnapshot:
    """Mock PropertySnapshot for testing"""
    def __init__(self, **kwargs):
        self.snapshot_id = kwargs.get('snapshot_id', 1)
        self.property_id = kwargs.get('property_id', '123456')
        self.url = f"https://www.rightmove.co.uk/properties/{self.property_id}"
        self.price = kwargs.get('price', 450000)
        self.bedrooms = kwargs.get('bedrooms', '3')
        self.property_type = kwargs.get('property_type', 'Terraced house')
        self.offer_type = kwargs.get('offer_type', 'For sale')
        self.status = kwargs.get('status', 'Available')
        self.display_address = kwargs.get('display_address', 'West Ewell, Epsom, Surrey, KT19 9DG')
        self.description = kwargs.get('description', 'A beautiful 3 bedroom terraced house in the heart of Epsom.')
        self.added_on = kwargs.get('added_on', '2026-04-01')
        self.reduced_on = kwargs.get('reduced_on')
        self.created_at = datetime.now()
        self.change_type = kwargs.get('change_type', ChangeType.NEW)
        self.previous_price = kwargs.get('previous_price')
        self.previous_status = kwargs.get('previous_status')
        # Badge predicates the template branches on. Default to False so
        # callers only opt-in to the badge they want to render.
        self.is_sold_stc = kwargs.get('is_sold_stc', False)
        self.is_under_offer = kwargs.get('is_under_offer', False)
        self.is_reserved = kwargs.get('is_reserved', False)
        self.is_price_reduced = kwargs.get('is_price_reduced', False)
        self.is_price_increased = kwargs.get('is_price_increased', False)
        self.is_back_to_market = kwargs.get('is_back_to_market', False)
        self.is_off_the_market = kwargs.get('is_off_the_market', False)
        self.is_reduced_before_tracking = kwargs.get('is_reduced_before_tracking', False)


def truncate_description(description: str, max_length: int = 500) -> str:
    """Truncate description to max length"""
    if not description:
        return "No description available"
    if len(description) <= max_length:
        return description
    return description[:max_length - 3] + "..."


def format_price(price) -> str:
    """Format price as currency"""
    if price is None:
        return "Price not available"
    if price < 0:
        return f"-£{abs(price):,}"
    else:
        return f"£{price:,}"


@pytest.fixture
def jinja_env():
    """Jinja2 environment fixture"""
    # Templates are in workers/email/templates
    # From tests/unit/workers/email/test_templates.py, go up to project root
    template_dir = Path(__file__).parent.parent.parent.parent.parent / 'workers' / 'email' / 'templates'

    env = Environment(
        loader=FileSystemLoader(str(template_dir)),
        autoescape=select_autoescape(['html', 'xml']),
        trim_blocks=True,
        lstrip_blocks=True
    )

    # Register custom filters
    env.filters['truncate_description'] = truncate_description
    env.filters['format_price'] = format_price

    return env


def test_new_property_email(jinja_env):
    """Test property_update_email.html with NEW property"""
    template = jinja_env.get_template('property_update_email.html')

    snapshots = [
        MockSnapshot(
            property_id='123456',
            price=450000,
            bedrooms='3',
            property_type='Terraced house',
            change_type=ChangeType.NEW
        )
    ]

    html = template.render(
        recipient_name='John Doe',
        snapshots=snapshots,
        total_count=len(snapshots),
        generated_at=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    )

    assert html is not None
    assert len(html) > 1000
    assert 'John Doe' in html
    assert 'NEW' in html or 'new' in html


def test_price_reduced_email(jinja_env):
    """Test property_update_email.html with PRICE REDUCED"""
    template = jinja_env.get_template('property_update_email.html')

    snapshots = [
        MockSnapshot(
            property_id='789012',
            price=420000,
            previous_price=450000,
            bedrooms='3',
            property_type='Semi-detached house',
            change_type=ChangeType.PRICE_CHANGE,
            reduced_on='2026-04-07'
        )
    ]

    html = template.render(
        recipient_name='Jane Smith',
        snapshots=snapshots,
        total_count=len(snapshots),
        generated_at=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    )

    assert html is not None
    assert len(html) > 1000
    assert 'Jane Smith' in html


def test_price_alert_email(jinja_env):
    """Test price_alert_email.html"""
    template = jinja_env.get_template('price_alert_email.html')

    html = template.render(
        property_id='123456',
        old_price=450000,
        new_price=420000,
        price_change=-30000,
        change_direction='decreased',
        change_color='green',
        property_data={
            'url': 'https://www.rightmove.co.uk/properties/123456',
            'bedrooms': '3',
            'property_type': 'Terraced house',
            'display_address': 'West Ewell, Epsom, Surrey, KT19 9DG',
            'status': 'Available'
        },
        generated_at=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    )

    assert html is not None
    assert len(html) > 1000
    assert '123456' in html
    assert 'decreased' in html


def test_multiple_properties_email(jinja_env):
    """Test property_update_email.html with MULTIPLE properties"""
    template = jinja_env.get_template('property_update_email.html')

    snapshots = [
        MockSnapshot(
            property_id='111111',
            price=350000,
            bedrooms='2',
            property_type='Flat',
            change_type=ChangeType.NEW
        ),
        MockSnapshot(
            property_id='222222',
            price=480000,
            previous_price=520000,
            bedrooms='4',
            property_type='Detached house',
            change_type=ChangeType.PRICE_CHANGE,
            reduced_on='2026-04-08'
        ),
        MockSnapshot(
            property_id='333333',
            price=395000,
            bedrooms='3',
            property_type='Semi-detached',
            status='Under Offer',
            previous_status='Available',
            change_type=ChangeType.STATUS_CHANGE
        )
    ]

    html = template.render(
        recipient_name='Test User',
        snapshots=snapshots,
        total_count=len(snapshots),
        generated_at=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    )

    assert html is not None
    assert len(html) > 5000  # Should be longer with 3 properties
    assert 'Test User' in html
    assert '111111' in html
    assert '222222' in html
    assert '333333' in html


def test_template_filters():
    """Test custom Jinja2 filters"""
    # Test format_price
    assert format_price(450000) == '£450,000'
    assert format_price(-30000) == '-£30,000'
    assert format_price(None) == 'Price not available'
    assert format_price(0) == '£0'

    # Test truncate_description
    long_desc = 'A' * 600
    truncated = truncate_description(long_desc)
    assert len(truncated) == 500
    assert truncated.endswith('...')

    short_desc = 'Short description'
    assert truncate_description(short_desc) == short_desc

    assert truncate_description(None) == "No description available"
    assert truncate_description('') == "No description available"


def test_off_the_market_badge_renders_in_property_card(jinja_env):
    """A status-change snapshot with is_off_the_market=True must render
    the OFF THE MARKET badge (not fall through to the generic teal
    STATUS_CHANGE badge or to BACK TO MARKET).
    """
    template = jinja_env.get_template('property_card.html')
    snapshot = MockSnapshot(
        property_id='999999',
        change_type=ChangeType.STATUS_CHANGE,
        status='OFF THE MARKET',
        previous_status='Available',
        is_off_the_market=True,
    )
    html = template.render(snapshot=snapshot)

    assert 'OFF THE MARKET' in html
    # The dark-slate background is the chosen OFF THE MARKET colour.
    assert '#343a40' in html
    # And it must NOT also render the generic STATUS_CHANGE teal banner.
    assert 'STATUS: OFF THE MARKET' not in html
    assert '#17a2b8' not in html


def test_off_the_market_outranks_back_to_market_in_template(jinja_env):
    """When both is_off_the_market and is_back_to_market would match
    (OFF THE MARKET is technically a status-change away from SOLD STC),
    the template must pick OFF THE MARKET - matching primary_badge
    precedence in models.py.
    """
    template = jinja_env.get_template('property_card.html')
    snapshot = MockSnapshot(
        change_type=ChangeType.STATUS_CHANGE,
        status='OFF THE MARKET',
        previous_status='SOLD STC',
        is_off_the_market=True,
        is_back_to_market=True,  # shape-matches; OFF THE MARKET still wins
    )
    html = template.render(snapshot=snapshot)

    assert 'OFF THE MARKET' in html
    assert 'BACK TO MARKET' not in html


def test_new_reserved_property_renders_reserved_not_new(jinja_env):
    """Regression for property 90607695: a first snapshot that is already
    RESERVED must render the deep-orange RESERVED badge, not the green
    NEW badge (nothing actionable about a property a buyer has taken).
    """
    template = jinja_env.get_template('property_card.html')
    snapshot = MockSnapshot(
        property_id='90607695',
        change_type=ChangeType.NEW,
        status='RESERVED',
        is_reserved=True,
    )
    html = template.render(snapshot=snapshot)

    assert 'RESERVED' in html
    assert '#e8590c' in html
    assert '>NEW<' not in html


def test_new_already_reduced_renders_price_reduced_not_new(jinja_env):
    """Regression for property 92211792: first snapshot already carries a
    Rightmove 'Reduced on' date. Render PRICE REDUCED (no 'was' amount -
    the previous price is unknown), not the green NEW badge."""
    template = jinja_env.get_template('property_card.html')
    snapshot = MockSnapshot(
        property_id='92211792',
        change_type=ChangeType.NEW,
        reduced_on='08/10/2026',
        is_reduced_before_tracking=True,
    )
    html = template.render(snapshot=snapshot)

    assert 'PRICE REDUCED' in html
    assert '#6f42c1' in html
    assert '(was' not in html
    assert '>NEW<' not in html


def test_price_reduced_reserved_shows_both_badges(jinja_env):
    """Price drop on a reserved property renders PRICE REDUCED and the
    RESERVED companion badge, mirroring the sold/under-offer treatment."""
    template = jinja_env.get_template('property_card.html')
    snapshot = MockSnapshot(
        change_type=ChangeType.PRICE_CHANGE,
        status='RESERVED',
        price=280000,
        previous_price=300000,
        is_price_reduced=True,
        is_reserved=True,
    )
    html = template.render(snapshot=snapshot)

    assert 'PRICE REDUCED' in html
    assert 'RESERVED' in html
    assert '#e8590c' in html


def test_status_change_to_reserved_renders_reserved_badge(jinja_env):
    """Available -> RESERVED renders the RESERVED badge, not the generic
    teal STATUS: X (was Y) banner."""
    template = jinja_env.get_template('property_card.html')
    snapshot = MockSnapshot(
        change_type=ChangeType.STATUS_CHANGE,
        status='RESERVED',
        previous_status='Available',
        is_reserved=True,
    )
    html = template.render(snapshot=snapshot)

    assert 'RESERVED' in html
    assert '#e8590c' in html
    assert 'STATUS: RESERVED' not in html
    assert '#17a2b8' not in html
