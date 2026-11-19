"""
Unit tests for the rules in db/watchlist_commands.py that need no
database: the input checks the CLI and the API share. The commands run
against the database in tests/integration/test_watchlist_repository.py
and tests/integration/test_api_watchlist.py.
"""
from datetime import datetime, timedelta

import pytest

from db import watchlist_commands as commands
from db.watchlist_commands import InvalidInput, LONDON

pytestmark = [pytest.mark.unit]

NOW = datetime(2026, 11, 19, 14, 30, tzinfo=LONDON)


@pytest.mark.parametrize("reason, stored", [
    (None, None), ("", None), ("   ", None), ("  Auction 2 Dec \n", "Auction 2 Dec"),
    ("x" * commands.REASON_MAX_LENGTH, "x" * commands.REASON_MAX_LENGTH),
])
def test_a_reason_is_trimmed_and_an_empty_one_keeps_the_stored(reason, stored):
    assert commands.clean_reason(reason) == stored


def test_a_reason_has_a_maximum_length():
    with pytest.raises(InvalidInput):
        commands.clean_reason("x" * (commands.REASON_MAX_LENGTH + 1))


@pytest.mark.parametrize("text", ["1000000d", "99999999999h", "8", "h8", "-1h"])
def test_a_duration_has_at_most_six_digits_and_a_unit(text):
    with pytest.raises(InvalidInput):
        commands.parse_duration(text)


def test_the_longest_duration_still_gives_a_time():
    assert commands.parse_until("999999d", NOW) == NOW + timedelta(days=999999)


def test_until_must_be_in_the_future():
    assert commands.check_until(None, NOW) is None
    assert commands.check_until(NOW + timedelta(minutes=1), NOW) == NOW + timedelta(minutes=1)
    with pytest.raises(InvalidInput):
        commands.check_until(NOW, NOW)


# The commands check their input before they touch the database, so a
# pool that would fail shows the check comes first.

class NoPool:
    def acquire(self, *args, **kwargs):
        raise AssertionError("the database was used")


async def test_add_refuses_a_short_interval_before_the_database():
    with pytest.raises(InvalidInput):
        await commands.add(NoPool(), "123456789", every=timedelta(minutes=59))


async def test_add_refuses_a_long_reason_before_the_database():
    with pytest.raises(InvalidInput):
        await commands.add(NoPool(), "123456789", reason="x" * 501)


async def test_set_interval_refuses_a_short_interval_before_the_database():
    with pytest.raises(InvalidInput):
        await commands.set_interval(NoPool(), "123456789", timedelta(minutes=30))


async def test_set_hot_refuses_a_past_time_before_the_database():
    with pytest.raises(InvalidInput):
        await commands.set_hot(NoPool(), "123456789", datetime(2020, 1, 1, tzinfo=LONDON))


def test_the_cli_uses_the_shared_rules():
    import manage_watchlist as cli
    assert cli.UsageError is InvalidInput
    assert (cli.parse_duration, cli.parse_until, cli.parse_check_every, cli.fmt_interval) == (
        commands.parse_duration, commands.parse_until, commands.parse_check_every, commands.fmt_interval)
