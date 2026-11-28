"""
Unit tests for the pure rules of db/photo_matching.py: matching photo
pairs, the photos left out, and the wider candidate rule (FR-7.3, FR-7.4,
FR-7.7, FR-7.13).
"""
import pytest

from db.photo_matching import (
    LOW_SHARE, NEAR, WIDE, PhotoMatch, PhotoSettings, box_degrees, closest_misses, distance_band, held_back,
    tier2_reach,
    metres_apart, photo_pairs, usable_photos, wide_candidate,
)
from db.repositories.photos import gallery_size, share_text

pytestmark = pytest.mark.unit


def ph(key, phash, white=0.05):
    return {"image_key": key, "phash": phash, "white_ratio": white}


class TestPairs:
    def test_within_8_bits(self):
        pairs = photo_pairs([ph("a0", 0b0), ph("a1", 0xFF00)], [ph("b0", 0xFF), ph("b1", 0xFF03)], 8)
        assert pairs == [("a1", "b1", 2), ("a0", "b0", 8)]

    def test_nine_bits_is_not_a_pair(self):
        assert photo_pairs([ph("a", 0)], [ph("b", 0x1FF)], 8) == []

    def test_each_photo_in_one_pair_only(self):
        # Two near-identical photos on one side match one photo once.
        pairs = photo_pairs([ph("a0", 0), ph("a1", 1)], [ph("b0", 0)], 8)
        assert pairs == [("a0", "b0", 0)]

    def test_signed_hashes_compare_as_bits(self):
        assert photo_pairs([ph("a", -1)], [ph("b", -2)], 8) == [("a", "b", 1)]


class TestLeftOut:
    def test_white_canvas_and_frequent_hashes(self):
        settings = PhotoSettings()
        usable = usable_photos([ph("plan", 1, 0.80), ph("logo", 2), ph("room", 3, 0.49)], {2}, settings)
        assert [p["image_key"] for p in usable.photos] == ["room"]
        assert (usable.white_canvas, usable.frequent) == (1, 1)

    def test_the_threshold_is_a_setting(self):
        usable = usable_photos([ph("room", 3, 0.49)], set(), PhotoSettings(white_canvas=0.4))
        assert usable.white_canvas == 1


class TestWideCandidates:
    BASE = dict(address_id=1, building="12 Heron Way", latitude=51.4500, longitude=-1.0200)

    def test_same_address(self):
        assert wide_candidate(self.BASE, dict(address_id=1, building=None, latitude=None, longitude=None), 200)

    @pytest.mark.parametrize("metres, expected", [(60, True), (190, True), (250, False)])
    def test_same_street_within_200_m(self, metres, expected):
        other = dict(address_id=2, building="Heron Way", latitude=51.4500 + metres / 111_320,
                     longitude=-1.0200)
        assert wide_candidate(self.BASE, other, 200) is expected

    def test_another_street_is_not(self):
        other = dict(address_id=2, building="Kestrel Way", latitude=51.4501, longitude=-1.0200)
        assert not wide_candidate(self.BASE, other, 200)

    def test_no_pins_is_not(self):
        other = dict(address_id=2, building="Heron Way", latitude=None, longitude=None)
        assert not wide_candidate(self.BASE, other, 200)

    def test_metres_east_west(self):
        other = dict(latitude=51.45, longitude=-1.02 + 0.001)
        assert 68 < metres_apart(self.BASE, other) < 72          # 0.001° of longitude at 51.45°

    def test_box_covers_the_distance(self):
        lat_deg, lon_deg = box_degrees(51.45, 200)
        assert lat_deg * 111_320 > 200 and lon_deg * 111_320 * 0.62 > 200


class TestShare:
    """FR-7.4: the matching pairs as a share of the smaller gallery's
    usable photos."""

    def test_share_of_the_smaller_side(self):
        match = PhotoMatch("1", "2", [("a", "b", 0)] * 4, "MATCH", compared=8)
        assert match.share == 0.5
        assert share_text(4, 8) == "4 of 8 photos match (50%)"

    def test_without_the_number_compared(self):
        assert share_text(4, None) == "4 matching photos"
        assert share_text(1, 0) == "1 matching photo"

    def test_closest_photo_for_each_unmatched_one(self):
        a = [ph("a0", 0), ph("a1", 0xFFFF), ph("a2", 0xF)]
        b = [ph("b0", 0), ph("b1", 0xFF00)]
        pairs = photo_pairs(a, b, 4)
        assert pairs == [("a0", "b0", 0)]
        assert closest_misses(a, b, pairs) == [("a2", "b0", 4), ("a1", "b1", 8)]

    def test_no_photos_on_the_other_side(self):
        assert closest_misses([ph("a0", 0)], [], []) == [("a0", None, 64)]


class TestDistanceBand:
    BASE = dict(address_id=1, latitude=51.4500, longitude=-1.0200)

    def test_same_address_is_near(self):
        assert distance_band(self.BASE, dict(address_id=1, latitude=None, longitude=None)) == NEAR

    @pytest.mark.parametrize("metres, band", [(20, NEAR), (40, WIDE), (150, WIDE)])
    def test_the_fr43_box(self, metres, band):
        other = dict(address_id=2, latitude=51.4500 + metres / 111_320, longitude=-1.0200)
        assert distance_band(self.BASE, other) == band

    def test_no_pins_is_wide(self):
        assert distance_band(self.BASE, dict(address_id=2, latitude=None, longitude=None)) == WIDE


class TestTier2Reach:
    """FR-7.11: tier 2 stores a pair only where the location rule proposes
    one."""
    BASE = dict(address_id=1, latitude=51.4500, longitude=-1.0200, bedrooms="3", property_type_id=1,
                building="Heron Way", agent_id=1, status=None)

    def other(self, metres=20, **kw):
        return {**self.BASE, "address_id": 2, "agent_id": 2, "latitude": 51.4500 + metres / 111_320, **kw}

    @pytest.mark.parametrize("kw, reach", [
        (dict(), True),
        (dict(metres=40), False),                           # the wide band: tier 1 alone reaches there
        (dict(building="Kestrel Way"), False),
        (dict(bedrooms="4"), False),
        (dict(agent_id=1), False),                          # one agent has both live (FR-4.4)
        (dict(building="14 Heron Way"), True),
    ])
    def test_reach(self, kw, reach):
        assert tier2_reach(self.BASE, self.other(**kw)) is reach

    def test_the_house_numbers_differ(self):
        assert not tier2_reach({**self.BASE, "building": "12 Heron Way"}, self.other(building="14 Heron Way"))

    def test_one_address(self):
        assert tier2_reach(self.BASE, {**self.BASE, "agent_id": 2, "latitude": None, "longitude": None})


class TestGallerySize:
    """FR-7.1: the gallery size the last image task saw, to fetch the
    photos again when the gallery grows."""

    def test_photos_tried(self):
        assert gallery_size({"keys": ["k0", "k1"], "count": 2, "attempted": 3}) == 3

    def test_older_values_count_the_photos_stored(self):
        assert gallery_size('{"keys": ["k0", "k1"], "count": 2}') == 2
        assert gallery_size(["k0"]) == 1


class TestHeldBack:
    """FR-7.6: below the share, a photo match goes to review, until tier 2
    checks the rooms (FR-7.20)."""
    S = PhotoSettings()

    def test_the_default_share_is_half(self):
        assert self.S.merge_min_share == 0.5

    @pytest.mark.parametrize("pairs, compared, reason", [
        (2, 19, LOW_SHARE),         # two neighbours sharing two aerial shots: 11%
        (4, 9, LOW_SHARE),          # 44%
        (2, 4, None),               # exactly half merges
        (10, 12, None),             # a relist reusing its gallery
        (2, 2, None),
        (2, 0, LOW_SHARE),          # nothing compared: never merge on that
    ])
    def test_the_share_decides(self, pairs, compared, reason):
        assert held_back(None, pairs, compared, self.S) == reason

    @pytest.mark.parametrize("block", ["same_agent", "different_house_numbers"])
    def test_a_block_keeps_its_own_reason(self, block):
        assert held_back(block, 10, 12, self.S) == block
        assert held_back(block, 2, 19, self.S) == block

    def test_the_share_is_a_setting(self):
        assert held_back(None, 2, 19, PhotoSettings(merge_min_share=0.1)) is None
        assert held_back(None, 10, 12, PhotoSettings(merge_min_share=0.9)) == LOW_SHARE
