"""
Data models for email/notification system

All models use dataclasses for clean, type-safe data structures.
"""
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from utils.description_flags import DEFAULT_FLAGS, FlagPhrases

# A first snapshot only gets PRICE REDUCED if Rightmove's 'Reduced on'
# date is this recent; older reductions are stale news and stay NEW.
RECENT_REDUCTION_WINDOW = timedelta(days=7)


# FR-11.8: the costs on a viewed house's card.

def _cost(low: int, high: int) -> str:
    """'£2,000', or '£300–£800'."""
    return f"£{low:,}" if low == high else f"£{low:,}–£{high:,}"


def _category(category: str) -> str:
    return "garden and fences" if category == "garden_fences" else category.replace("_", " ")


def _sum(findings: List[Dict[str, Any]]) -> Tuple[int, int]:
    """The low and high costs of the findings that have one."""
    costed = [f for f in findings if f["cost_low"] is not None]
    return sum(f["cost_low"] for f in costed), sum(f["cost_high"] for f in costed)


def _costs_of(findings: List[Dict[str, Any]]) -> str:
    """'£1,500–£4,000', '£1,500–£4,000 + 1 with no cost yet', or 'no cost yet'."""
    uncosted = sum(1 for f in findings if f["cost_low"] is None)
    if uncosted == len(findings):
        return "no cost yet"
    text = _cost(*_sum(findings))
    return text + (f" + {uncosted} with no cost yet" if uncosted else "")


class ChangeType(str, Enum):
    """Types of property changes"""
    NEW = 'new'
    PRICE_CHANGE = 'price_change'
    STATUS_CHANGE = 'status_change'
    OTHER_CHANGE = 'other_change'


class Badge(str, Enum):
    """
    Primary badge category for a snapshot.

    Drives both the per-card badge precedence (property_card.html) and the
    email summary, so the summary counts can never disagree with the cards.
    Values match the keys of BADGE_STYLES in constants.py.
    """
    NEW = 'new'
    SOLD_STC = 'sold_stc'
    UNDER_OFFER = 'under_offer'
    RESERVED = 'reserved'
    PRICE_REDUCED = 'price_reduced'
    PRICE_INCREASED = 'price_increased'
    BACK_TO_MARKET = 'back_to_market'
    OFF_THE_MARKET = 'off_the_market'
    STATUS_CHANGE = 'status_change'
    # FR-3.4, FR-3.6: what an 'other' change was, when it was one of these.
    OFFER_TYPE_CHANGE = 'offer_type_change'
    DESCRIPTION_FLAG = 'description_flag'
    # FR-3.8, FR-3.9: the listing went to auction or came off it.
    AUCTION_CHANGE = 'auction_change'
    UPDATED = 'updated'
    # Not a change badge: shown beside one on every card of a watched
    # house (FR-5.12), and counted first in the summary (FR-5.14).
    WATCHLIST = 'watchlist'
    # Shown on the card of a new listing that shares its house with
    # another (FR-4.9, FR-4.12), derived from the dwelling. RELISTED and
    # DUPLICATE LISTING take the place of NEW, on the card and in the
    # summary; POSSIBLE MATCH sits beside NEW and is never counted.
    RELISTED = 'relisted'
    DUPLICATE_LISTING = 'duplicate_listing'
    POSSIBLE_MATCH = 'possible_match'


@dataclass
class PropertySnapshot:
    """Property snapshot with change detection"""
    snapshot_id: int
    listing_id: str
    url: str
    price: Optional[int]
    bedrooms: Optional[str]
    property_type: Optional[str]
    offer_type: Optional[str]
    status: Optional[str]
    display_address: Optional[str]
    description: Optional[str]
    added_on: Optional[str]
    reduced_on: Optional[str]
    created_at: datetime

    # Change detection
    change_type: ChangeType
    previous_price: Optional[int] = None
    previous_status: Optional[str] = None
    previous_offer_type: Optional[str] = None       # FR-3.4
    previous_description: Optional[str] = None      # FR-3.6
    # FR-3.8, FR-3.9: Rightmove's auction flag on this snapshot and the
    # previous one; None when it was not read.
    is_auction: Optional[bool] = None
    previous_is_auction: Optional[bool] = None

    # Watchlist (FR-5.11 to FR-5.13): set when the listing belongs to a
    # watched house. other_listings are the house's other listings, each
    # with listing_id, agent, price, status and live.
    watched: bool = False
    watch_reason: Optional[str] = None
    agent: Optional[str] = None
    dwelling_id: Optional[int] = None
    other_listings: List[Dict[str, Any]] = field(default_factory=list)

    # FR-4.12, on the card of a new listing: 'relisted',
    # 'duplicate_listing' and 'possible_match', as BADGE_STYLES keys.
    relations: List[str] = field(default_factory=list)
    # For a relisted one, the listing it relists: listing_id,
    # off_market_at and price (its last known price, or None).
    relisted_from: Optional[Dict[str, Any]] = None

    # FR-6.3, on the card of a possible match: listings of rejected houses
    # it may be the same house as.
    rejected_matches: List[str] = field(default_factory=list)

    # FR-4.13: houses marked by hand as neighbours of the listing's house,
    # each with dwelling_id and listings (listing_id, agent, price, status,
    # live, is_auction), shown as comparables.
    neighbours: List[Dict[str, Any]] = field(default_factory=list)

    # FR-8.13: the verdict on the listing's house, if any. A REJECT card
    # is left out of the email, so only other verdicts reach a card.
    verdict: Optional[str] = None

    # FR-11.8: what the viewings of the listing's house found
    # (db/repositories/viewings.viewing_summaries), or None when it was
    # never viewed.
    viewing: Optional[Dict[str, Any]] = None

    # FR-10.4: the email run's flag phrases, from app_settings.
    flags: FlagPhrases = field(default=DEFAULT_FLAGS, repr=False, compare=False)

    @property
    def viewing_badge_text(self) -> str:
        """'VIEWED 13 DEC', and '· DEAL-BREAKER' when a viewing found one."""
        if not self.viewing:
            return ""
        day = self.viewing["last_viewed"]
        text = f"VIEWED {day.day} {day.strftime('%b').upper()}"
        return text + " · DEAL-BREAKER" if self.viewing["deal_breakers"] else text

    @property
    def viewing_lines(self) -> List[str]:
        """What the viewings found, a line each, for the VIEWED badge's
        tooltip and, on a phone, the lines under it (FR-11.8): the last
        viewing's date and impression, the estimate's range, any
        deal-breaker, the serious findings in full, the rest of the counted
        ones by category with their costs, the most costly first, and the
        optional ones, which the estimate leaves out, on one line."""
        v = self.viewing
        if not v:
            return []
        day = v["last_viewed"]
        impression = {"go_on": "go on", "maybe": "maybe", "no": "no"}.get(v["impression"])
        lines = [f"Viewed {day.day} {day.strftime('%b %Y')}" + (f" · {impression}" if impression else "")
                 + (f" · {v['viewings']} viewings" if v["viewings"] > 1 else "")]
        e = v["estimate"]
        if e["findings"]:
            lines.append(f"Estimate: {_cost(e['low'], e['high'])}" + (" · provisional" if e["provisional"] else ""))
        else:
            lines.append("Estimate: no works counted")
        lines += [f"Deal-breaker: {d}" for d in v["deal_breakers"]]

        counted = [f for f in v["findings"] if not f["optional"] and f["severity"] != "deal_breaker"]
        serious = [f for f in counted if f["severity"] == "serious"]
        if serious:
            lines.append("Serious:")
            lines += [f"• {_category(f['category'])}: {f['description']}"
                      + (f" ({_cost(f['cost_low'], f['cost_high'])})" if f["cost_low"] is not None else "")
                      for f in serious]
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for f in counted:
            if f["severity"] != "serious":
                groups.setdefault(f["category"], []).append(f)
        if groups:
            lines.append("Other findings, by category:")
            for category, group in sorted(groups.items(), key=lambda g: (-_sum(g[1])[1], g[0])):
                lines.append(f"• {_category(category)} ({len(group)}): {_costs_of(group)}")
        optional = [f for f in v["findings"] if f["optional"] and f["severity"] != "deal_breaker"]
        if optional:
            lines.append(f"Optional, not counted ({len(optional)}): {_costs_of(optional)}")
        return lines

    @property
    def viewing_title(self) -> str:
        """The VIEWED badge's tooltip."""
        return "\n".join(self.viewing_lines)

    @property
    def relation_badge(self) -> Optional[Badge]:
        """FR-4.12: RELISTED or DUPLICATE LISTING, the badge that takes the
        place of NEW on a new listing's card; RELISTED when it is both."""
        for badge in (Badge.RELISTED, Badge.DUPLICATE_LISTING):
            if badge.value in self.relations:
                return badge
        return None

    @property
    def relisted_text(self) -> str:
        """The RELISTED badge, with when the earlier listing went off the
        market and its last price, as far as they are known:
        'RELISTED (off 14/10/2026, was £410,000)'."""
        source = self.relisted_from or {}
        parts = []
        if source.get('off_market_at') is not None:
            parts.append(f"off {source['off_market_at']:%d/%m/%Y}")
        if isinstance(source.get('price'), int):
            parts.append(f"was £{source['price']:,}")
        return 'RELISTED' + (f" ({', '.join(parts)})" if parts else '')

    @property
    def is_new(self) -> bool:
        """Check if this is a new property"""
        return self.change_type == ChangeType.NEW

    @property
    def is_price_reduced(self) -> bool:
        """Check if price was reduced"""
        return (self.change_type == ChangeType.PRICE_CHANGE
                and self.previous_price is not None
                and self.price is not None
                and self.price < self.previous_price)

    @property
    def is_price_increased(self) -> bool:
        """Check if price was increased"""
        return (self.change_type == ChangeType.PRICE_CHANGE
                and self.previous_price is not None
                and self.price is not None
                and self.price > self.previous_price)

    @property
    def is_reduced_before_tracking(self) -> bool:
        """First snapshot of a listing Rightmove marks as recently reduced.

        Typically a property whose price drop just brought it into the
        search range. We have no previous snapshot, so the old price is
        unknown - but 'NEW' would hide the reduction Rightmove reports.

        Only reductions within RECENT_REDUCTION_WINDOW of the snapshot
        count: Rightmove keeps showing 'Reduced on' for months, so an old
        cut on a listing first seen via a new search is not news.
        reduced_on is the scraper's dd/mm/yyyy string; unparseable values
        fall back to NEW.
        """
        if self.change_type != ChangeType.NEW or not self.reduced_on:
            return False
        try:
            reduced = datetime.strptime(self.reduced_on, '%d/%m/%Y').date()
        except ValueError:
            return False
        return self.created_at.date() - reduced <= RECENT_REDUCTION_WINDOW

    @property
    def offer_type_changed(self) -> bool:
        """FR-3.4: the price qualifier changed. As in has_changes(), only
        a change to a known qualifier counts."""
        return (self.change_type != ChangeType.NEW
                and self.offer_type is not None
                and self.offer_type != self.previous_offer_type)

    @property
    def flags_appeared(self) -> List[str]:
        """FR-3.6: flag phrases the description gained since the previous
        snapshot, most specific only ('sold at auction', not also
        'auction'). Empty for a new listing."""
        if self.change_type == ChangeType.NEW or self.previous_description is None:
            return []
        return self.flags.appeared(self.previous_description, self.description)

    @property
    def auction_changed(self) -> bool:
        """FR-3.8: the listing went to auction or came off it. As in
        has_changes(), only a turn between two known values counts."""
        return (self.change_type != ChangeType.NEW
                and self.is_auction is not None
                and self.previous_is_auction is not None
                and self.is_auction != self.previous_is_auction)

    @property
    def is_sold_stc(self) -> bool:
        """Check if property is Sold STC"""
        return self.status is not None and 'SOLD' in self.status.upper()

    @property
    def is_under_offer(self) -> bool:
        """Check if property is Under Offer"""
        return self.status is not None and 'UNDER OFFER' in self.status.upper()

    @property
    def is_reserved(self) -> bool:
        """Check if property is Reserved.

        Sales-side equivalent of Under Offer (a buyer has committed,
        subject to contract); Rightmove uses it mostly on new builds.
        LET AGREED is deliberately NOT matched - this system tracks
        sales, not lettings.
        """
        return self.status is not None and 'RESERVED' in self.status.upper()

    @property
    def is_back_to_market(self) -> bool:
        """Check if property returned to market from an inactive state.

        Inactive = sold / under offer / reserved / off the market. The
        OFF THE MARKET case is a re-listing (e.g. a sale fell through and
        the agent put it back up).
        """
        return (
            self.change_type == ChangeType.STATUS_CHANGE
            and self.previous_status is not None
            and ('SOLD' in self.previous_status.upper()
                 or 'UNDER OFFER' in self.previous_status.upper()
                 or 'RESERVED' in self.previous_status.upper()
                 or 'OFF THE MARKET' in self.previous_status.upper())
            and not self.is_sold_stc
            and not self.is_under_offer
            and not self.is_reserved
        )

    @property
    def is_off_the_market(self) -> bool:
        """Property no longer for sale on Rightmove.

        Umbrella status: covers withdrawn-by-agent ('removed' on the
        Rightmove page), re-listing, and any other "not actively for
        sale" reason. The repository layer suppresses *expected*
        transitions (SOLD STC -> OFF THE MARKET, UNDER OFFER -> OFF
        THE MARKET), so any snapshot reaching the email render is an
        unexpected change worth notifying about.
        """
        return self.status is not None and 'OFF THE MARKET' in self.status.upper()

    @property
    def primary_badge(self) -> Badge:
        """
        The single badge that best represents this snapshot for the summary.

        A card may show two badges (e.g. PRICE REDUCED + SOLD STC); for
        counting, each property maps to exactly one primary badge so the
        summary totals equal the property count.

        Within NEW and PRICE_CHANGE, Sold STC / Under Offer outrank the price
        badge: once a property is sold its price movement is informational
        only, not a buying decision. A return to market is its own badge.
        A new listing of a house listed before, or by another agent now,
        counts as relisted or duplicate listing, not new (FR-4.12).

        OFF_THE_MARKET outranks EVERY branch: when a listing is taken
        off the market the scraper writes a snapshot with NULL price,
        which the SQL classifies as 'price_change' (NULL is DISTINCT from
        the previous price). If we only checked OFF_THE_MARKET inside the
        STATUS_CHANGE arm, off-market properties would fall through to
        Badge.UPDATED for that case - which is the bug we shipped a fix
        for in a previous revision.
        """
        if self.is_off_the_market:
            return Badge.OFF_THE_MARKET

        if self.change_type == ChangeType.NEW:
            if self.is_sold_stc:
                return Badge.SOLD_STC
            if self.is_under_offer:
                return Badge.UNDER_OFFER
            if self.is_reserved:
                return Badge.RESERVED
            if self.relation_badge is not None:
                return self.relation_badge
            if self.is_reduced_before_tracking:
                return Badge.PRICE_REDUCED
            return Badge.NEW
        if self.change_type == ChangeType.PRICE_CHANGE:
            if self.is_sold_stc:
                return Badge.SOLD_STC
            if self.is_under_offer:
                return Badge.UNDER_OFFER
            if self.is_reserved:
                return Badge.RESERVED
            if self.is_price_reduced:
                return Badge.PRICE_REDUCED
            if self.is_price_increased:
                return Badge.PRICE_INCREASED
            return Badge.UPDATED
        if self.change_type == ChangeType.STATUS_CHANGE:
            # OFF_THE_MARKET is terminal - outranks BACK TO MARKET / SOLD
            # STC because once a property is off the market, no other
            # status qualifier is actionable. Repository-layer suppression
            # already filtered the "expected" SOLD STC -> OFF THE MARKET
            # and UNDER OFFER -> OFF THE MARKET transitions, so anything
            # reaching here is genuinely worth notifying.
            if self.is_off_the_market:
                return Badge.OFF_THE_MARKET
            if self.is_back_to_market:
                return Badge.BACK_TO_MARKET
            if self.is_sold_stc:
                return Badge.SOLD_STC
            if self.is_under_offer:
                return Badge.UNDER_OFFER
            if self.is_reserved:
                return Badge.RESERVED
            return Badge.STATUS_CHANGE
        if self.offer_type_changed:
            return Badge.OFFER_TYPE_CHANGE
        if self.flags_appeared:
            return Badge.DESCRIPTION_FLAG
        if self.auction_changed:
            return Badge.AUCTION_CHANGE
        return Badge.UPDATED


# Summary labels per badge, in the order they appear in the email summary line.
BADGE_SUMMARY_LABELS = [
    (Badge.NEW, 'new'),
    (Badge.RELISTED, 'relisted'),
    (Badge.DUPLICATE_LISTING, 'duplicate listing'),
    (Badge.SOLD_STC, 'Sold STC'),
    (Badge.UNDER_OFFER, 'Under Offer'),
    (Badge.RESERVED, 'Reserved'),
    (Badge.PRICE_REDUCED, 'price reduced'),
    (Badge.PRICE_INCREASED, 'price increased'),
    (Badge.BACK_TO_MARKET, 'back to market'),
    (Badge.OFF_THE_MARKET, 'off the market'),
    (Badge.STATUS_CHANGE, 'status change'),
    (Badge.OFFER_TYPE_CHANGE, 'offer type changed'),
    (Badge.DESCRIPTION_FLAG, 'description flag'),
    (Badge.AUCTION_CHANGE, 'auction changed'),
    (Badge.UPDATED, 'other'),
]


def summarize_badges(snapshots: List['PropertySnapshot']) -> str:
    """
    Build the change-summary string from snapshot badges.

    Each property is counted once: cards of watched houses as 'watchlist',
    first (FR-5.14), and every other card under its primary badge, e.g.
    '2 watchlist, 3 new, 2 Sold STC, 1 price reduced'. So the counts still
    add up to the number of cards. Used for both the email subject line
    and the in-body Summary block so the two always agree.
    """
    watched = sum(1 for s in snapshots if s.watched)
    counts = Counter(s.primary_badge for s in snapshots if not s.watched)
    parts = [f"{watched} watchlist"] if watched else []
    parts += [f"{counts[badge]} {label}"
              for badge, label in BADGE_SUMMARY_LABELS
              if counts.get(badge)]
    return ', '.join(parts)


SECTION_WATCHLIST = 'Watchlist'
SECTION_RELISTS = 'Relists and duplicate listings'
SECTION_OTHER = 'Other updates'


def is_relist_or_duplicate(snapshot: 'PropertySnapshot') -> bool:
    """FR-6.1: an unwatched card whose house was listed before or is
    listed by another agent now. Relations are set on new listings only,
    so these are the ones found that day."""
    return not snapshot.watched and snapshot.relation_badge is not None


def order_for_email(snapshots: List['PropertySnapshot']) -> List['PropertySnapshot']:
    """
    Watched cards first, grouped by house (FR-5.13), then the relists and
    duplicate listings among the rest (FR-6.1), then everything else.

    Houses come in the order of their first card, and every group, like
    the unwatched cards, keeps the order it came in (newest first from
    the repository).
    """
    groups: Dict[Any, List['PropertySnapshot']] = {}
    relists, rest = [], []
    for snapshot in snapshots:
        if snapshot.watched:
            groups.setdefault(snapshot.dwelling_id, []).append(snapshot)
        elif is_relist_or_duplicate(snapshot):
            relists.append(snapshot)
        else:
            rest.append(snapshot)
    return [s for group in groups.values() for s in group] + relists + rest


def email_sections(snapshots: List['PropertySnapshot']) -> List[Tuple[Optional[str], List['PropertySnapshot']]]:
    """
    The cards under their headings: Watchlist, then Relists and duplicate
    listings (FR-6.1), then Other updates, each only when it has cards.
    Without watched cards or relists there is one untitled section, so a
    plain day's email looks as it did.
    """
    watched = [s for s in snapshots if s.watched]
    relists = [s for s in snapshots if is_relist_or_duplicate(s)]
    rest = [s for s in snapshots if not s.watched and not is_relist_or_duplicate(s)]
    if not watched and not relists:
        return [(None, rest)] if rest else []
    sections = [(SECTION_WATCHLIST, watched), (SECTION_RELISTS, relists), (SECTION_OTHER, rest)]
    return [(title, cards) for title, cards in sections if cards]


@dataclass
class EmailRecipient:
    """Email recipient from users table"""
    id: int
    email: str
    name: Optional[str] = None

    @property
    def display_name(self) -> str:
        """Get display name (falls back to email)"""
        return self.name or self.email


@dataclass
class EmailResult:
    """Result from email sending operation"""
    success: bool
    service: str  # 'smtp'
    provider: str  # 'ionos', 'gmail', etc.
    recipients: int
    error_message: Optional[str] = None

    def to_dict(self) -> dict:
        """Convert to dictionary for JSON serialization"""
        return {
            'status': 'success' if self.success else 'error',
            'service': self.service,
            'provider': self.provider,
            'recipients': self.recipients,
            'message': self.error_message
        }


@dataclass
class NotificationStats:
    """Statistics from notification batch"""
    total_recipients: int = 0
    emails_sent: int = 0
    total_snapshots_sent: int = 0
    failed_recipients: int = 0

    @property
    def success_rate(self) -> float:
        """Calculate success rate percentage"""
        if self.total_recipients == 0:
            return 0.0
        return (self.emails_sent / self.total_recipients) * 100

    def to_dict(self) -> dict:
        """Convert to dictionary for JSON serialization"""
        return {
            'status': 'success' if self.failed_recipients == 0 else 'partial_failure',
            'recipients_sent': self.emails_sent,
            'total_recipients': self.total_recipients,
            'total_snapshots': self.total_snapshots_sent,
            'failed_recipients': self.failed_recipients,
            'success_rate': round(self.success_rate, 2)
        }
