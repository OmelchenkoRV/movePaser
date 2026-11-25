"""
The cross-cutting settings (db/app_settings.py, FR-10.4): one rule per
key, the defaults in the code, and a stored value checked when it is
read, so a value the rules refuse is ignored with a warning.
"""
import logging
import math
from dataclasses import fields

import pytest

from db import app_settings as settings
from db.app_settings import SETTINGS, AppSettings, as_json, parse, resolve
from db.photo_matching import PhotoSettings
from db.repositories.floorplans import MIN_OVERLAY
from db.repositories.matches import LATITUDE_TOLERANCE, LONGITUDE_TOLERANCE
from db.repositories.photos import WHITE_CANVAS_SHARE
from utils.description_flags import FLAG_PHRASES, FlagPhrases

pytestmark = [pytest.mark.unit]


def test_every_field_has_one_setting():
    assert sorted(s.field for s in SETTINGS.values()) == sorted(f.name for f in fields(AppSettings))
    assert all(key == s.key for key, s in SETTINGS.items())


def test_the_defaults_are_the_code_s():
    assert SETTINGS["photo.white_canvas_share"].default == WHITE_CANVAS_SHARE == 0.50
    assert SETTINGS["location.latitude_tolerance"].default == LATITUDE_TOLERANCE
    assert SETTINGS["location.longitude_tolerance"].default == LONGITUDE_TOLERANCE
    assert SETTINGS["flags.phrases"].default == FlagPhrases(FLAG_PHRASES)
    assert SETTINGS["push.look_back_days"].default == 7
    assert SETTINGS["floorplan.min_overlay"].default == MIN_OVERLAY == 0.5
    assert PhotoSettings.from_app(AppSettings()) == PhotoSettings()


@pytest.mark.parametrize("key", SETTINGS)
def test_each_default_passes_its_own_rule(key):
    setting = SETTINGS[key]
    assert setting.check(as_json(setting.default)) == as_json(setting.default)


@pytest.mark.parametrize("key, value, stored", [
    ("photo.white_canvas_share", 0.6, 0.6),
    ("photo.white_canvas_share", 1, 1),
    ("photo.max_hash_distance", 10, 10),
    ("photo.max_hash_distance", 10.0, 10),              # a whole number, however written
    ("photo.max_hash_distance", 0, 0),
    ("photo.min_pairs", 3, 3),
    ("photo.frequent_hash_dwellings", 8, 8),
    ("photo.wide_candidate_metres", 150, 150),
    ("photo.wide_candidate_metres", 150.5, 150.5),
    ("location.latitude_tolerance", 0.0004, 0.0004),
    ("location.longitude_tolerance", 0.0006, 0.0006),
    ("push.look_back_days", 10, 10),
    ("floorplan.min_overlay", 0.7, 0.7),
    ("floorplan.min_overlay", 1, 1),
    ("flags.phrases", [" Sold  At Auction ", "Chain-Free", "buyer's premium"],
     ["sold at auction", "chain-free", "buyer's premium"]),
    ("flags.phrases", [], []),                           # turns the phrases off
])
def test_a_value_the_rule_takes_is_stored_as_it_reads_it(key, value, stored):
    assert parse(key, value) == stored


@pytest.mark.parametrize("key, value, error", [
    ("photo.white_canvas_share", 5, "more than 0 and at most 1"),        # AC-38
    ("photo.white_canvas_share", 0, "more than 0 and at most 1"),
    ("photo.white_canvas_share", -0.1, "more than 0 and at most 1"),
    ("photo.white_canvas_share", "0.6", "a number"),
    ("photo.white_canvas_share", True, "a number"),
    ("photo.white_canvas_share", None, "a number"),
    ("photo.white_canvas_share", math.nan, "finite"),
    ("photo.max_hash_distance", 8.5, "whole number"),
    ("photo.max_hash_distance", 17, "from 0 to 16"),
    ("photo.min_pairs", 0, "from 1 to 10"),
    ("photo.frequent_hash_dwellings", 1, "from 2 to 100"),
    ("photo.wide_candidate_metres", 0, "more than 0"),
    ("location.latitude_tolerance", 0.01, "at most 0.005"),
    ("location.longitude_tolerance", 0, "more than 0"),
    ("push.look_back_days", 0, "from 1 to 30"),
    ("push.look_back_days", 31, "from 1 to 30"),
    ("floorplan.min_overlay", 0, "more than 0 and at most 1"),
    ("floorplan.min_overlay", 1.2, "more than 0 and at most 1"),
    ("flags.phrases", "auction", "a list"),
    ("flags.phrases", ["auction", "Auction"], "twice"),
    ("flags.phrases", ["auction!"], "not a phrase"),
    ("flags.phrases", [""], "not a phrase"),
    ("flags.phrases", ["x" * 41], "not a phrase"),
    ("flags.phrases", [3], "text"),
    ("flags.phrases", [f"p{n}" for n in range(21)], "at most 20"),
])
def test_a_value_the_rule_refuses(key, value, error):
    with pytest.raises(ValueError, match=error):
        parse(key, value)


def test_an_unknown_key_is_not_a_setting():
    with pytest.raises(KeyError):
        parse("photo.nothing", 1)


def test_no_row_means_the_default_and_no_warning(caplog):
    with caplog.at_level(logging.WARNING, logger=settings.__name__):
        values, resolved = resolve({})
    assert values == AppSettings()
    assert all(r.stored is None and r.problem is None for r in resolved.values())
    assert caplog.records == []


def test_a_stored_value_is_used():
    values, resolved = resolve({"photo.white_canvas_share": 0.6, "flags.phrases": ["chain-free"]})
    assert values.white_canvas_share == 0.6
    assert values.flag_phrases.of("A chain-free sale") == {"chain-free"}
    assert (resolved["photo.white_canvas_share"].stored, resolved["photo.white_canvas_share"].problem) == (0.6, None)


def test_a_value_the_rules_refuse_is_ignored_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING, logger=settings.__name__):
        values, resolved = resolve({"photo.white_canvas_share": 5, "photo.min_pairs": 3})
    assert values.white_canvas_share == 0.50 and values.min_photo_pairs == 3
    assert resolved["photo.white_canvas_share"].stored == 5
    assert "the default applies" in resolved["photo.white_canvas_share"].problem
    [record] = caplog.records
    assert (record.setting, record.value) == ("photo.white_canvas_share", 5)


def test_an_unknown_key_in_the_table_is_ignored_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING, logger=settings.__name__):
        values, _ = resolve({"photo.retired_setting": 1})
    assert values == AppSettings()
    assert [r.setting for r in caplog.records] == ["photo.retired_setting"]
