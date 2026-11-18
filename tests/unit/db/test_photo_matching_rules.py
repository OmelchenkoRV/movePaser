"""
Unit tests for the pure rules of db/photo_matching.py: matching photo
pairs, the photos left out, and the wider candidate rule (FR-7.3, FR-7.4,
FR-7.7, FR-7.13).
"""
import pytest

from db.photo_matching import (
    PhotoSettings, box_degrees, metres_apart, photo_pairs, usable_photos, wide_candidate,
)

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
