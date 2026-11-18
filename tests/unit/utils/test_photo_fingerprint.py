"""
Unit tests for utils/photo_fingerprint.py: the pHash and white share of a
stored photo (FR-7.1, FR-7.4, FR-7.13).
"""
import pytest
from PIL import ImageDraw

from tests.fixtures.photos import floorplan, jpeg, photo, png
from utils.photo_fingerprint import fingerprint, hash_distance, to_signed

pytestmark = pytest.mark.unit


class TestHash:
    def test_the_same_photo_at_other_sizes_and_qualities_is_within_8_bits(self):
        original = fingerprint(jpeg(photo(1)))
        for copy in (jpeg(photo(1, (320, 240)), 60), jpeg(photo(1, (1024, 768)), 95), png(photo(1))):
            assert hash_distance(original.phash, fingerprint(copy).phash) <= 8

    def test_different_photos_are_far_apart(self):
        hashes = [fingerprint(jpeg(photo(seed))).phash for seed in range(8)]
        distances = [hash_distance(a, b) for i, a in enumerate(hashes) for b in hashes[i + 1:]]
        assert min(distances) > 8

    def test_hash_fits_bigint(self):
        for seed in range(8):
            value = fingerprint(jpeg(photo(seed))).phash
            assert -(1 << 63) <= value < (1 << 63)

    def test_to_signed_and_distance(self):
        assert to_signed((1 << 64) - 1) == -1 and to_signed(5) == 5
        assert hash_distance(-1, 0) == 64 and hash_distance(0b1011, 0b0001) == 2
        assert hash_distance(to_signed(1 << 63), 0) == 1

    def test_not_an_image_raises(self):
        with pytest.raises(Exception):
            fingerprint(b"<html>not an image</html>")


class TestWhiteShare:
    def test_a_photo_has_little_white(self):
        assert fingerprint(jpeg(photo(1))).white_ratio < 0.15

    def test_a_floorplan_is_white_canvas(self):
        assert fingerprint(jpeg(floorplan(1))).white_ratio >= 0.5

    def test_a_transparent_plan_reads_as_white(self):
        assert fingerprint(png(floorplan(1, transparent=True))).white_ratio >= 0.5

    def test_a_bright_room_stays_under_the_threshold(self):
        room = photo(3, bright=True)
        ImageDraw.Draw(room).rectangle([0, 0, 639, 160], fill="white")     # a white wall: a third of the frame
        share = fingerprint(jpeg(room)).white_ratio
        assert 0.2 < share < 0.5
