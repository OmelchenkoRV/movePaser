"""
Test script for Jinja2 email templates

Run this to verify templates render correctly before full refactoring.

Usage:
    python -m workers.email.test_templates
"""
from jinja2 import Environment, FileSystemLoader, select_autoescape
from pathlib import Path
from datetime import datetime
from enum import Enum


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
        self.description = kwargs.get('description', 'A beautiful 3 bedroom terraced house in the heart of Epsom. This property features a modern kitchen, spacious living room, and well-maintained garden.')
        self.added_on = kwargs.get('added_on', '2026-04-01')
        self.reduced_on = kwargs.get('reduced_on')
        self.created_at = datetime.now()
        self.change_type = kwargs.get('change_type', ChangeType.NEW)
        self.previous_price = kwargs.get('previous_price')
        self.previous_status = kwargs.get('previous_status')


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
    elif price > 0:
        return f"+£{price:,}"
    else:
        return f"£{price:,}"


def test_templates():
    """Test all email templates"""
    # Setup Jinja2 environment
    template_dir = Path(__file__).parent / 'templates'
    env = Environment(
        loader=FileSystemLoader(str(template_dir)),
        autoescape=select_autoescape(['html', 'xml']),
        trim_blocks=True,
        lstrip_blocks=True
    )

    # Register custom filters
    env.filters['truncate_description'] = truncate_description
    env.filters['format_price'] = format_price

    print("Testing email templates...")
    print("=" * 60)

    # Test 1: Property Update Email (with new property)
    print("\n1. Testing property_update_email.html (NEW property)...")
    try:
        template = env.get_template('property_update_email.html')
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

        # Save to file for inspection
        output_file = Path(__file__).parent / 'test_output_new.html'
        output_file.write_text(html, encoding='utf-8')
        print(f"   [OK] Rendered successfully ({len(html)} chars)")
        print(f"   [OK] Saved to: {output_file}")

    except Exception as e:
        print(f"   [ERROR] Error: {e}")
        return False

    # Test 2: Property Update Email (with price reduction)
    print("\n2. Testing property_update_email.html (PRICE REDUCED)...")
    try:
        template = env.get_template('property_update_email.html')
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

        output_file = Path(__file__).parent / 'test_output_price_reduced.html'
        output_file.write_text(html, encoding='utf-8')
        print(f"   [OK] Rendered successfully ({len(html)} chars)")
        print(f"   [OK] Saved to: {output_file}")

    except Exception as e:
        print(f"   [ERROR] Error: {e}")
        return False

    # Test 3: Price Alert Email
    print("\n3. Testing price_alert_email.html...")
    try:
        template = env.get_template('price_alert_email.html')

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

        output_file = Path(__file__).parent / 'test_output_price_alert.html'
        output_file.write_text(html, encoding='utf-8')
        print(f"   [OK] Rendered successfully ({len(html)} chars)")
        print(f"   [OK] Saved to: {output_file}")

    except Exception as e:
        print(f"   [ERROR] Error: {e}")
        return False

    # Test 4: Multiple properties in one email
    print("\n4. Testing property_update_email.html (MULTIPLE properties)...")
    try:
        template = env.get_template('property_update_email.html')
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

        output_file = Path(__file__).parent / 'test_output_multiple.html'
        output_file.write_text(html, encoding='utf-8')
        print(f"   [OK] Rendered successfully ({len(html)} chars)")
        print(f"   [OK] Saved to: {output_file}")

    except Exception as e:
        print(f"   [ERROR] Error: {e}")
        return False

    print("\n" + "=" * 60)
    print("[OK] All template tests passed!")
    print("\nGenerated test files:")
    print("  - test_output_new.html")
    print("  - test_output_price_reduced.html")
    print("  - test_output_price_alert.html")
    print("  - test_output_multiple.html")
    print("\nOpen these files in a browser to preview the emails.")

    return True


if __name__ == "__main__":
    success = test_templates()
    exit(0 if success else 1)
