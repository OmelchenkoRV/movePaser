"""Whether a description says the house is sold by auction (FR-3.10)."""
import pytest

from utils.auction_text import says_auction

pytestmark = [pytest.mark.unit]


@pytest.mark.parametrize("text", [
    "Sale by Modern Auction (T&Cs apply)",
    "This property is offered through Modern Method of Auction. Should you view,",
    "The PropertyBeing Sold by Purplebricks Modern AuctionThis deceptively spacious home",
    "For Sale by Auction on the 21st December.",
    "For Sale via auction on 21st December",
    "Key FeaturesLot 147 for saleTo view the property",
    "Subject to an undisclosed Reserve Price",
    "Auctioneer\u2019s Comments",
    "To be sold by\n public auction",
])
def test_an_auction_lot_says_so(text):
    assert says_auction(text)


@pytest.mark.parametrize("text", [
    None, "",
    "The house was sold at auction in 2019 and has been refurbished since",
    "previously sold by auction",
    "Auction House Road is a quiet street near the old auction rooms",
    "see the full particulars on the auctioneers website",
    "For sale by private treaty. Not an auction.",
    "A lot of house for sale",
])
def test_another_sale_does_not(text):
    assert not says_auction(text)
