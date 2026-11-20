"""
Unit tests for utils/description_flags.py: the flag phrases of FR-3.5 and
the phrase a badge or push names (FR-3.6).
"""
import pytest

from utils.description_flags import (
    DEFAULT_FLAGS, FLAG_PHRASES, FlagPhrases, description_flags, flags_appeared, flags_changed, flags_gone,
)

pytestmark = pytest.mark.unit


class TestDescriptionFlags:
    def test_the_phrases_are_the_five_of_fr_3_5(self):
        assert FLAG_PHRASES == ("sold at auction", "auction", "reserve", "withdrawn", "no onward chain")

    @pytest.mark.parametrize("text, flags", [
        ("A lovely house. NO ONWARD CHAIN!", {"no onward chain"}),
        ("To be Sold at  Auction on 2 December", {"sold at auction", "auction"}),
        ("Auction guide £230,000, reserve price above", {"auction", "reserve"}),
        ("This property has been withdrawn", {"withdrawn"}),
        ("Reserved parking space; auctioneer's office nearby", set()),
        ("No onward-chain", set()),
        ("", set()),
        (None, set()),
    ])
    def test_whole_words_in_any_case_and_spacing(self, text, flags):
        assert description_flags(text) == flags


class TestChanges:
    def test_appeared_names_the_most_specific_phrase(self):
        assert flags_appeared("A house.", "A house. To be sold at auction.") == ["sold at auction"]

    def test_appeared_keeps_a_phrase_that_is_new_on_its_own(self):
        assert flags_appeared("For auction.", "Sold at auction. No onward chain.") == [
            "sold at auction", "no onward chain"]

    def test_gone(self):
        assert flags_gone("No onward chain. Auction.", "Auction.") == ["no onward chain"]

    def test_other_edits_are_no_change(self):
        assert not flags_changed("A house with a garden. Auction.", "A big house with a big garden. auction")

    def test_a_new_phrase_is_a_change(self):
        assert flags_changed("A house.", "A house. Sold at auction.")

    @pytest.mark.parametrize("previous, current", [(None, "Auction."), ("Auction.", None), (None, None)])
    def test_unknown_on_either_side_is_no_change(self, previous, current):
        assert not flags_changed(previous, current)


class TestOtherPhrases:
    """FR-10.4: the phrases are a setting; a run passes its own."""
    FLAGS = FlagPhrases.parse(["Chain-Free", "buyer's premium", "auction"])

    def test_the_phrases_are_normalised_in_order(self):
        assert self.FLAGS.phrases == ("chain-free", "buyer's premium", "auction")

    def test_they_replace_the_default_ones(self):
        text = "A chain-free sale. Buyer's  Premium applies. No onward chain."
        assert description_flags(text, self.FLAGS) == {"chain-free", "buyer's premium"}
        assert flags_appeared("A house.", text, self.FLAGS) == ["chain-free", "buyer's premium"]
        assert flags_gone(text, "A house.", self.FLAGS) == ["chain-free", "buyer's premium"]

    def test_a_phrase_left_out_is_no_change(self):
        assert flags_changed("A house.", "A house. No onward chain.")
        assert not flags_changed("A house.", "A house. No onward chain.", self.FLAGS)

    def test_no_phrases_turn_them_off(self):
        off = FlagPhrases.parse([])
        assert not flags_changed("A house.", "Sold at auction.", off)
        assert flags_appeared("A house.", "Sold at auction.", off) == []

    def test_equal_by_their_phrases(self):
        assert FlagPhrases.parse(list(FLAG_PHRASES)) == DEFAULT_FLAGS
        assert self.FLAGS != DEFAULT_FLAGS
