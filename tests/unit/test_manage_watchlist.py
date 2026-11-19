"""
Unit tests for the input parsing and formatting in manage_watchlist.py.
The commands run against a database in
tests/integration/test_watchlist_repository.py.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from manage_watchlist import (
    UsageError, build_parser, fmt_interval, parse_check_every, parse_duration,
    parse_listing_id, parse_until,
)

pytestmark = [pytest.mark.unit]

LONDON = ZoneInfo("Europe/London")
NOW = datetime(2026, 11, 18, 14, 30, tzinfo=LONDON)


@pytest.mark.parametrize("text, expected", [
    ("123456789", "123456789"),
    (" 123456789 ", "123456789"),
    ("https://www.rightmove.co.uk/properties/123456789", "123456789"),
    ("https://www.rightmove.co.uk/properties/123456789#/?channel=RES_BUY", "123456789"),
])
def test_parse_listing_id(text, expected):
    assert parse_listing_id(text) == expected


@pytest.mark.parametrize("text", ["abc", "9543-9672", "https://example.com/x/1", ""])
def test_parse_listing_id_rejects(text):
    with pytest.raises(UsageError):
        parse_listing_id(text)


@pytest.mark.parametrize("text, expected", [
    ("30m", timedelta(minutes=30)),
    ("8h", timedelta(hours=8)),
    ("8 hours", timedelta(hours=8)),
    ("2d", timedelta(days=2)),
    ("1 day", timedelta(days=1)),
])
def test_parse_duration(text, expected):
    assert parse_duration(text) == expected


def test_check_every_must_be_at_least_an_hour():
    assert parse_check_every(None) is None
    assert parse_check_every("1h") == timedelta(hours=1)
    with pytest.raises(UsageError):
        parse_check_every("45m")
    with pytest.raises(UsageError):
        parse_check_every("often")


def test_parse_until_date_means_start_of_day_in_london():
    assert parse_until("2026-12-03", NOW) == datetime(2026, 12, 3, 0, 0, tzinfo=LONDON)


def test_parse_until_date_and_time():
    assert parse_until("2026-12-02T18:00", NOW) == datetime(2026, 12, 2, 18, 0, tzinfo=LONDON)


def test_parse_until_relative():
    assert parse_until("48h", NOW) == NOW + timedelta(hours=48)


@pytest.mark.parametrize("text", ["off", "OFF", "none"])
def test_parse_until_off(text):
    assert parse_until(text, NOW) is None


@pytest.mark.parametrize("text", ["2026-11-01", "yesterday"])
def test_parse_until_rejects_past_and_nonsense(text):
    with pytest.raises(UsageError):
        parse_until(text, NOW)


@pytest.mark.parametrize("every, text", [
    (timedelta(hours=8), "8h"), (timedelta(days=1), "1d"), (timedelta(minutes=90), "90m"), (None, "-"),
])
def test_fmt_interval(every, text):
    assert fmt_interval(every) == text


def test_parser_commands():
    parser = build_parser()
    args = parser.parse_args(["add", "123456789", "--reason", "Auction", "--every", "4h"])
    assert (args.command, args.listing_id, args.reason, args.every) == ("add", "123456789", "Auction", "4h")
    assert parser.parse_args(["list", "--all"]).all is True
    assert parser.parse_args(["hot", "123456789", "off"]).until == "off"
    with pytest.raises(SystemExit):
        parser.parse_args(["delete", "123456789"])


def test_manage_dwellings_parser():
    import manage_dwellings
    parser = manage_dwellings.build_parser()
    args = parser.parse_args(["set", "94253073", "--number", "14", "--source", "viewing"])
    assert (args.command, args.number, args.source) == ("set", "14", "VIEWING")
    args = parser.parse_args(["confirm", "1", "2", "--force"])
    assert (args.listing_id, args.other_listing_id, args.force) == ("1", "2", True)
    assert parser.parse_args(["possible"]).command == "possible"
    with pytest.raises(SystemExit):
        parser.parse_args(["set", "1", "--number", "14", "--source", "RUMOUR"])


def test_manage_dwellings_verdict_parser():
    import manage_dwellings
    parser = manage_dwellings.build_parser()
    args = parser.parse_args(["verdict", "94253073", "reject", "--reason", "next to the railway"])
    assert (args.command, args.verdict, args.reason, args.clear) == ("verdict", "REJECT", "next to the railway", False)
    args = parser.parse_args(["verdict", "94253073"])
    assert (args.verdict, args.clear) == (None, False)
    assert parser.parse_args(["verdict", "1", "--clear"]).clear is True
    with pytest.raises(SystemExit):
        parser.parse_args(["verdict", "1", "LOVE"])


@pytest.mark.asyncio
async def test_manage_dwellings_clear_takes_no_verdict(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    import manage_dwellings
    pool = MagicMock(close=AsyncMock())
    monkeypatch.setattr(manage_dwellings.asyncpg, "create_pool", AsyncMock(return_value=pool))
    args = manage_dwellings.build_parser().parse_args(["verdict", "1", "REJECT", "--clear"])
    with pytest.raises(manage_dwellings.UsageError, match="--clear"):
        await manage_dwellings.run(args)
    pool.close.assert_awaited_once()


def test_manage_photos_parser():
    import manage_photos
    parser = manage_photos.build_parser()
    args = parser.parse_args(["backfill", "--listing", "1", "--listing", "2", "--limit", "5"])
    assert (args.command, args.listing, args.all, args.limit) == ("backfill", ["1", "2"], False, 5)
    args = parser.parse_args(["whitest", "--top", "10", "--save", "/tmp/x"])
    assert (args.top, args.save) == (10, "/tmp/x")
    assert parser.parse_args(["compare", "1", "2"]).other_listing_id == "2"
    assert parser.parse_args(["match", "--apply"]).apply is True
    assert parser.parse_args(["report"]).command == "report"


class _Listed:
    def __init__(self, name, modified, is_dir=False):
        self.object_name, self.last_modified, self.is_dir = name, modified, is_dir


def test_manage_photos_lists_every_image_object_per_listing():
    """FR-7.1: the backfill counts every object under a listing's folder,
    also those of an earlier, larger gallery."""
    from datetime import timezone
    from unittest.mock import MagicMock
    import manage_photos
    when = datetime(2026, 11, 1, tzinfo=timezone.utc)
    client = MagicMock()
    client.list_objects.return_value = [
        _Listed("properties/1/0.jpg", when), _Listed("properties/1/21.png", when),
        _Listed("properties/2/0.JPEG", when), _Listed("properties/2/notes.txt", when),
        _Listed("properties/3/", when, is_dir=True), _Listed("other/1/0.jpg", when),
    ]
    found = manage_photos.stored_objects(client, "bucket", None)
    assert found == {"1": {"properties/1/0.jpg": when, "properties/1/21.png": when},
                     "2": {"properties/2/0.JPEG": when}}
    client.list_objects.assert_called_once_with("bucket", prefix="properties/", recursive=True)

    client.list_objects.reset_mock()
    manage_photos.stored_objects(client, "bucket", ["1", "2"])
    assert [c.kwargs["prefix"] for c in client.list_objects.call_args_list] == ["properties/1/", "properties/2/"]


def test_manage_photos_plans_new_rewritten_and_gone_objects():
    from datetime import timezone
    import manage_photos
    t = datetime(2026, 11, 1, tzinfo=timezone.utc)
    objects = {"1": {"properties/1/0.jpg": t, "properties/1/1.jpg": t + timedelta(days=2),
                     "properties/1/2.jpg": t}}
    hashed = {"1": {"properties/1/0.jpg": t + timedelta(hours=1),       # hashed after it was written
                    "properties/1/1.jpg": t + timedelta(days=1),         # rewritten since
                    "properties/1/9.jpg": t},                            # no longer in MinIO
              "2": {"properties/2/0.jpg": t}}                            # whole folder gone
    todo, gone = manage_photos.plan_backfill(objects, hashed, everything=False)
    assert todo == {"1": ["properties/1/1.jpg", "properties/1/2.jpg"]}
    assert gone == {"1": ["properties/1/9.jpg"], "2": ["properties/2/0.jpg"]}

    todo, _ = manage_photos.plan_backfill(objects, hashed, everything=True)
    assert todo == {"1": ["properties/1/0.jpg", "properties/1/1.jpg", "properties/1/2.jpg"]}
