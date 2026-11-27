"""
Tier 2 comparison against the test database (FR-7.9, FR-7.10): cosine
similarity by pgvector, the photos that take part, manage_photos.py
compare and embed-report.

The vectors are set by hand, so each pair of photos has a known cosine:
mix(i, j, c) lies at c to the unit vector of dimension i. The photos are
synthetic and hashed for real, as tier 1 compares them.
"""
import math

import pytest

import manage_photos as cli
from db.embedding_matching import candidate_pairs, compare_embeddings, compare_pairs
from db.repositories.app_settings import load_app_settings
from db.repositories.dwellings import DwellingRepository
from db.repositories.embeddings import marked_apart, record, same_house_pairs, similarities
from db.repositories.matches import MatchRepository
from tests.fixtures.photos import floorplan, jpeg, photo
from tests.integration.test_photo_matching import (  # noqa: F401  (pool is a fixture)
    IDS, _photos, _scraped, pool,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db, pytest.mark.asyncio]

MODEL = "dinov2_vits14"


@pytest.fixture
async def db(pool):  # noqa: F811
    yield pool
    await pool.execute("DELETE FROM listing_image_embeddings WHERE listing_id = ANY($1::text[])", IDS)


def unit(i: int):
    v = [0.0] * 384
    v[i] = 1.0
    return v


def mix(i: int, j: int, cosine: float):
    """A unit vector at `cosine` to unit(i), the rest along unit(j)."""
    v = [0.0] * 384
    v[i], v[j] = cosine, math.sqrt(1 - cosine * cosine)
    return v


async def _vectors(pool, listing_id, vectors):
    async with pool.acquire() as conn:
        await record(conn, listing_id, MODEL,
                     [(f"properties/{listing_id}/{index}.jpg", v) for index, v in enumerate(vectors)])


def photos(*seeds):
    return [photo(*s) if isinstance(s, tuple) else photo(s) for s in seeds]


async def _house(pool, listing_id, branch, images, vectors, **where):
    """A listing scraped live, its photos hashed and the first
    len(vectors) of them embedded."""
    await _scraped(pool, listing_id, branch, **where)
    await _photos(pool, listing_id, [jpeg(image) for image in images])
    await _vectors(pool, listing_id, vectors)


async def _relisted(pool):
    """One house relisted 40 m up the street: one photo comes back at
    another size, two were taken again (cosine 0.92 and 0.86), one shows
    something else."""
    first, again = IDS[0], IDS[1]
    await _house(pool, first, "ITEST-P-ROMANS", photos(1, 2, 3, 4), [unit(0), unit(1), unit(2), unit(3)])
    await _house(pool, again, "ITEST-P-DAVIS", photos((1, (480, 360)), 12, 13, 14),
                 [unit(0), mix(1, 101, 0.92), mix(2, 102, 0.86), unit(50)], metres_north=40)
    return first, again


# ---------------------------------------------------------------------------
# FR-7.9: cosine similarity, and the photos that take part
# ---------------------------------------------------------------------------


async def test_fr79_pgvector_gives_the_cosine_of_each_pair_of_photos(db):
    first, again = await _relisted(db)
    async with db.acquire() as conn:
        found = {(a.rsplit("/", 1)[1], b.rsplit("/", 1)[1]): v
                 for a, b, v in (await similarities(conn, first, [again], MODEL))[again]}
    assert len(found) == 16
    assert found[("0.jpg", "0.jpg")] == pytest.approx(1.0, abs=1e-5)
    assert found[("1.jpg", "1.jpg")] == pytest.approx(0.92, abs=1e-5)
    assert found[("2.jpg", "2.jpg")] == pytest.approx(0.86, abs=1e-5)
    assert found[("0.jpg", "1.jpg")] == pytest.approx(0.0, abs=1e-5)


async def test_fr710_a_pair_of_listings_scores_its_second_photo_pair(db):
    first, again = await _relisted(db)
    c = (await compare_embeddings(db, first, [again]))[again]

    assert [round(v, 2) for _, _, v in c.pairs] == [1.0, 0.92, 0.86, 0.0]
    assert c.score == pytest.approx(0.92, abs=1e-5)
    assert [(a, b) for a, b, _ in c.tier1] == [(f"properties/{first}/0.jpg", f"properties/{again}/0.jpg")]
    assert c.fresh_score == pytest.approx(0.86, abs=1e-5)       # the photo tier 1 paired is left out
    assert (c.photos, c.tier1_compared) == ((4, 4), 4)
    assert await MatchRepository(db).for_listings(IDS[:2]) == []          # nothing is stored


async def test_white_canvas_and_photos_without_a_vector_take_no_part(db):
    first, again = IDS[0], IDS[1]
    # A floorplan in each gallery, embedded alike: white canvas, left out (FR-7.13).
    await _house(db, first, "ITEST-P-ROMANS", photos(1, 2) + [floorplan(5)], [unit(0), unit(1), unit(7)])
    await _house(db, again, "ITEST-P-DAVIS", photos(11, 12) + [floorplan(5)] + photos(14), [unit(0), unit(1), unit(7)],
                 metres_north=40)                                         # its fourth photo has no vector
    c = (await compare_embeddings(db, first, [again]))[again]
    assert c.photos == (2, 2)
    assert [round(v, 2) for _, _, v in c.pairs] == [1.0, 1.0]


async def test_a_listing_without_vectors_is_not_compared(db):
    first, again = IDS[0], IDS[1]
    await _house(db, first, "ITEST-P-ROMANS", photos(1, 2), [unit(0), unit(1)])
    await _scraped(db, again, "ITEST-P-DAVIS", metres_north=40)
    await _photos(db, again, [jpeg(photo(1))])
    assert await compare_embeddings(db, first, [again]) == {}
    assert await compare_pairs(db, [(again, first)]) == {}


# ---------------------------------------------------------------------------
# The labelled pairs, and manage_photos.py
# ---------------------------------------------------------------------------


async def _labelled(pool):
    """One house in two listings that tier 1 is short on, a relisting of
    it not labelled, and two neighbours whose house numbers differ, with
    photos as alike as 0.77."""
    one, same_house, relisted, number_12, number_14 = IDS[:5]
    await _house(pool, one, "ITEST-P-ROMANS", photos(1, 2, 3), [unit(0), unit(1), unit(2)])
    await _house(pool, same_house, "ITEST-P-DAVIS", photos((1, (480, 360)), 12, 13),
                 [unit(0), mix(1, 101, 0.92), mix(2, 102, 0.88)], metres_north=5)
    await _house(pool, relisted, "ITEST-P-DAVIS", photos(21, 22, 23), [unit(10), unit(11), unit(12)],
                 metres_north=40)
    await _house(pool, number_12, "ITEST-P-ROMANS", photos(31, 32), [unit(20), unit(21)],
                 building="12 Itest Heron Way", metres_north=300)
    await _house(pool, number_14, "ITEST-P-DAVIS", photos(41, 42), [mix(20, 120, 0.81), mix(21, 121, 0.77)],
                 building="14 Itest Heron Way", metres_north=306)
    await DwellingRepository(pool).merge_listings(one, same_house)
    return one, same_house, relisted, number_12, number_14


async def test_the_labelled_pairs_are_found(db):
    one, same_house, relisted, number_12, number_14 = await _labelled(db)
    async with db.acquire() as conn:
        assert await same_house_pairs(conn, MODEL) == [(one, same_house)]
        assert await marked_apart(conn, MODEL) == {}
    found = await candidate_pairs(db, IDS[:5], await load_app_settings(db))
    assert found == {(one, relisted): None, (same_house, relisted): "same_agent",       # both live, one agent
                     (number_12, number_14): "different_house_numbers"}


async def test_embed_report_counts_the_labelled_pairs(db, capsys):
    one, same_house, relisted, number_12, number_14 = await _labelled(db)
    await cli.embed_report(db, top=5)
    out = capsys.readouterr().out
    tables = out.split("Photos tier 1 did not pair: taken again, edited or staged")
    rows = {line[:28].strip(): line[28:].split() for line in tables[0].splitlines()
            if line.startswith(("One", "Set", "Cand"))}
    #                                   count >=0.70 >=0.75 >=0.80 >=0.85 >=0.90 >=0.95 median
    assert rows["One house, tier 1 merges"] == ["0", "0", "0", "0", "0", "0", "0", "-"]
    assert rows["One house, tier 1 short"] == ["1", "1", "1", "1", "1", "1", "0", "0.92"]
    assert rows["Set apart by hand"][:1] == ["0"]
    assert rows["Candidates, numbers differ"] == ["1", "1", "1", "0", "0", "0", "0", "0.77"]
    assert rows["Candidates, not labelled"][:1] == ["2"]
    fresh = {line[:28].strip(): line[28:].split() for line in tables[1].splitlines()
             if line.startswith("One house, tier 1 short")}
    assert fresh["One house, tier 1 short"] == ["1", "1", "1", "1", "1", "0", "0", "0.88"]   # 0.92 and 0.88 left

    assert f"  {one} ~ {same_house}: 0.92 / 0.88  tier 1 1 of 3" in out
    assert f"  {number_12} ~ {number_14}: 0.77 / 0.77  tier 1 0 of 2  numbers differ; Romans, Reading / Davis Tate, Reading" in out
    assert "Highest pair of different houses, all photos: 0.77; one-house pairs tier 1 is short on above it: 1 of 1." in out
    assert await MatchRepository(db).for_listings(IDS[:5]) == []                 # the report stores nothing


async def test_a_pair_set_apart_by_hand_is_labelled_apart(db, capsys):
    one, same_house, relisted, number_12, number_14 = await _labelled(db)
    await DwellingRepository(db).mark_neighbours(one, relisted)
    await cli.embed_report(db, top=5)
    out = capsys.readouterr().out.split("Photos tier 1 did not pair")[0]
    rows = {line[:28].strip(): line[28:].split() for line in out.splitlines() if line.startswith(("Set", "Cand"))}
    assert rows["Set apart by hand"][:1] == ["1"]
    assert rows["Candidates, not labelled"][:1] == ["1"]


async def test_compare_shows_tier_2_s_photo_pairs(db, capsys):
    first, again = await _relisted(db)
    await cli.compare(db, first, again)
    out = capsys.readouterr().out
    assert (f"  Tier 2 ({MODEL}): 4 and 4 photos compared; pairs by cosine similarity, each photo in one pair "
            "(* tier 1 pairs them too):") in out
    assert "    1.00 0.jpg~0.jpg*, 0.92 1.jpg~1.jpg, 0.86 2.jpg~2.jpg, 0.00 3.jpg~3.jpg" in out
    assert "  Second pair: 0.92 of all photos, 0.86 of the photos tier 1 did not pair." in out


async def test_compare_without_vectors_says_whose_are_missing(db, capsys):
    first, again = IDS[0], IDS[1]
    await _house(db, first, "ITEST-P-ROMANS", photos(1, 2), [unit(0), unit(1)])
    await _scraped(db, again, "ITEST-P-DAVIS", metres_north=40)
    await _photos(db, again, [jpeg(photo(11))])
    await cli.compare(db, first, again)
    assert f"  Tier 2 ({MODEL}): no photo of {again} has an embedding." in capsys.readouterr().out
