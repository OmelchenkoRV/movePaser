"""
Unit tests for utils/floorplans.py (FR-7.15): which floorplan entries are
kept, and where a plan is stored.
"""
import pytest

from utils.floorplans import content_type, floorplan_urls, object_key

pytestmark = pytest.mark.unit

PLAN = "https://media.rightmove.co.uk/property-floorplan/4531146e0/94253073/4531146e075107103dee6af661076398.png"
JPEG = "https://media.rightmove.co.uk/property-floorplan/817308281/173702435/81730828121650d3e6b93c3ab25edb83.jpeg"


class TestFloorplanUrls:
    def test_image_entries_in_page_order(self):
        entries = [{"url": PLAN, "caption": "Floorplan", "type": "IMAGE"},
                   {"url": JPEG, "caption": "Picture No. 15", "type": "IMAGE"}]
        assert floorplan_urls(entries) == [PLAN, JPEG]

    def test_an_entry_without_a_type_counts_as_an_image(self):
        assert floorplan_urls([{"url": PLAN}]) == [PLAN]

    @pytest.mark.parametrize("entry", [
        {"url": "https://media.rightmove.co.uk/property-floorplan/1/2/plan.pdf", "type": "PDF"},
        {"url": None, "type": "IMAGE"},
        {"url": "/relative/plan.png", "type": "IMAGE"},
        {"type": "IMAGE"},
        "https://media.rightmove.co.uk/plan.png",
        None,
    ])
    def test_others_are_skipped(self, entry):
        assert floorplan_urls([entry]) == []

    def test_repeats_and_no_list(self):
        assert floorplan_urls([{"url": PLAN}, {"url": PLAN}]) == [PLAN]
        assert floorplan_urls(None) == [] == floorplan_urls([])


class TestObjectKey:
    def test_named_by_the_file_apart_from_the_photos(self):
        assert object_key("94253073", PLAN, 0) == "floorplans/94253073/4531146e075107103dee6af661076398.png"
        assert object_key("173702435", JPEG + "?x=1", 3) == \
            "floorplans/173702435/81730828121650d3e6b93c3ab25edb83.jpeg"

    @pytest.mark.parametrize("url", [
        "https://media.rightmove.co.uk/property-floorplan/",
        "https://media.rightmove.co.uk/plan",
        "https://media.rightmove.co.uk/../evil.png/",
        "https://media.rightmove.co.uk/a%2Fb.png",
    ])
    def test_without_a_usable_file_name_the_index(self, url):
        assert object_key("1", url, 2) == "floorplans/1/2.jpg"

    @pytest.mark.parametrize("key, expected", [
        ("floorplans/1/a.png", "image/png"), ("floorplans/1/a.jpeg", "image/jpeg"),
        ("floorplans/1/a.JPG", "image/jpeg"), ("floorplans/1/a.gif", "image/gif"),
    ])
    def test_content_type(self, key, expected):
        assert content_type(key) == expected
