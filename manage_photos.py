"""
Photo Matching CLI (FR-7.2, FR-7.8 to FR-7.11, FR-7.13, FR-7.15 to FR-7.19, FR-7.21, FR-7.23, phases 7 and 8)

Usage:
    python manage_photos.py backfill [--listing ID ...] [--all] [--limit N]
    python manage_photos.py whitest [--top 30] [--save DIR]
    python manage_photos.py compare <listing_id> <other_listing_id>
    python manage_photos.py report
    python manage_photos.py match [--listing ID ...] [--apply]
    python manage_photos.py low-share
    python manage_photos.py floorplans [--listing ID ...] [--limit N] [--dry-run]
    python manage_photos.py floorplan-walls [--all] [--limit N]
    python manage_photos.py floorplan-areas [--all | --without-total | --garage-unknown] [--limit N] [--dry-run]
    python manage_photos.py floorplan-rooms [--all] [--limit N] [--dry-run]
    python manage_photos.py floorplan-graphs [--listing ID ...] [--all] [--limit N] [--dry-run]
    python manage_photos.py floorplan-match [--listing ID ...] [--apply]
    python manage_photos.py embed [--listing ID ...] [--limit N] [--dry-run]
    python manage_photos.py floorplan-report [--top N] [--no-colours]
    python manage_photos.py embed-report [--top N]

backfill  fingerprint the photos already in MinIO: a perceptual hash and
          the share of near-white pixels per image. Every object under
          properties/<listing>/ counts, also those of an earlier, larger
          gallery that the latest snapshot no longer names (FR-7.1). By
          default only objects not hashed yet, or written since their
          hash, so a run that stops can be started again; --all hashes
          everything again. Rows of objects no longer in MinIO are removed.
whitest   the images with the highest white share, and how many images
          reach each share. With --save, copies them to DIR to look at:
          floorplans and sketches should be among them, and the share they
          start from sets the setting photo.white_canvas_share
          (db/app_settings.py; the default is WHITE_CANVAS_SHARE in
          db/repositories/photos.py). compare, report and match use the
          settings the next image task would.
compare   two listings' photos side by side: the matching pairs, the share
          of photos they make up, how close the other photos come, what
          was left out, and what photo matching would store for the pair;
          then tier 2's photo pairs by the similarity of their embeddings
          (FR-7.9) and the second pair, which decides (FR-7.10); then the
          floor area and the rooms read from each listing's floorplans
          (FR-7.19), the rooms that agree between them and whether one
          plan is the other's mirror image (FR-7.22), how well their wall
          lines overlay (FR-7.16), and what floorplan matching would store
          (FR-7.17).
report    the share of matched pairs (listing_matches) that photos
          confirm, by confidence and basis.
low-share photo matches that merged two houses on a share of matching
          photos below the setting photo.merge_min_share (FR-7.6), before
          that share held such matches back, and that nobody has confirmed
          since. Confirm each with manage_dwellings.py confirm, or split it
          with reject.
floorplans  read the floorplans of listings scraped before the scraper read
          them (FR-7.15), from each listing's page, one page every 2 to 4
          seconds, and queue a floorplan task for those not stored yet. By
          default the listings photo matching compares with no floorplan
          stored: live, off the market for at most 90 days, or of a
          watched house. Live listings also get theirs from the daily
          freshness audit, so run this after an audit has passed to read
          mostly the others. A removed listing's page, served with HTTP
          410, still lists its floorplans. --dry-run reads and queues
          nothing.
floorplan-walls  make the wall-line map of each stored floorplan that has
          none (FR-7.16, utils/floorplan_walls.py): plans stored before the
          floorplan task made them. --all makes every map again, after a
          change to how maps are made. Ends with how many plans have no
          line dark enough to count as a wall.
match     run photo matching on every listing with hashes, or on the given
          ones. A dry run unless --apply: --apply stores the matches and
          merges the houses. Tier 2's matches, stored as POSSIBLE by
          PHOTO_EMBEDDING for review (FR-7.11), show their score. Ends with
          the candidate pairs and matches by distance: pins within 35 m,
          and 35 to 200 m on the same street.
floorplan-areas  read the floor area of each stored floorplan that has none
          (FR-7.19, utils/floorplan_area.py): the total printed on it, or
          the sum of its rooms. Plans stored before the floorplan task read
          them, and plans that gave none, are read; --without-total also
          reads again those that gave only their rooms' sum,
          --garage-unknown those with a garage whose total was read
          before it was known whether it counts the garage (Alembic 043,
          the living area), and --all
          every plan, after a change to how areas are read. Lists the plans that
          gave no figure, with what OCR read about an area, and ends with
          how the sizes the plans give compare with the agents' sizes (the
          total, or the living area when that is nearer), and
          the listings whose plans give none (FR-4.14). --dry-run stores
          nothing, and compares nothing.
floorplan-rooms  read the rooms of each stored floorplan whose rooms are
          not read yet (FR-7.21, utils/floorplan_rooms.py): each room's
          name, kind, dimensions in metres when printed, place on the
          drawing and floor. Plans stored before the floorplan task read
          them; --all reads every plan again, after a change to how rooms
          are read. Lists the plans that named no room and ends with how
          many rooms were read, how many with their dimensions, and by
          kind. --dry-run stores nothing.
floorplan-graphs  read which rooms of each stored floorplan open into
          which (FR-7.23, utils/floorplan_graph.py), for the plans whose
          graph is not read yet, those of listings on the market first:
          Claude Haiku reads each plan, and Claude Sonnet again where
          Haiku is unsure or finds a bedroom reached only through another
          (ANTHROPIC_API_KEY). Plans stored before the
          floorplan task read them, or whose reading failed, and those
          with a building apart from the house whose size was not read
          (FR-12.21). --listing
          reads those listings' plans again, --all every plan. Lists the
          bedrooms reached only through another bedroom (a "2+1", which
          house_condition then reads as the layout two_plus_one), and
          ends with how many plans each model read and what the run cost
          at list prices. --dry-run sends nothing to Claude: it counts the
          plans to read and what reading them would cost, at what the
          plans read so far cost each; with --limit or --listing it reads
          them and stores nothing.
embed     embed stored photos for tier 2 (FR-7.8), those the embedding
          task has not: the photos stored before it, or any it left out.
          The photos tier 1 hashed, less white-canvas images, of every
          listing with any to embed, or of the given ones, most photos
          first; --limit takes that many listings. The model runs in
          child processes of 64 photos each (workers/embedding_tasks.py).
          --dry-run counts them and embeds none.
floorplan-match  run floorplan matching (FR-7.17, FR-7.18, FR-7.22) on every
          listing with a wall map, or on the given ones: plans stored before
          the floorplan task matched them, after their rooms were read, or
          after the setting floorplan.min_overlay changed. A pair matches on
          its overlay or on its rooms; rooms laid out as a mirror image are
          held as likely neighbours. A dry run unless --apply: --apply
          stores each floorplan match as POSSIBLE by FLOORPLAN, for review.
          Nothing merges.
floorplan-report  how well the plans of labelled pairs overlay, to set the
          setting floorplan.min_overlay (FR-7.17): pairs known to be one
          house (in one dwelling), pairs set apart by hand (rejected or
          neighbours), candidates whose house numbers differ, and the
          candidates not labelled, which floorplan-match would store at or
          above the setting. Plans of one house in colour and in black and
          white are named (AC-42), and different houses that overlay
          closely are listed with their agents, to measure identical
          neighbouring houses drawn by one firm (AC-43). Then the same
          pairs by their plans' rooms (FR-7.22): same, mirrored, different
          or unknown, the one-house pairs judged mirrored or different, the
          different houses judged the same or mirrored (AC-43, AC-48), and
          the candidates whose rooms agree though their lines overlay under
          the setting. --no-colours skips reading the plans from MinIO.
embed-report  how similar the photos of labelled pairs are by their
          embeddings, to set the threshold of tier 2 (FR-7.10). Two
          listings match on embeddings when 2 photo pairs pass it, so each
          pair of listings scores the cosine similarity of its second
          photo pair, the photos paired most similar first, each in one
          pair; scored for all the photos tier 1 compares, and for those
          tier 1 did not pair, taken again or edited. The pairs: known to
          be one house (in one dwelling), split by whether tier 1 merges
          them; set apart by hand (rejected or neighbours); candidates
          whose house numbers differ; and the candidates not labelled.
          Lists the one-house pairs tier 1 is short on that score lowest,
          and the different houses and unlabelled candidates that score
          highest. Stores nothing.

Run inside the worker container on the VPS, where MinIO is reachable:
    dc run --rm --no-deps postgres_worker python manage_photos.py backfill
"""
import argparse
import asyncio
import json
import os
import random
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import asyncpg

from db.config import DB_CONFIG
from db.photo_matching import (
    LOW_SHARE, NEAR, PHOTO_EMBEDDING, WIDE, PhotoSettings, compare_listings, match_photos, photo_pairs, photo_settings,
    usable_photos,
)
from db.repositories.floorplans import new_urls, to_backfill
from db.repositories.matches import MatchRepository
from db.repositories.photos import PhotoRepository, frequent_hashes, hashes_for, share_text
from manage_watchlist import UsageError, fmt_price, fmt_time, parse_listing_id


def _minio():
    from workers.minio_config import MINIO_BUCKET, get_minio_client
    return get_minio_client(), MINIO_BUCKET


def _read_object(client, bucket: str, key: str) -> bytes:
    response = client.get_object(bucket, key)
    try:
        return response.read()
    finally:
        response.close()
        response.release_conn()


# properties/<listing_id>/<n>.<ext>, as the image task names objects.
_IMAGE_KEY = re.compile(r"^properties/([^/]+)/[^/]+\.(?:jpe?g|png)$", re.IGNORECASE)


def stored_objects(client, bucket: str, listing_ids: Optional[List[str]]) -> Dict[str, Dict[str, datetime]]:
    """{listing_id: {object key: last modified}} for the image objects in
    MinIO: the whole properties/ prefix, or only the given listings'."""
    prefixes = [f"properties/{x}/" for x in listing_ids] if listing_ids else ["properties/"]
    result: Dict[str, Dict[str, datetime]] = {}
    for prefix in prefixes:
        for obj in client.list_objects(bucket, prefix=prefix, recursive=True):
            found = _IMAGE_KEY.match(obj.object_name or "")
            if found and not getattr(obj, "is_dir", False):
                result.setdefault(found.group(1), {})[obj.object_name] = obj.last_modified
    return result


def plan_backfill(objects: Dict[str, Dict[str, datetime]], hashed: Dict[str, Dict[str, datetime]],
                  everything: bool) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    """(to hash, to remove), each {listing_id: [keys]}. An object is hashed
    when it has no row, or was written after its row (a later image task
    stored another picture under the key); a row is removed when its
    object is gone. With `everything`, every object is hashed again."""
    todo, gone = {}, {}
    for listing_id in sorted(set(objects) | set(hashed)):
        present = objects.get(listing_id, {})
        rows = hashed.get(listing_id, {})
        keys = sorted(k for k, modified in present.items()
                      if everything or k not in rows or (modified is not None and modified > rows[k]))
        missing = sorted(k for k in rows if k not in present)
        if keys:
            todo[listing_id] = keys
        if missing:
            gone[listing_id] = missing
    return todo, gone


async def backfill(pool, listing_ids: Optional[List[str]], everything: bool, limit: Optional[int]) -> int:
    from utils.photo_fingerprint import fingerprint
    repo = PhotoRepository(pool)
    client, bucket = _minio()
    objects = stored_objects(client, bucket, listing_ids)
    async with pool.acquire() as conn:
        known = {r["listing_id"] for r in await conn.fetch(
            "SELECT DISTINCT listing_id FROM listing_snapshots "
            "WHERE $1::text[] IS NULL OR listing_id = ANY($1::text[])", listing_ids)}
    unknown = sorted(set(objects) - known)
    objects = {x: keys for x, keys in objects.items() if x in known}
    todo, gone = plan_backfill(objects, await repo.hashed_at(listing_ids), everything)
    listings = sorted(set(todo) | set(gone))
    if limit is not None:
        listings = listings[:limit]
    print(f"{sum(map(len, objects.values()))} image(s) in MinIO for {len(objects)} listing(s)"
          + (f" (and {len(unknown)} folder(s) of listings with no snapshot, skipped)" if unknown else "")
          + f"; {sum(len(todo.get(x, [])) for x in listings)} to hash and "
          f"{sum(len(gone.get(x, [])) for x in listings)} row(s) to remove, in {len(listings)} listing(s).")
    if not listings:
        return 0

    totals = Counter()
    for done, listing_id in enumerate(listings, 1):
        rows = []
        for key in todo.get(listing_id, []):
            try:
                result = fingerprint(_read_object(client, bucket, key))
            except Exception as e:
                totals["failed"] += 1
                print(f"  {listing_id} {key}: {type(e).__name__}: {e}")
                continue
            rows.append((key, result.phash, result.white_ratio))
        count, removed = await repo.store(listing_id, rows, remove=gone.get(listing_id, []))
        totals["images"] += count
        totals["removed"] += removed
        totals["listings"] += 1
        if done % 50 == 0 or done == len(listings):
            print(f"  {done}/{len(listings)} listings, {totals['images']} images hashed, {totals['failed']} failed")
    print(f"Done: {totals['listings']} listing(s), {totals['images']} image(s) hashed, "
          f"{totals['failed']} could not be read, {totals['removed']} row(s) of removed objects deleted.")
    return 0


async def whitest(pool, top: int, save: Optional[str]) -> int:
    repo = PhotoRepository(pool)
    bands = await repo.white_share_bands()
    print(f"\n{bands['images']} hashed image(s). White share at least "
          f"0.3: {bands['from_30']}, 0.5: {bands['from_50']}, 0.7: {bands['from_70']}, 0.9: {bands['from_90']}.")
    rows = await repo.whitest(top)
    if not rows:
        return 0
    print(f"\nThe {len(rows)} whitest:")
    for row in rows:
        print(f"  {row['white_ratio']:.2f}  {row['listing_id']:<11} {row['image_key']}")
    if save:
        folder = Path(save)
        folder.mkdir(parents=True, exist_ok=True)
        client, bucket = _minio()
        for row in rows:
            name = f"{row['white_ratio']:.2f}_{row['listing_id']}_{Path(row['image_key']).name}"
            (folder / name).write_bytes(_read_object(client, bucket, row["image_key"]))
        print(f"\nSaved {len(rows)} image(s) to {folder}. File names start with the white share.")
    return 0


async def compare(pool, listing_a: str, listing_b: str) -> int:
    if listing_a == listing_b:
        raise UsageError("Give two different listings")
    c = await compare_listings(pool, listing_a, listing_b)
    if c is None:
        print("Both listings need a listings row: a listing gets one at its first live scrape.")
        return 1
    distance = f"{c.distance_metres:.0f} m apart" if c.distance_metres is not None else "no pins"
    print(f"\n{listing_a} and {listing_b}: {distance}; "
          f"{'a photo candidate' if c.candidate else 'not a photo candidate (street, bedrooms, type or distance)'}"
          + (f"; blocked: {c.blocked}" if c.blocked else "")
          + ("; already one house, so matching compares them no more" if c.same_house else ""))
    for side, listing_id in enumerate((listing_a, listing_b)):
        print(f"  {listing_id}: {c.photos[side]} hashed, {c.white_canvas[side]} white canvas, "
              f"{c.frequent[side]} frequent (left out)")
    print(f"  Matching pairs (at most {c.settings.max_distance} bits apart): {len(c.pairs)}"
          + (f"; {share_text(len(c.pairs), c.compared)} on the smaller side" if c.compared else ""))
    for key_a, key_b, bits in c.pairs:
        print(f"    {Path(key_a).name:<8} = {Path(key_b).name:<8} {bits} bit(s)")
    for side, listing_id in enumerate((listing_a, listing_b)):
        misses = c.misses[side]
        if misses:
            print(f"  Closest photo of the other listing, for the other photos of {listing_id}:")
            print("    " + ", ".join(f"{Path(key).name} {bits}" for key, _, bits in misses) + " bits")
    if c.same_house:
        print("  Photo matching would store nothing: they are already one house.")
    elif c.would_store == "MATCH":
        print("  Photo matching would store a MATCH by PHOTO_HASH and merge the houses.")
    elif c.would_store == "POSSIBLE":
        print(f"  Photo matching would store a POSSIBLE by PHOTO_HASH for review: {held_back_text(c)}.")
    else:
        print("  Photo matching would store nothing for this pair.")
    await _compare_embeddings(pool, listing_a, listing_b, c)
    await _compare_floorplans(pool, listing_a, listing_b)
    print()
    return 0


# compare: photo pairs of tier 2 on one line.
PAIRS_A_LINE = 5


def _score_text(value: Optional[float]) -> str:
    """A similarity to 2 places, never '-0.00'; '-' for none."""
    return "-" if value is None else f"{round(value, 2) + 0.0:.2f}"


async def _compare_embeddings(pool, listing_a: str, listing_b: str, c) -> None:
    """FR-7.9 to FR-7.11: the two listings' photos paired by the cosine
    similarity of their embeddings, the second pair, which decides, and
    what tier 2 would store."""
    from db.embedding_matching import compare_embeddings
    from db.repositories.embeddings import embedded_keys
    from utils.image_embedding import MODEL
    settings = c.settings
    found = (await compare_embeddings(pool, listing_a, [listing_b], settings)).get(listing_b)
    if found is None:
        async with pool.acquire() as conn:
            keys = await embedded_keys(conn, [listing_a, listing_b], MODEL)
        lacking = " and ".join(x for x in (listing_a, listing_b) if not keys.get(x))
        print(f"  Tier 2 ({MODEL}): " + (f"no photo of {lacking} has an embedding." if lacking
                                        else "no photo with an embedding is left to compare on one side."))
        return
    tier1 = {(a, b) for a, b, _ in found.tier1}
    print(f"  Tier 2 ({MODEL}): {found.photos[0]} and {found.photos[1]} photos compared; "
          "pairs by cosine similarity, each photo in one pair (* tier 1 pairs them too):")
    entries = [f"{_score_text(value)} {Path(a).name}~{Path(b).name}{'*' if (a, b) in tier1 else ''}"
               for a, b, value in found.pairs]
    for start in range(0, len(entries), PAIRS_A_LINE):
        print("    " + ", ".join(entries[start:start + PAIRS_A_LINE]))
    print(f"  Second pair: {_score_text(found.score)} of all photos, {_score_text(found.fresh_score)} of the photos "
          f"tier 1 did not pair. {tier2_text(c, found.fresh_score)}")


def tier2_text(c, fresh: Optional[float]) -> str:
    """What tier 2 would store for a compared pair (FR-7.11)."""
    threshold = f"embedding.min_similarity ({c.settings.min_similarity:.2f})"
    if c.same_house:
        return "Already one house, so tier 2 stores nothing."
    if not c.candidate:
        return "Not a photo candidate, so tier 2 stores nothing."
    if len(c.pairs) >= c.settings.min_pairs:
        return "Tier 1 decides this pair; the final check weighs the second score with the plans' rooms."
    if not c.tier2:
        return "Tier 2 stores nothing: the location rule does not propose this pair (FR-7.11)."
    if fresh is not None and fresh >= c.settings.min_similarity:
        return f"It reaches {threshold}: tier 2 would store a POSSIBLE by PHOTO_EMBEDDING for review."
    return f"Under {threshold}: tier 2 would store nothing."


async def _compare_floorplans(pool, listing_a: str, listing_b: str) -> None:
    """FR-7.19, FR-7.16: the floor area of each listing's plans, and how
    well each plan of one listing overlays each of the other's, by their
    wall lines: 1.00 is the same drawing."""
    from db.floorplan_matching import best_overlay
    from db.repositories.floorplans import area_text, areas_for, rooms_for, walls_for
    from utils.floorplan_walls import overlay, wall_share
    async with pool.acquire() as conn:
        plans = await walls_for(conn, [listing_a, listing_b])
        areas = await areas_for(conn, [listing_a, listing_b])
        rooms = await rooms_for(conn, [listing_a, listing_b])
    if areas:
        print("  Floor area read from the floorplans: " + "; ".join(
            f"{x}: " + (", ".join(area_text(sqft, source) for _, sqft, source in areas[x]) if x in areas
                        else "no floorplan stored")
            for x in (listing_a, listing_b)))
    for listing_id in (listing_a, listing_b):
        for key, plan_rooms in rooms.get(listing_id, []):
            print(f"  Rooms on {listing_id}'s {Path(key).name}: {rooms_text(plan_rooms)}")
    by_rooms = None
    if rooms.get(listing_a) and rooms.get(listing_b):
        from utils.room_comparison import compare_rooms
        by_rooms = compare_rooms([r for _, r in rooms[listing_a]], [r for _, r in rooms[listing_b]])
        print(f"  {room_comparison_text(by_rooms)}")
    mine, theirs = plans.get(listing_a, []), plans.get(listing_b, [])
    if not mine or not theirs:
        lacking = " and ".join(x for x, p in ((listing_a, mine), (listing_b, theirs)) if not p)
        print(f"  Floorplans: none with a wall map for {lacking}.")
        return
    print("  Floorplans, by how well their wall lines overlay (1.00 is the same drawing):")
    for key_a, walls_a in mine:
        for key_b, walls_b in theirs:
            print(f"    {Path(key_a).name} ({wall_share(walls_a):.0%} walls) ~ "
                  f"{Path(key_b).name} ({wall_share(walls_b):.0%} walls): {overlay(walls_a, walls_b):.2f}")
    print(f"  {await _floorplan_verdict(pool, listing_a, listing_b, best_overlay(mine, theirs)[0], by_rooms)}")


# compare: the verdict by rooms, in words (utils/room_comparison.py).
ROOMS_VERDICT_TEXT = {"same": "the same plan", "mirrored": "mirror images of one plan: likely neighbours",
                      "different": "different plans", "unknown": "too few rooms read on both to tell"}


def room_comparison_text(found) -> str:
    """FR-7.22: two listings' plans compared by their rooms, on one line."""
    names = ", ".join(a["name"] for a, _ in found.pairs) or "none"
    layout = {"same": "the same", "mirrored": "a mirror image"}.get(found.layout, "not clear")
    orders = f"{found.across[0]} of {found.across[1]} orders across, {found.down[0]} of {found.down[1]} down"
    again = f", {found.measured_again} of them where the other plan has its own" if found.measured_again else ""
    placed = ", ".join(a["name"] for a, _ in found.placed)
    placed = f", with {placed} placed by kind and order" if placed else ""
    return (f"Rooms that agree (kind, floor, dimensions): {found.rooms} ({names}); clashing: {found.clashes}{again}; "
            f"layout {layout} ({orders}{placed}). By rooms: {ROOMS_VERDICT_TEXT[found.verdict]}.")


# compare: why floorplan matching holds a pair for review (db/merge_check.py).
FLOORPLAN_HELD_TEXT = {"same_agent": "one agent has both live", "different_house_numbers": "the house numbers differ",
                       "mirrored": "the plans are mirror images, likely neighbours",
                       "rooms_differ": "their rooms differ", "bedrooms_differ": "their bedroom counts differ"}


async def _floorplan_verdict(pool, listing_a: str, listing_b: str, score: float, by_rooms=None) -> str:
    """FR-7.17, FR-7.18, FR-7.20, FR-7.22: what floorplan matching would
    store for a pair, after the final check before a merge."""
    from db.floorplan_matching import is_candidate, match_floorplans
    from db.repositories.app_settings import load_app_settings
    settings = await load_app_settings(pool)
    matches = MatchRepository(pool)
    a, b = await matches.features(listing_a), await matches.features(listing_b)
    if a["dwelling_id"] == b["dwelling_id"]:
        return "Floorplan matching would not compare them: they are already one house."
    if not is_candidate(a, b, settings):
        return "Floorplan matching would not compare them: not a candidate (street, bedrooms, type or distance)."
    m = {f.other_listing_id: f for f in await match_floorplans(pool, listing_a, settings, apply=False)}.get(listing_b)
    if m is None:
        return (f"Floorplan matching would store nothing: the best overlay is under "
                f"{settings.min_floorplan_overlay:.2f}, and the rooms do not show one plan.")
    tier2 = "" if m.room_photos is None else f"; tier 2 scores the photos tier 1 did not pair {m.room_photos:.2f}"
    if m.merge:
        how = (f"tier 2 pairs the photos of the rooms ({m.room_photos:.2f})" if m.room_photos is not None
               else f"{share_text(m.photo_matches, m.photos_compared)} by tier 1")
        return f"Floorplan matching would store a MATCH by FLOORPLAN and merge the houses: {how} (FR-7.20)."
    if m.reason in FLOORPLAN_HELD_TEXT:
        return f"Floorplan matching would store a POSSIBLE by FLOORPLAN for review: {FLOORPLAN_HELD_TEXT[m.reason]}{tier2}."
    if m.rooms is not None and m.rooms.verdict == "same":
        need = f"tier 2 must reach {settings.min_embedding_similarity:.2f} on the photos of the rooms"
        return (f"Floorplan matching would store a POSSIBLE by FLOORPLAN for review: the rooms agree, but {need}"
                + (tier2 or "; their photos have no tier 2 score yet") + ".")
    return ("Floorplan matching would store a POSSIBLE by FLOORPLAN for review. A floorplan merges only with rooms "
            f"that agree and photos of the rooms that agree{tier2}.")


async def floorplan_walls(pool, everything: bool, limit: Optional[int]) -> int:
    """FR-7.16: make the wall maps of stored plans without one, or of
    every plan."""
    from db.repositories.floorplans import set_walls, to_map
    from utils.floorplan_walls import wall_map, wall_share
    async with pool.acquire() as conn:
        todo = await to_map(conn, everything, limit)
    if not todo:
        print("Every stored floorplan has its wall map.")
        return 0
    client, bucket = _minio()
    mapped = unread = empty = 0
    for listing_id, key in todo:
        try:
            walls = wall_map(_read_object(client, bucket, key))
        except Exception as e:
            unread += 1
            print(f"  {key}: could not be read ({type(e).__name__})")
            continue
        async with pool.acquire() as conn:
            await set_walls(conn, listing_id, key, walls)
        mapped += 1
        empty += wall_share(walls) == 0
    print(f"Mapped {mapped} of {len(todo)} floorplans; {unread} could not be read. "
          f"{empty} have no line dark enough to count as a wall, and match nothing.")
    return 0


# embed: a progress line every this many photos.
EMBED_PROGRESS = 500


async def embed(pool, listing_ids: Optional[List[str]], limit: Optional[int], dry_run: bool) -> int:
    """FR-7.8: embed the stored photos the embedding task has not."""
    from db.repositories.app_settings import load_app_settings
    from db.repositories.embeddings import counts, listings_to_embed, record, to_embed
    from utils.image_embedding import MODEL, MODEL_PATH, model_available
    from workers.embedding_tasks import CHILD_BATCH, embed_images
    settings = await load_app_settings(pool)
    async with pool.acquire() as conn:
        before = await counts(conn, MODEL, settings.white_canvas_share)
        if listing_ids is None:
            todo = await listings_to_embed(conn, MODEL, settings.white_canvas_share, limit)
        else:
            todo = [(x, len(await to_embed(conn, x, MODEL, settings.white_canvas_share))) for x in listing_ids]
    todo = [(x, n) for x, n in todo if n]
    photos = sum(n for _, n in todo)
    print(f"Photos embedded with {MODEL}: {before['embedded']:,}; waiting: {before['waiting']:,}. "
          f"This run: {photos:,} photo(s) of {len(todo):,} listing(s).")
    if dry_run or not todo:
        print("Dry run: nothing embedded." if dry_run else "Nothing to embed.")
        return 0
    if not model_available():
        raise UsageError(f"The model file is missing: {MODEL_PATH} (EMBEDDING_MODEL)")

    client, bucket = _minio()
    batch: List[Tuple[str, str, bytes]] = []
    done = {"embedded": 0, "not_images": 0, "unread": 0}

    async def flush() -> None:
        vectors = await embed_images([data for _, _, data in batch])
        by_listing: Dict[str, List[Tuple[str, List[float]]]] = {}
        for (listing_id, key, _), vector in zip(batch, vectors):
            if vector is None:
                done["not_images"] += 1
            else:
                by_listing.setdefault(listing_id, []).append((key, vector))
        async with pool.acquire() as conn:
            for listing_id, rows in by_listing.items():
                done["embedded"] += await record(conn, listing_id, MODEL, rows)
        batch.clear()

    reported = 0
    for listing_id, _ in todo:
        async with pool.acquire() as conn:
            keys = await to_embed(conn, listing_id, MODEL, settings.white_canvas_share)
        for key in keys:
            try:
                batch.append((listing_id, key, _read_object(client, bucket, key)))
            except Exception as e:
                done["unread"] += 1
                print(f"  {key}: could not be read ({type(e).__name__})")
            if len(batch) >= CHILD_BATCH:
                await flush()
        if done["embedded"] - reported >= EMBED_PROGRESS:
            reported = done["embedded"]
            print(f"  {done['embedded']:,} of {photos:,} embedded")
    if batch:
        await flush()
    print(f"Embedded {done['embedded']:,} photo(s); {done['not_images']} were not images, "
          f"{done['unread']} could not be read.")
    return 0


# floorplan-areas: plans with no figure listed, at most.
UNREAD_SHOWN = 20
SIZES_AGREE = 0.05
SIZES_SHOWN = 10


async def floorplan_areas(pool, everything: bool, limit: Optional[int], dry_run: bool,
                          without_total: bool = False, garage_unknown: bool = False) -> int:
    """FR-7.19: read the floor area of stored plans without one (with
    without_total, also those with only their rooms' sum; with
    garage_unknown, also those with a garage whose total may or may not
    count it), or of every plan, and compare the printed totals with the
    agents' sizes."""
    from db.repositories.floorplans import set_area, to_read
    from utils.floorplan_area import TOTAL, read_area
    async with pool.acquire() as conn:
        todo = await to_read(conn, everything, limit, without_total, garage_unknown)
    if not todo:
        print("No stored floorplan is waiting for its floor area.")
        return 0
    client, bucket = _minio()
    counts, totals, shown = Counter(), {}, 0
    for listing_id, key in todo:
        try:
            area = read_area(_read_object(client, bucket, key))
        except Exception as e:
            counts["unread"] += 1
            print(f"  {key}: could not be read ({type(e).__name__}: {e})")
            continue
        counts[area.source or "none"] += 1
        if area.source == TOTAL:
            totals[listing_id] = max(totals.get(listing_id, 0), area.sqft)
        if area.sqft is None and shown < UNREAD_SHOWN:
            shown += 1
            seen = " / ".join(area.lines[:3]) or "nothing about an area"
            print(f"  {key}: {area.problem}. OCR read: {seen}")
        if not dry_run:
            async with pool.acquire() as conn:
                await set_area(conn, listing_id, key, area.sqft, area.source, area.excludes_garage, area.garage_sqft,
                               area.with_parts_sqft)
    print(f"\nRead {len(todo)} floorplan(s): {counts[TOTAL]} printed a total, {counts['ROOMS']} gave their "
          f"rooms' sum, {counts['none']} gave no floor area, {counts['unread']} could not be read."
          + (" Dry run: nothing stored." if dry_run else ""))
    if totals and not dry_run:      # the sizes come from the stored areas
        await _totals_against_agents(pool, sorted(totals))
    return 0


# floorplan-rooms: a progress line every this many plans.
ROOMS_PROGRESS = 200


async def floorplan_rooms(pool, everything: bool, limit: Optional[int], dry_run: bool) -> int:
    """FR-7.21: read the rooms of the stored plans whose rooms are not read
    yet, or of every plan."""
    from db.repositories.floorplans import rooms_to_read, set_rooms
    from utils.floorplan_rooms import read_rooms
    async with pool.acquire() as conn:
        todo = await rooms_to_read(conn, everything, limit)
    if not todo:
        print("Every stored floorplan has its rooms read.")
        return 0
    client, bucket = _minio()
    counts, kinds, shown = Counter(), Counter(), 0
    for n, (listing_id, key) in enumerate(todo, start=1):
        try:
            found = read_rooms(_read_object(client, bucket, key))
        except Exception as e:
            counts["unread"] += 1
            print(f"  {key}: could not be read ({type(e).__name__}: {e})")
            continue
        counts["plans"] += 1
        counts["rooms"] += len(found.rooms)
        counts["sized"] += found.sized
        counts[min(len(found.rooms), 2)] += 1
        counts["floors"] += bool(found.floors)
        kinds.update(room.kind for room in found.rooms)
        if not found.rooms and shown < UNREAD_SHOWN:
            shown += 1
            print(f"  {key}: {found.problem}")
        if not dry_run:
            async with pool.acquire() as conn:
                await set_rooms(conn, listing_id, key, [room.as_json() for room in found.rooms])
        if n % ROOMS_PROGRESS == 0:
            print(f"  {n:,} of {len(todo):,} floorplans read")
    print(f"\nRead {counts['plans']:,} floorplan(s): {counts[2]:,} named two rooms or more, {counts[1]:,} one, "
          f"{counts[0]:,} none; {counts['unread']} could not be read."
          + (" Dry run: nothing stored." if dry_run else ""))
    print(f"Rooms: {counts['rooms']:,}, {counts['sized']:,} of them with their dimensions; "
          f"floor headings on {counts['floors']:,} plan(s).")
    if kinds:
        print("By kind: " + ", ".join(f"{kind} {count:,}" for kind, count in kinds.most_common()))
    return 0


# floorplan-graphs: a progress line every this many plans.
GRAPHS_PROGRESS = 25
# floorplan-graphs --dry-run: a plan's cost in US dollars before any is read
# (Haiku, and Sonnet again for about one in ten, December 2026).
GRAPH_COST = 0.003


def _graphs_estimate(left: int, read: int, tokens: Dict[str, tuple]) -> int:
    """floorplan-graphs --dry-run: the plans to read and what that would
    cost, at what each plan read so far cost."""
    from utils.floorplan_graph import PRICES
    spent = sum(sent * PRICES[model][0] / 1e6 + got * PRICES[model][1] / 1e6
                for model, (sent, got) in tokens.items() if model in PRICES)
    each = spent / read if read and spent else GRAPH_COST
    print(f"{left:,} floorplan(s) to read: about ${left * each:.2f} at list prices, "
          f"${each:.4f} a plan" + (f" as the {read:,} read so far cost" if read and spent else "")
          + ". Nothing sent to Claude; without --dry-run it reads them, or --dry-run --limit N reads N "
            "and stores nothing.")
    return 0


async def floorplan_graphs(pool, listing_ids: Optional[List[str]], everything: bool, limit: Optional[int],
                           dry_run: bool) -> int:
    """FR-7.23: read the room graphs of the stored plans that have none,
    or of these listings' plans, or of every plan."""
    from db.repositories.floorplans import graph_costs, graphs_to_read, set_graph
    from utils.floorplan_graph import FALLBACK, PRICES, GraphClient, NotNow
    async with pool.acquire() as conn:
        todo = await graphs_to_read(conn, everything, limit, listing_ids)
        if dry_run and limit is None and listing_ids is None:
            return _graphs_estimate(len(todo), *await graph_costs(conn))
    client = GraphClient.from_env()
    if client is None:
        raise UsageError("ANTHROPIC_API_KEY is not set: create a key in the Claude Console and add it to .env.prod")
    if not todo:
        print(f"No floorplan is stored for {', '.join(listing_ids)}: manage_photos.py floorplans --listing "
              f"fetches a listing's plans." if listing_ids else "Every stored floorplan has its room graph read.")
        return 0
    minio, bucket = _minio()
    counts, tokens = Counter(), Counter()
    found: Dict[str, None] = {}                   # one line each, in order: a listing's copies of a plan agree
    try:
        for n, (listing_id, key) in enumerate(todo, start=1):
            try:
                graph = client.graph(_read_object(minio, bucket, key)).as_json()
            except PermissionError as e:
                raise UsageError(str(e))
            except NotNow as e:
                counts["later"] += 1
                print(f"  {key}: not read now ({e}); the next run tries again")
                continue
            except Exception as e:
                counts["unread"] += 1
                print(f"  {key}: could not be read ({type(e).__name__}: {e})")
                continue
            counts["plans"] += 1
            counts[graph["model"]] += 1
            counts["again"] += "first_read" in graph
            counts["not_plans"] += graph.get("is_floorplan") is False
            for model, (sent, got) in graph["tokens"].items():
                tokens[(model, "in")] += sent
                tokens[(model, "out")] += got
            for w in graph["walk_through"]:
                found[f"  {listing_id}: {w['bedroom']} through {', '.join(w['through'])}"
                      f" ({graph['model']}, {graph['confidence']})"] = None
            if not dry_run:
                async with pool.acquire() as conn:
                    await set_graph(conn, listing_id, key, graph)
            if n % GRAPHS_PROGRESS == 0:
                print(f"  {n:,} of {len(todo):,} floorplans read")
    finally:
        client.close()
    print(f"\nRead {counts['plans']:,} floorplan(s), {counts['again']:,} of them read again by "
          f"{FALLBACK}; {counts['not_plans']:,} no floorplan; {counts['later']:,} left for the next run, "
          f"{counts['unread']:,} could not be read." + (" Dry run: nothing stored." if dry_run else ""))
    if found:
        print(f"Bedrooms reached only through another bedroom ({len(found)}):")
        print("\n".join(found))
    cost = sum(tokens[(model, "in")] * price[0] / 1e6 + tokens[(model, "out")] * price[1] / 1e6
               for model, price in PRICES.items())
    print("Tokens: " + "; ".join(f"{model} {tokens[(model, 'in')]:,} in, {tokens[(model, 'out')]:,} out"
                                 for model in PRICES if tokens[(model, "in")]) + f"; about ${cost:.2f} at list prices")
    return 0


def rooms_text(rooms: Optional[List[Dict]]) -> str:
    """A plan's rooms on one line, floor by floor: 'ground: Kitchen
    3.44 x 3.40, Lounge; first: Bedroom 1 3.81 x 3.00'."""
    if rooms is None:
        return "not read yet (floorplan-rooms)"
    if not rooms:
        return "none read"
    floors: Dict[Optional[str], List[str]] = {}
    for room in rooms:
        size = room.get("size_m")
        floors.setdefault(room.get("floor"), []).append(
            room["name"] + (f" {size[0]:.2f} x {size[1]:.2f}" if size else ""))
    return "; ".join((f"{floor}: " if floor else "") + ", ".join(names) for floor, names in floors.items())


async def _totals_against_agents(pool, listing_ids: Sequence[str]) -> None:
    """How the sizes the plans give compare with the agents' (FR-4.14),
    the widest gaps first; and the listings whose plans print totals that
    give no size, with each plan's figure."""
    from db.repositories.floorplans import area_text, areas_for, measured_grosses, measured_livings, measured_sizes
    async with pool.acquire() as conn:
        measured = await measured_sizes(conn, listing_ids)
        living = await measured_livings(conn, listing_ids)
        gross = await measured_grosses(conn, listing_ids)
        rows = await conn.fetch("SELECT listing_id, size FROM v_listing_latest WHERE listing_id = ANY($1::text[])",
                                list(listing_ids))
        unused = sorted(x for x in listing_ids if measured.get(x) is None)
        plans = await areas_for(conn, unused[:SIZES_SHOWN])
    agents = {r["listing_id"]: r["size"] for r in rows}
    used = {x: v for x, v in measured.items() if v is not None and x in set(listing_ids)}

    def gap(size: int, agent: int) -> float:
        return abs(size - agent) / max(size, agent)

    # The total, the living area or the total with the parts printed apart,
    # whichever is nearest the agent's size: plans count a garage and a porch
    # or leave a garage, outbuildings or low space out, and agents' sizes go
    # either way (Alembic 043, 044, 045).
    def nearest(x: str, v: int) -> float:
        return min(gap(s, agents[x]) for s in (v, living.get(x), gross.get(x)) if s)

    gaps = sorted(((nearest(x, v), x, v, living.get(x), agents[x])
                   for x, v in used.items() if agents.get(x)), reverse=True)
    close = sum(1 for g in gaps if g[0] <= SIZES_AGREE)
    by_living = sum(1 for g, x, v, _, agent in gaps if g <= SIZES_AGREE < gap(v, agent))
    print(f"Listings with a printed total: {len(listing_ids)}. Their plans give the size of {len(used)}, their "
          f"totals agreeing, repeating the house's or adding up to it; {len(unused)} give none, their plans printing "
          f"different totals, one a floor each, or one printing none.")
    print(f"Of the {len(used)}, with an agent's size too: {len(gaps)}, of which {close} within {SIZES_AGREE:.0%} "
          f"({by_living} by the living area or the parts printed apart only) and {len(gaps) - close} further apart; "
          f"{len(used) - len(gaps)} "
          f"with no agent's size, which the plan now gives.")
    for nearest, listing_id, size, lived, agent in gaps[:SIZES_SHOWN]:
        if nearest <= SIZES_AGREE:
            break
        living_text = f" (living {lived:,} sq ft)" if lived and lived != size else ""
        print(f"  {listing_id}: plan {size:,} sq ft{living_text}, agent {agent:,} sq ft ({nearest:.0%} apart)")
    for listing_id in unused[:SIZES_SHOWN]:
        figures = "; ".join(area_text(sqft, source) for _, sqft, source in plans.get(listing_id, []))
        print(f"  {listing_id}: no size from its plans: {figures}")


async def floorplan_match(pool, listing_ids: Optional[List[str]], apply: bool) -> int:
    """FR-7.17, FR-7.18, FR-7.20: floorplan matching on listings with a
    wall map, and the final check before a merge."""
    from db.floorplan_matching import match_floorplans
    from db.repositories.app_settings import load_app_settings
    from db.repositories.floorplans import overlay_text, with_walls
    from db.repositories.matches import rooms_text
    from utils.room_comparison import MIRRORED, SAME
    settings = await load_app_settings(pool)
    if listing_ids is None:
        async with pool.acquire() as conn:
            listing_ids = await with_walls(conn)
    stats, seen = {}, {}
    for listing_id in listing_ids:
        for m in await match_floorplans(pool, listing_id, settings, apply=apply, stats=stats):
            pair = tuple(sorted((m.listing_id, m.other_listing_id)))
            if pair in seen:
                continue
            seen[pair] = m
            photos = share_text(m.photo_matches, m.photos_compared) if m.photo_matches else "no matching photo"
            note = f" ({m.reason})" if m.reason else ""
            if not apply:
                done = ""
            elif m.stored:
                done = f", stored: {m.confidence} by {m.basis}" + (f", house {m.dwelling_id}" if m.dwelling_id else "")
            else:
                done = ", left alone: set apart by hand"
            rooms = rooms_text(m.rooms.rooms, m.rooms.verdict) if m.rooms else ""
            tier2 = f"; tier 2 {m.room_photos:.2f}" if m.room_photos is not None else ""
            print(f"  {pair[0]} ~ {pair[1]}: {overlay_text(m.score)}{'; ' + rooms if rooms else ''}; {photos}{tier2} "
                  f"-> {'MATCH' if m.merge else 'POSSIBLE'}{note}{done}")
    scores = stats.get("scores", {})
    overlaid = sum(1 for m in seen.values() if m.score >= settings.min_floorplan_overlay)
    by_rooms = Counter(m.rooms.verdict for m in seen.values() if m.rooms and m.rooms.verdict in (SAME, MIRRORED))
    print(f"\n{len(listing_ids)} listing(s) compared: {len(scores)} candidate pair(s) with plans on both sides, "
          f"{len(seen)} floorplan match(es): {overlaid} overlaying at {settings.min_floorplan_overlay:.2f} or more; "
          f"{by_rooms[SAME]} with the same rooms, {by_rooms[MIRRORED]} with their rooms mirrored; "
          f"{sum(1 for m in seen.values() if m.merge)} pass the final check before a merge (FR-7.20)."
          + ("" if apply else " Dry run: nothing stored; add --apply to store them, merging those that pass."))
    return 0


# floorplan-report: the overlays it counts pairs from.
REPORT_STEPS = (0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)


async def _plan_colours(pairs: Dict, wanted: bool) -> Dict[Tuple[str, str], Tuple[str, str]]:
    """{pair: (colours of one plan, of the other)} for the plans that
    overlay best, read from MinIO; empty when not wanted."""
    from utils.floorplan_walls import plan_colours
    if not wanted or not pairs:
        return {}
    client, bucket = _minio()
    colours, cache = {}, {}
    for pair, scored in pairs.items():
        try:
            for key in scored.plans.values():
                if key not in cache:
                    cache[key] = plan_colours(_read_object(client, bucket, key))
            colours[pair] = tuple(cache[scored.plans[x]] for x in pair)
        except Exception as e:
            print(f"  {pair[0]} ~ {pair[1]}: a plan could not be read ({type(e).__name__})")
    return colours


async def floorplan_report(pool, top: int, colours_wanted: bool) -> int:
    """FR-7.17, FR-7.22: the overlays of labelled pairs, to set
    floorplan.min_overlay, and what their rooms say."""
    from db.floorplan_matching import Scored, best_overlay, match_floorplans
    from db.repositories.app_settings import load_app_settings
    from db.repositories.floorplans import marked_apart, rooms_for, same_house_pairs, walls_for, with_walls
    from utils.room_comparison import compare_rooms
    settings = await load_app_settings(pool)
    threshold = settings.min_floorplan_overlay
    async with pool.acquire() as conn:
        targets = await with_walls(conn)
        same, apart = await same_house_pairs(conn), await marked_apart(conn)
        plans = await walls_for(conn, {x for pair in [*same, *apart] for x in pair})
        rooms = await rooms_for(conn, {x for pair in [*same, *apart] for x in pair})
    if not targets:
        print("No floorplan has a wall map yet: run floorplans, then floorplan-walls.")
        return 0
    stats = {}
    for listing_id in targets:
        await match_floorplans(pool, listing_id, settings, apply=False, stats=stats)
    scores = stats.get("scores", {})

    def scored(pairs) -> Dict[Tuple[str, str], Scored]:
        result = {}
        for a, b in pairs:
            best = best_overlay(plans.get(a, []), plans.get(b, []))
            if best is not None:
                result[(a, b)] = Scored(best[0], {a: best[1], b: best[2]}, rooms=compare_rooms(
                    [r for _, r in rooms.get(a, [])], [r for _, r in rooms.get(b, [])]))
        return result

    one_house, set_apart = scored(same), scored(apart)
    numbers_differ = {p: s for p, s in scores.items() if s.reason == "different_house_numbers" and p not in apart}
    unlabelled = {p: s for p, s in scores.items() if p not in apart and p not in numbers_differ}
    groups = (("One house (one dwelling)", one_house), ("Set apart by hand", set_apart),
              ("Candidates, numbers differ", numbers_differ), ("Candidates, not labelled", unlabelled))

    print(f"\nBest overlay of each pair's floorplans, {len(targets)} listing(s) with a wall map "
          "(1.00 is the same drawing):\n")
    print(f"{'Pairs':<28} {'count':>5} " + " ".join(f"{'>=' + format(x, '.1f'):>6}" for x in REPORT_STEPS)
          + f" {'median':>7}")
    for label, pairs in groups:
        values = sorted(s.score for s in pairs.values())
        median = f"{values[len(values) // 2]:.2f}" if values else "-"
        print(f"{label:<28} {len(values):>5} " + " ".join(f"{sum(v >= x for v in values):>6}" for x in REPORT_STEPS)
              + f" {median:>7}")

    agents = await _agents(pool, {x for pairs in (set_apart, numbers_differ) for pair in pairs for x in pair})
    colours = await _plan_colours(one_house, colours_wanted)
    mixed = {p: c for p, c in colours.items() if set(c) == {"colour", "black and white"}}

    def line(pair, s: Scored, extra: str = "") -> str:
        names = " ~ ".join(Path(s.plans[x]).name for x in pair)
        return f"  {pair[0]} ~ {pair[1]}: {s.score:.2f}  ({names}){extra}"

    print(f"\nOne house, in colour and in black and white (AC-42): {len(mixed)} pair(s)"
          + ("" if colours_wanted else "; not checked (--no-colours)"))
    for pair in sorted(mixed, key=lambda p: one_house[p].score)[:top]:
        print(line(pair, one_house[pair], f"  {colours[pair][0]} ~ {colours[pair][1]}"))
    low = sorted((p for p, s in one_house.items() if s.score < threshold), key=lambda p: one_house[p].score)
    print(f"\nOne house, overlaying under {threshold:.2f}, which floorplan matching would miss: {len(low)}")
    for pair in low[:top]:
        extra = f"  {colours[pair][0]} ~ {colours[pair][1]}" if pair in colours else ""
        print(line(pair, one_house[pair], extra))
    different = {**set_apart, **numbers_differ}
    close = sorted((p for p, s in different.items() if s.score >= REPORT_STEPS[0]),
                   key=lambda p: -different[p].score)
    print(f"\nDifferent houses, overlaying at {REPORT_STEPS[0]:.2f} or more (AC-43: identical neighbours, "
          f"one firm's drawing): {len(close)}")
    for pair in close[:top]:
        how = apart.get(pair, "numbers differ")
        firms = " / ".join(agents.get(x) or "agent not known" for x in pair)
        print(line(pair, different[pair], f"  {how}; {firms}"))
    found = sorted((p for p, s in unlabelled.items() if s.score >= threshold), key=lambda p: -unlabelled[p].score)
    print(f"\nCandidates not labelled, at {threshold:.2f} or more, which floorplan-match would store: {len(found)}")
    for pair in found[:top]:
        print(line(pair, unlabelled[pair], f"  ({unlabelled[pair].reason})" if unlabelled[pair].reason else ""))
    _rooms_report(groups, one_house, {**set_apart, **numbers_differ}, unlabelled, apart, agents, threshold, top, line)
    print(f"\nThe setting floorplan.min_overlay is {threshold:.2f}. Look at a pair with: compare <id> <id>.\n")
    return 0


def _rooms_report(groups, one_house, different, unlabelled, apart, agents, threshold: float, top: int, line) -> None:
    """FR-7.22: the labelled pairs by what their plans' rooms say."""
    from db.repositories.matches import rooms_text
    from utils.room_comparison import DIFFERENT, MIRRORED, SAME, UNKNOWN
    verdicts = (SAME, MIRRORED, DIFFERENT, UNKNOWN)
    print("\nThe same pairs by their plans' rooms (kind, floor, dimensions, layout):\n")
    print(f"{'Pairs':<28} {'count':>5} " + " ".join(f"{v:>9}" for v in verdicts) + f" {'rooms':>6}")
    for label, pairs in groups:
        found = [s.rooms for s in pairs.values() if s.rooms is not None]
        counts = Counter(r.verdict for r in found)
        agreeing = sorted(r.rooms for r in found if r.verdict == SAME)
        median = str(agreeing[len(agreeing) // 2]) if agreeing else "-"
        print(f"{label:<28} {len(found):>5} " + " ".join(f"{counts[v]:>9}" for v in verdicts) + f" {median:>6}")
    print("(rooms: the median of rooms that agree, over the pairs judged the same)")

    def with_rooms(pair, s, extra=""):
        said = rooms_text(s.rooms.rooms, s.rooms.verdict) or f"{s.rooms.rooms} rooms agree, unclear"
        return line(pair, s, f"  {said}, {s.rooms.clashes} clash{extra}")

    odd = sorted((p for p, s in one_house.items() if s.rooms and s.rooms.verdict in (MIRRORED, DIFFERENT)),
                 key=lambda p: one_house[p].score)
    print(f"\nOne house, its plans' rooms judged mirrored or different: {len(odd)}")
    for pair in odd[:top]:
        print(with_rooms(pair, one_house[pair]))
    alike = sorted((p for p, s in different.items() if s.rooms and s.rooms.verdict in (SAME, MIRRORED)),
                   key=lambda p: -different[p].rooms.rooms)
    print(f"\nDifferent houses, their plans' rooms the same or mirrored (AC-43, AC-48): {len(alike)}")
    for pair in alike[:top]:
        firms = " / ".join(agents.get(x) or "agent not known" for x in pair)
        print(with_rooms(pair, different[pair], f"; {apart.get(pair, 'numbers differ')}; {firms}"))
    redrawn = sorted((p for p, s in unlabelled.items()
                      if s.rooms and s.rooms.verdict == SAME and s.score < threshold),
                     key=lambda p: -unlabelled[p].rooms.rooms)
    print(f"\nCandidates not labelled, the same by rooms but overlaying under {threshold:.2f} (plans drawn again): "
          f"{len(redrawn)}")
    for pair in redrawn[:top]:
        print(with_rooms(pair, unlabelled[pair]))


# embed-report: the similarities it counts pairs from.
EMBED_STEPS = (0.70, 0.75, 0.80, 0.85, 0.90, 0.95)


async def embed_report(pool, top: int) -> int:
    """FR-7.10: the second photo pair of labelled pairs by the similarity
    of their embeddings, to set the threshold."""
    from db.embedding_matching import candidate_pairs, compare_pairs
    from db.photo_matching import held_back
    from db.repositories.app_settings import load_app_settings
    from db.repositories.embeddings import embedded_listings, marked_apart, same_house_pairs
    from utils.image_embedding import MODEL
    app = await load_app_settings(pool)
    settings = PhotoSettings.from_app(app)
    async with pool.acquire() as conn:
        targets = await embedded_listings(conn, MODEL)
        same, apart = await same_house_pairs(conn, MODEL), await marked_apart(conn, MODEL)
    if not targets:
        print("No photo has an embedding yet: run embed.")
        return 0
    found = await candidate_pairs(pool, targets, app)
    compared = await compare_pairs(pool, {*same, *apart, *found}, settings)

    def tier1_merges(c) -> bool:
        n = len(c.tier1)
        return n >= settings.min_pairs and held_back(None, n, c.tier1_compared, settings) is None

    one_house = {p: compared[p] for p in same if p in compared}
    set_apart = {p: compared[p] for p in apart if p in compared and p not in one_house}
    numbers_differ = {p: compared[p] for p, why in found.items()
                      if why == "different_house_numbers" and p in compared and p not in apart}
    unlabelled = {p: compared[p] for p in found
                  if p in compared and p not in apart and p not in numbers_differ and p not in one_house}
    merges = {p: c for p, c in one_house.items() if tier1_merges(c)}
    short = {p: c for p, c in one_house.items() if p not in merges}
    groups = (("One house, tier 1 merges", merges), ("One house, tier 1 short", short),
              ("Set apart by hand", set_apart), ("Candidates, numbers differ", numbers_differ),
              ("Candidates, not labelled", unlabelled))

    print(f"\nThe second photo pair of each pair of listings by cosine similarity, {len(targets):,} listing(s) "
          f"with embeddings ({MODEL}).\nTwo listings match on embeddings when {settings.min_pairs} photo pairs "
          "pass the threshold (FR-7.10), so the second pair decides.\n'Tier 1 short': fewer than "
          f"{settings.min_pairs} matching pairs, or under {settings.merge_min_share:.0%} of the photos, "
          "so tier 1 does not merge them.")
    for title, value in (("All photos compared", lambda c: c.score),
                         ("Photos tier 1 did not pair: taken again, edited or staged", lambda c: c.fresh_score)):
        print(f"\n{title}\n{'Pairs':<28} {'count':>5} " + " ".join(f"{'>=' + format(x, '.2f'):>6}" for x in EMBED_STEPS)
              + f" {'median':>7}")
        for label, pairs in groups:
            values = sorted(v for v in (value(c) for c in pairs.values()) if v is not None)
            median = f"{values[len(values) // 2]:.2f}" if values else "-"
            print(f"{label:<28} {len(values):>5} " + " ".join(f"{sum(v >= x for v in values):>6}" for x in EMBED_STEPS)
                  + f" {median:>7}")

    different = {**set_apart, **numbers_differ}
    agents = await _agents(pool, {x for pair in different for x in pair})

    def line(pair, c, extra: str = "") -> str:
        return (f"  {pair[0]} ~ {pair[1]}: {_score_text(c.score)} / {_score_text(c.fresh_score)}  "
                f"tier 1 {len(c.tier1)} of {c.tier1_compared}{extra}")

    def apart_text(pair) -> str:
        firms = " / ".join(agents.get(x) or "agent not known" for x in pair)
        return f"  {apart.get(pair, 'numbers differ')}; {firms}"

    def ranked(pairs, value, highest=True):
        scored = [p for p, c in pairs.items() if value(c) is not None]
        return sorted(scored, key=lambda p: (-value(pairs[p]) if highest else value(pairs[p]), p))

    print("\nEach line: the second pair of all photos / of the photos tier 1 did not pair; "
          "tier 1's matching pairs of the photos it compares on the smaller side.")
    print(f"\nOne house, tier 1 short, lowest second pair (tier 2 would miss these): {len(short)} pair(s)")
    for pair in ranked(short, lambda c: c.score, highest=False)[:top]:
        print(line(pair, short[pair]))
    print(f"\nDifferent houses (set apart by hand, or numbers differ), highest second pair of all photos: "
          f"{len(different)} pair(s)")
    for pair in ranked(different, lambda c: c.score)[:top]:
        print(line(pair, different[pair], apart_text(pair)))
    print("\nDifferent houses, highest second pair of the photos tier 1 did not pair:")
    for pair in ranked(different, lambda c: c.fresh_score)[:top]:
        print(line(pair, different[pair], apart_text(pair)))
    print(f"\nCandidates not labelled, highest second pair of all photos: {len(unlabelled)} pair(s)")
    for pair in ranked(unlabelled, lambda c: c.score)[:top]:
        why = found.get(pair)
        print(line(pair, unlabelled[pair], f"  ({why})" if why else ""))

    print()
    for name, value in (("all photos", lambda c: c.score), ("the photos tier 1 did not pair", lambda c: c.fresh_score)):
        highest = max((v for v in (value(c) for c in different.values()) if v is not None), default=None)
        scored = [v for v in (value(c) for c in short.values()) if v is not None]
        if highest is None:
            print(f"No pair of different houses has a second pair of {name} yet.")
        else:
            print(f"Highest pair of different houses, {name}: {highest:.2f}; one-house pairs tier 1 is short on "
                  f"above it: {sum(v > highest for v in scored)} of {len(scored)}.")
    print("Nothing is stored. Look at a pair with: compare <id> <id>.\n")
    return 0


async def _agents(pool, listing_ids) -> Dict[str, Optional[str]]:
    """{listing: its agent's name}."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT l.listing_id, ag.name FROM listings l LEFT JOIN agents ag ON ag.id = l.agent_id
               WHERE l.listing_id = ANY($1::text[])""", list(listing_ids))
    return {r["listing_id"]: r["name"] for r in rows}


def held_back_text(c) -> str:
    """Why photo matching holds a pair for review (db/merge_check.py)."""
    if c.reason == "same_agent":
        return "one agent has both live"
    if c.reason == LOW_SHARE:
        return (f"under {c.settings.merge_min_share:.0%} of the photos match, too few to merge on photos alone, "
                "and no plans whose rooms agree with photos of the rooms that agree")
    if c.reason == "rooms_differ":
        return "their plans' rooms differ"
    if c.reason == "mirrored":
        return "their plans' rooms agree only mirrored: likely neighbours"
    if c.reason == "bedrooms_differ":
        return "their bedroom counts differ"
    return "the house numbers differ"


async def low_share(pool) -> int:
    """FR-7.6: the photo merges the share rule would now hold back."""
    settings = await photo_settings(pool)
    rows = await MatchRepository(pool).low_share_merges(settings.merge_min_share)
    if not rows:
        print(f"No photo merge below {settings.merge_min_share:.0%} is waiting for review.")
        return 0
    print(f"\nPhoto merges below {settings.merge_min_share:.0%} of matching photos, newest first:\n")
    for row in rows:
        print(f"{row['listing_id_a']} ~ {row['listing_id_b']}   "
              f"{share_text(row['photo_matches'] or 0, row['photos_compared'])}, found {fmt_time(row['detected_at'])}")
        for listing_id, side in ((row["listing_id_a"], row["a"]), (row["listing_id_b"], row["b"])):
            side = side if isinstance(side, dict) else json.loads(side)
            print(f"    {listing_id:<11} {(side.get('building') or '-'):<28.28} {side.get('bedrooms') or '?'} bed  "
                  f"{fmt_price(side.get('price')):>10}  {(side.get('status') or 'available'):<14} "
                  f"{side.get('agent') or '(agent not recorded)'} (house {side.get('dwelling_id')})")
    print(f"\nTotal: {len(rows)}. Compare the photos with: manage_photos.py compare <id> <id>. "
          "Same house: manage_dwellings.py confirm <id> <id>. Different houses: manage_dwellings.py reject <id> <id>")
    return 0


async def report(pool) -> int:
    """Phase 7 measurement: of the matched pairs, how many have at least
    the minimum of matching photo pairs."""
    settings = await photo_settings(pool)
    repo = PhotoRepository(pool)
    linked = await repo.linked_pairs()
    if not linked:
        print("No matched pairs yet.")
        return 0
    ids = {x for row in linked for x in (row["listing_id_a"], row["listing_id_b"])}
    async with pool.acquire() as conn:
        hashes = await hashes_for(conn, ids)
        frequent = await frequent_hashes(conn, [p["phash"] for ps in hashes.values() for p in ps],
                                         settings.frequent_after)
    groups = {}
    for row in linked:
        group = groups.setdefault((row["confidence"], row["match_basis"]), Counter())
        group["pairs"] += 1
        a = usable_photos(hashes.get(row["listing_id_a"], []), frequent, settings).photos
        b = usable_photos(hashes.get(row["listing_id_b"], []), frequent, settings).photos
        if not a or not b:
            continue
        group["with_photos"] += 1
        if len(photo_pairs(a, b, settings.max_distance)) >= settings.min_pairs:
            group["confirmed"] += 1
    print(f"\n{'Pairs':<24} {'count':>6} {'photos both':>12} {'confirmed':>10} {'share':>7}")
    for (confidence, basis), g in sorted(groups.items()):
        share = f"{g['confirmed'] / g['with_photos']:.0%}" if g["with_photos"] else "-"
        print(f"{confidence + ' by ' + basis:<24} {g['pairs']:>6} {g['with_photos']:>12} {g['confirmed']:>10} {share:>7}")
    print("\nshare = confirmed by photos / pairs with photos on both sides. A low share for POSSIBLE by "
          "LOCATION is the case for tier 2 (#166).\n")
    return 0


async def match(pool, listing_ids: Optional[List[str]], apply: bool) -> int:
    repo = PhotoRepository(pool)
    targets = listing_ids or await repo.hashed_listings()
    settings = await photo_settings(pool)
    stats, seen, found = {}, {}, Counter()
    for listing_id in targets:
        for m in await match_photos(pool, listing_id, settings, apply=apply, stats=stats):
            pair = tuple(sorted((m.listing_id, m.other_listing_id)))
            if pair in seen:
                continue
            seen[pair] = m
            found[m.basis if m.basis == PHOTO_EMBEDDING else m.confidence] += 1
            note = f" ({m.reason})" if m.reason else ""
            done = (" stored" + (f", house {m.dwelling_id}" if m.dwelling_id else "")) if m.stored else ""
            print(f"  {pair[0]} ~ {pair[1]}: {match_text(m)}{note}{done}")

    candidates, with_photos = stats.get("candidates", {}), stats.get("with_photos", {})
    print(f"\n{len(targets)} listing(s) compared: {len(candidates)} candidate pair(s), "
          f"{len(with_photos)} with photos on both sides.")
    print(f"  {'':<26} {'candidates':>10} {'with photos':>12} {'MATCH':>6} {'POSSIBLE':>9} {'tier 2':>7}")
    for band, label in ((NEAR, "same address or ~35 m"), (WIDE, f"35 to {settings.wide_metres:g} m, same street")):
        in_band = [m for pair, m in seen.items() if candidates.get(pair) == band]
        tier1 = [m for m in in_band if m.basis != PHOTO_EMBEDDING]
        print(f"  {label:<26} {sum(1 for b in candidates.values() if b == band):>10} "
              f"{sum(1 for b in with_photos.values() if b == band):>12} "
              f"{sum(1 for m in tier1 if m.confidence == 'MATCH'):>6} "
              f"{sum(1 for m in tier1 if m.confidence == 'POSSIBLE'):>9} "
              f"{sum(1 for m in in_band if m.basis == PHOTO_EMBEDDING):>7}")
    print(f"Photo matches: {found['MATCH']} MATCH, {found['POSSIBLE']} POSSIBLE, "
          f"{found[PHOTO_EMBEDDING]} POSSIBLE by tier 2 (at {settings.min_similarity:.2f} or more, for review)."
          + ("" if apply else " Dry run: nothing stored; add --apply to store and merge."))
    return 0


def match_text(m) -> str:
    """One match for the match command: tier 1's share and verdict, or
    tier 2's score of the photos tier 1 did not pair (FR-7.11)."""
    if m.basis == PHOTO_EMBEDDING:
        return (f"{share_text(len(m.pairs), m.compared)} by tier 1; tier 2 {m.room_photos:.2f} on the photos "
                f"tier 1 did not pair -> POSSIBLE by PHOTO_EMBEDDING")
    return f"{share_text(len(m.pairs), m.compared)} -> {m.confidence}"


FLOORPLAN_PAUSE_SECONDS = (2.0, 4.0)
# What a page fetch for the floorplans found.
READ, NOT_READ = "read", "not_read"


async def _page_floorplans(session, listing_id: str) -> Tuple[str, Optional[List[str]]]:
    """(outcome, floorplan URLs) from the listing's page: READ with the
    URLs ([] for none), or NOT_READ with the reason and None. A removed
    listing's page comes with HTTP 410 and is read too."""
    import aiohttp

    from workers.freshness_audit import read_listing_page
    url = f"https://www.rightmove.co.uk/properties/{listing_id}"
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as response:
            if response.status not in (200, 410):
                return f"HTTP {response.status}", None
            html = await response.text()
    except (asyncio.TimeoutError, aiohttp.ClientError) as e:
        return type(e).__name__, None
    page = read_listing_page(html)
    if page is None or page.floorplans is None:
        return "no floorplan list on the page", None
    return READ, page.floorplans


async def floorplans(pool, listing_ids: Optional[List[str]], limit: Optional[int], dry_run: bool,
                     fetch=None, pause: Tuple[float, float] = FLOORPLAN_PAUSE_SECONDS) -> int:
    """FR-7.15: read listings' floorplans from their pages and queue a
    floorplan task for those not stored. fetch(listing_id) returns what
    _page_floorplans() does; tests pass their own."""
    from workers.task_queue import trigger_floorplan_download

    async with pool.acquire() as conn:
        ids = listing_ids or await to_backfill(conn, limit)
    if not ids:
        print("No listing is waiting for its floorplans.")
        return 0
    print(f"Reading the floorplans of {len(ids)} listing(s){' (dry run)' if dry_run else ''}:")

    async def run_all(fetch):
        counts = Counter()
        for n, listing_id in enumerate(ids):
            if n and pause[1] > 0:
                await asyncio.sleep(random.uniform(*pause))
            outcome, urls = await fetch(listing_id)
            if outcome != READ:
                counts["not read"] += 1
                print(f"  {listing_id:<11} not read: {outcome}")
                continue
            if not urls:
                counts["no floorplan"] += 1
                print(f"  {listing_id:<11} no floorplan")
                continue
            async with pool.acquire() as conn:
                new = await new_urls(conn, listing_id, urls)
            if not new:
                counts["stored already"] += 1
                print(f"  {listing_id:<11} {len(urls)} floorplan(s), stored already")
                continue
            if not dry_run:
                await trigger_floorplan_download(listing_id, new)
            counts["queued"] += 1
            print(f"  {listing_id:<11} {len(new)} floorplan(s) {'to queue' if dry_run else 'queued'}")
        return counts

    if fetch is None:
        import aiohttp

        from workers.freshness_audit import BROWSER_UA
        headers = {"User-Agent": BROWSER_UA, "Accept": "text/html,application/xhtml+xml"}
        async with aiohttp.ClientSession(headers=headers) as session:
            counts = await run_all(lambda listing_id: _page_floorplans(session, listing_id))
    else:
        counts = await run_all(fetch)

    queued = "to queue" if dry_run else "queued"
    print(f"\nListings: {counts['queued']} {queued}, {counts['stored already']} stored already, "
          f"{counts['no floorplan']} with no floorplan, {counts['not read']} not read.")
    if counts["queued"] and not dry_run:
        print("The worker stores them as it takes the tasks: listing_floorplans shows them.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    b = sub.add_parser("backfill", help="fingerprint the photos already in MinIO")
    b.add_argument("--listing", action="append", help="only this listing; may be repeated")
    b.add_argument("--all", action="store_true", help="hash every listing again")
    b.add_argument("--limit", type=int, help="at most this many listings")

    w = sub.add_parser("whitest", help="the images with the highest white share")
    w.add_argument("--top", type=int, default=30)
    w.add_argument("--save", help="copy the images to this folder")

    c = sub.add_parser("compare", help="two listings' photos side by side")
    c.add_argument("listing_id")
    c.add_argument("other_listing_id")

    sub.add_parser("report", help="the share of matched pairs that photos confirm")

    m = sub.add_parser("match", help="run photo matching on listings with hashes")
    m.add_argument("--listing", action="append", help="only this listing; may be repeated")
    m.add_argument("--apply", action="store_true", help="store the matches and merge the houses")

    sub.add_parser("low-share", help="photo merges below the share now needed, to review")

    fw = sub.add_parser("floorplan-walls", help="make the wall maps of stored floorplans")
    fw.add_argument("--all", action="store_true", help="make every map again")
    fw.add_argument("--limit", type=int, help="at most this many plans")

    em = sub.add_parser("embed", help="embed stored photos for tier 2 photo matching")
    em.add_argument("--listing", action="append", help="only this listing; may be repeated")
    em.add_argument("--limit", type=int, help="at most this many listings")
    em.add_argument("--dry-run", action="store_true", help="count the photos, embed none")

    fo = sub.add_parser("floorplan-rooms", help="read the rooms of stored floorplans")
    fo.add_argument("--all", action="store_true", help="read every plan again")
    fo.add_argument("--limit", type=int, help="at most this many plans")
    fo.add_argument("--dry-run", action="store_true", help="read the plans, store nothing")

    fg = sub.add_parser("floorplan-graphs", help="read which rooms of stored floorplans open into which")
    fg.add_argument("--listing", action="append", help="only this listing's plans, read again; may be repeated")
    fg.add_argument("--all", action="store_true", help="read every plan again")
    fg.add_argument("--limit", type=int, help="at most this many plans")
    fg.add_argument("--dry-run", action="store_true", help="read the plans, store nothing")

    fa = sub.add_parser("floorplan-areas", help="read the floor area of stored floorplans")
    which = fa.add_mutually_exclusive_group()
    which.add_argument("--all", action="store_true", help="read every plan again")
    which.add_argument("--without-total", action="store_true",
                       help="read again the plans that gave no total, only their rooms' sum or nothing")
    which.add_argument("--garage-unknown", action="store_true",
                       help="read again the plans with a garage whose total may or may not count it")
    fa.add_argument("--limit", type=int, help="at most this many plans")
    fa.add_argument("--dry-run", action="store_true", help="read the plans, store nothing")

    fm = sub.add_parser("floorplan-match", help="run floorplan matching on listings with a wall map")
    fm.add_argument("--listing", action="append", help="only this listing; may be repeated")
    fm.add_argument("--apply", action="store_true", help="store the floorplan matches as POSSIBLE")

    fr = sub.add_parser("floorplan-report", help="how well the plans of labelled pairs overlay")
    fr.add_argument("--top", type=int, default=15, help="pairs listed in each section")
    fr.add_argument("--no-colours", action="store_true", help="do not read the plans to tell colour from b/w")

    er = sub.add_parser("embed-report", help="how similar the photos of labelled pairs are, for tier 2")
    er.add_argument("--top", type=int, default=15, help="pairs listed in each section")

    f = sub.add_parser("floorplans", help="read the floorplans of listings scraped before they were read")
    f.add_argument("--listing", action="append", help="only this listing; may be repeated")
    f.add_argument("--limit", type=int, help="at most this many listings")
    f.add_argument("--dry-run", action="store_true", help="read the pages, queue nothing")
    return parser


async def run(args) -> int:
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    try:
        listings = [parse_listing_id(x) for x in getattr(args, "listing", None) or []] or None
        if args.command == "backfill":
            if args.limit is not None and args.limit < 1:
                raise UsageError("--limit must be at least 1")
            return await backfill(pool, listings, args.all, args.limit)
        if args.command == "whitest":
            return await whitest(pool, args.top, args.save)
        if args.command == "compare":
            return await compare(pool, parse_listing_id(args.listing_id), parse_listing_id(args.other_listing_id))
        if args.command == "report":
            return await report(pool)
        if args.command == "low-share":
            return await low_share(pool)
        if args.command == "floorplan-walls":
            if args.limit is not None and args.limit < 1:
                raise UsageError("--limit must be at least 1")
            return await floorplan_walls(pool, args.all, args.limit)
        if args.command == "embed":
            if args.limit is not None and args.limit < 1:
                raise UsageError("--limit must be at least 1")
            return await embed(pool, listings, args.limit, args.dry_run)
        if args.command == "floorplan-areas":
            if args.limit is not None and args.limit < 1:
                raise UsageError("--limit must be at least 1")
            return await floorplan_areas(pool, args.all, args.limit, args.dry_run, args.without_total,
                                         args.garage_unknown)
        if args.command == "floorplan-rooms":
            if args.limit is not None and args.limit < 1:
                raise UsageError("--limit must be at least 1")
            return await floorplan_rooms(pool, args.all, args.limit, args.dry_run)
        if args.command == "floorplan-graphs":
            if args.limit is not None and args.limit < 1:
                raise UsageError("--limit must be at least 1")
            return await floorplan_graphs(pool, listings, args.all, args.limit, args.dry_run)
        if args.command == "floorplan-match":
            return await floorplan_match(pool, listings, args.apply)
        if args.command == "floorplan-report":
            if args.top < 1:
                raise UsageError("--top must be at least 1")
            return await floorplan_report(pool, args.top, not args.no_colours)
        if args.command == "embed-report":
            if args.top < 1:
                raise UsageError("--top must be at least 1")
            return await embed_report(pool, args.top)
        if args.command == "floorplans":
            if args.limit is not None and args.limit < 1:
                raise UsageError("--limit must be at least 1")
            return await floorplans(pool, listings, args.limit, args.dry_run)
        return await match(pool, listings, args.apply)
    finally:
        await pool.close()


def main() -> int:
    from utils.logging_config import setup_logging
    os.environ["LOG_LEVEL"] = "WARNING"
    setup_logging()

    args = build_parser().parse_args()
    try:
        return asyncio.run(run(args))
    except UsageError as e:
        print(f"Error: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
