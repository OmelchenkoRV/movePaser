"""
A house's type written by hand for manage_sold_prices.py type (FR-12.4,
Alembic 053): a letter or words, and a list of Rightmove URLs or listing
IDs with their types, as noted from the photos.
"""
import pytest

from manage_sold_prices import house_type_of, house_types_in

pytestmark = [pytest.mark.unit]


@pytest.mark.parametrize("text, kind", [
    ("T", "T"), ("s", "S"), (" D ", "D"), ("F", "F"),
    ("T (End of Terrace)", "T"), ("T (closer to Cottage)", "T"),
    ("Link Detached", "D"), ("Semi-detached", "S"), ("end of terrace", "T"), ("Townhouse", "T"),
    ("Maisonette", "F"), ("O", "O"), ("Other", "O"), ("other (former pub)", "O"),
    ("Bungalow", None), ("Park Home (Bungalow)", None), ("removed by agent", None),
    ("former public house - HMO", None), ("", None),
])
def test_a_type_as_someone_writes_it(text, kind):
    assert house_type_of(text) == kind


def test_a_list_of_urls_and_types_noted_from_the_photos():
    pairs, skipped = house_types_in([
        "https://www.rightmove.co.uk/properties/171107945#/?channel=RES_BUY, T",
        "https://www.rightmove.co.uk/properties/164062022#/?channel=RES_BUY, Link Detached",
        "https://www.rightmove.co.uk/properties/172239332, removed by agent",       # none of D, S, T, F: other
        "95552259,T (End of Terrace)",
        "",
        "https://www.rightmove.co.uk/properties/87481110#/?channel=RES_BUY, Bungalow",
        "https://www.rightmove.co.uk/properties/88684914#/?channel=RES_BUY, Park Home (Bungalow)",
        "https://www.rightmove.co.uk/properties/171107945#/?channel=RES_BUY, S",      # named again: the last wins
        "no listing here, T",
        "https://www.rightmove.co.uk/properties/90716658#/?channel=RES_BUY,",         # no type written
    ])
    assert pairs == [("171107945", "S"), ("164062022", "D"), ("172239332", "O"), ("95552259", "T"),
                     ("87481110", "O"), ("88684914", "O")]
    assert skipped == ["no listing here, T", "https://www.rightmove.co.uk/properties/90716658#/?channel=RES_BUY,"]
