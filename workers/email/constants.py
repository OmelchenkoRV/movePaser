"""
Constants for email system
"""

# Description truncation
MAX_DESCRIPTION_LENGTH = 500

# Lookback periods
DEFAULT_LOOKBACK_MINUTES = 60
DAILY_DIGEST_HOURS = 24

# SMTP provider detection
SMTP_PROVIDER_DETECTION = {
    'gmail': 'Gmail',
    'outlook': 'Outlook',
    'office365': 'Outlook',
    'yahoo': 'Yahoo',
    'ionos': 'Ionos'
}

# Change badge styles (for template context)
BADGE_STYLES = {
    'new': {
        'background': '#28a745',
        'color': 'white',
        'text': 'NEW'
    },
    'sold_stc': {
        'background': '#dc3545',
        'color': 'white',
        'text': 'SOLD STC'
    },
    'under_offer': {
        'background': '#fd7e14',
        'color': 'white',
        'text': 'UNDER OFFER'
    },
    'reserved': {
        # Deep orange - same family as UNDER OFFER because the two are
        # closest in meaning (buyer committed, subject to contract),
        # but a darker shade so the badges stay distinguishable.
        'background': '#e8590c',
        'color': 'white',
        'text': 'RESERVED'
    },
    'price_reduced': {
        'background': '#6f42c1',
        'color': 'white',
        'text': 'PRICE REDUCED'
    },
    'price_increased': {
        'background': '#ffc107',
        'color': 'black',
        'text': 'PRICE INCREASED'
    },
    'status_change': {
        'background': '#17a2b8',
        'color': 'white',
        'text': 'STATUS CHANGE'
    },
    'back_to_market': {
        'background': '#28a745',
        'color': 'white',
        'text': 'BACK TO MARKET'
    },
    'off_the_market': {
        # Dark slate - signals "no longer for sale, not actionable"
        # without the urgency of red (which is reserved for SOLD STC).
        # Covers withdrawn, sold-and-delisted, and re-listing.
        'background': '#343a40',
        'color': 'white',
        'text': 'OFF THE MARKET'
    },
    'offer_type_change': {
        # FR-3.4: names the old and new price qualifier.
        'background': '#1971c2',
        'color': 'white',
        'text': 'OFFER TYPE'
    },
    'description_flag': {
        # FR-3.6: names the phrase that appeared in the description.
        'background': '#f08c00',
        'color': 'black',
        'text': 'DESCRIPTION'
    },
    'auction': {
        # FR-3.9: sold by auction, so the guide price may be well below
        # what the house sells for.
        'background': '#5c940d',
        'color': 'white',
        'text': 'AUCTION'
    },
    'updated': {
        'background': '#6c757d',
        'color': 'white',
        'text': 'UPDATED'
    },
    'relisted': {
        # FR-4.12: the house was listed before and went off the market.
        'background': '#0b7285',
        'color': 'white',
        'text': 'RELISTED'
    },
    'duplicate_listing': {
        # FR-4.12: another agent has the same house live now.
        'background': '#5f3dc4',
        'color': 'white',
        'text': 'DUPLICATE LISTING'
    },
    'possible_match': {
        # FR-4.12: may be the same house as another listing; not merged.
        'background': '#f8f9fa',
        'color': '#343a40',
        'text': 'POSSIBLE MATCH'
    },
    'watchlist': {
        # Shown beside the change badge on every card of a watched house
        # (FR-5.12). A colour no change badge uses, so it stands out.
        'background': '#d6336c',
        'color': 'white',
        'text': 'WATCHLIST'
    },
    'viewed': {
        # FR-11.8: on every card of a viewed house, with what the viewings
        # found in its tooltip, and under it on a phone.
        'background': '#1864ab',
        'color': 'white',
        'text': 'VIEWED'
    },
    'viewed_deal_breaker': {
        # The same, when a viewing found a deal-breaker.
        'background': '#a61e4d',
        'color': 'white',
        'text': 'VIEWED'
    }
}
