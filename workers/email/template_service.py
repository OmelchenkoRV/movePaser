"""
Jinja2 template rendering service

Handles rendering of email templates with custom filters.
"""
from jinja2 import Environment, FileSystemLoader, select_autoescape
from pathlib import Path
from typing import Dict, Any, List
from datetime import datetime
from .models import PropertySnapshot, email_sections, summarize_badges
from .constants import MAX_DESCRIPTION_LENGTH, BADGE_STYLES


class TemplateService:
    """Handles email template rendering using Jinja2"""

    def __init__(self, template_dir: str = None):
        """
        Initialize template service

        Args:
            template_dir: Path to templates directory
                         (defaults to workers/email/templates/)
        """
        if template_dir is None:
            # Default to templates/ in same directory as this file
            current_dir = Path(__file__).parent
            template_dir = current_dir / 'templates'

        self.env = Environment(
            loader=FileSystemLoader(str(template_dir)),
            autoescape=select_autoescape(['html', 'xml']),
            trim_blocks=True,
            lstrip_blocks=True
        )

        # Register custom filters
        self.env.filters['truncate_description'] = self._truncate_description
        self.env.filters['format_price'] = self._format_price

    @staticmethod
    def _truncate_description(description: str, max_length: int = MAX_DESCRIPTION_LENGTH) -> str:
        """
        Truncate description to max length

        Args:
            description: Property description
            max_length: Maximum length (default from constants)

        Returns:
            Truncated description with ellipsis if needed
        """
        if not description:
            return "No description available"

        if len(description) <= max_length:
            return description

        return description[:max_length - 3] + "..."

    @staticmethod
    def _format_price(price: int) -> str:
        """
        Format price as currency

        Args:
            price: Price in pounds (can be negative for price changes)

        Returns:
            Formatted price string (e.g., "£450,000" or "-£30,000")
        """
        if price is None:
            return "Price not available"

        if price < 0:
            return f"-£{abs(price):,}"
        else:
            return f"£{price:,}"

    def render_property_updates_email(
        self,
        recipient_name: str,
        snapshots: List[PropertySnapshot],
        generated_at: str = None,
        failing_checks: List[Dict[str, Any]] = None
    ) -> str:
        """
        Render property updates email

        Args:
            recipient_name: Recipient's name or email
            snapshots: List of property snapshots
            generated_at: Timestamp string (defaults to now)
            failing_checks: Watched listings whose checks keep failing
                (FR-6.2): listing_id, check_errors, display_address, street

        Returns:
            Rendered HTML
        """
        if generated_at is None:
            generated_at = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        # Prepare context. change_summary is computed here (not in the
        # template) so the subject line and the in-body Summary share one
        # source of truth and cannot drift apart.
        context = {
            'recipient_name': recipient_name,
            'snapshots': snapshots,
            'sections': email_sections(snapshots),
            'failing_checks': failing_checks or [],
            'total_count': len(snapshots),
            'change_summary': summarize_badges(snapshots),
            'generated_at': generated_at,
            'badge_styles': BADGE_STYLES
        }

        template = self.env.get_template('property_update_email.html')
        return template.render(**context)

    def render_price_alert_email(
        self,
        listing_id: str,
        old_price: int,
        new_price: int,
        property_data: Dict[str, Any],
        generated_at: str = None
    ) -> str:
        """
        Render price change alert email

        Args:
            listing_id: Property ID
            old_price: Previous price
            new_price: New price
            property_data: Property information dict
            generated_at: Timestamp string (defaults to now)

        Returns:
            Rendered HTML
        """
        if generated_at is None:
            generated_at = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        price_change = new_price - old_price
        change_direction = "increased" if price_change > 0 else "decreased"
        change_color = "red" if price_change > 0 else "green"

        context = {
            'listing_id': listing_id,
            'old_price': old_price,
            'new_price': new_price,
            'price_change': price_change,
            'change_direction': change_direction,
            'change_color': change_color,
            'property_data': property_data,
            'generated_at': generated_at
        }

        template = self.env.get_template('price_alert_email.html')
        return template.render(**context)
