"""
Photo Matching CLI (FR-7.2, FR-7.13, FR-7.15, FR-7.16, phases 7 and 8)

Usage:
    python manage_photos.py backfill [--listing ID ...] [--all] [--limit N]
    python manage_photos.py whitest [--top 30] [--save DIR]
    python manage_photos.py compare <listing_id> <other_listing_id>
    python manage_photos.py report
    python manage_photos.py match [--listing ID ...] [--apply]
    python manage_photos.py low-share
    python manage_photos.py floorplans [--listing ID ...] [--limit N] [--dry-run]
    python manage_photos.py floorplan-walls [--all] [--limit N]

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
          then how well their floorplans' wall lines overlay (FR-7.16).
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
          merges the houses. Ends with the candidate pairs and matches by
          distance: pins within 35 m, and 35 to 200 m on the same street.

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
from typing import Dict, List, Optional, Tuple

import asyncpg

from db.config import DB_CONFIG
from db.photo_matching import (
    LOW_SHARE, NEAR, WIDE, compare_listings, match_photos, photo_pairs, photo_settings, usable_photos,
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
          + (f"; blocked: {c.blocked}" if c.blocked else ""))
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
    if c.would_store == "MATCH":
        print("  Photo matching would store a MATCH by PHOTO_HASH and merge the houses.")
    elif c.would_store == "POSSIBLE":
        print(f"  Photo matching would store a POSSIBLE by PHOTO_HASH for review: {held_back_text(c)}.")
    else:
        print("  Photo matching would store nothing for this pair.")
    await _compare_floorplans(pool, listing_a, listing_b)
    print()
    return 0


async def _compare_floorplans(pool, listing_a: str, listing_b: str) -> None:
    """FR-7.16: how well each plan of one listing overlays each of the
    other's, by their wall lines: 1.00 is the same drawing."""
    from db.repositories.floorplans import walls_for
    from utils.floorplan_walls import overlay, wall_share
    async with pool.acquire() as conn:
        plans = await walls_for(conn, [listing_a, listing_b])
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


def held_back_text(c) -> str:
    if c.reason == "same_agent":
        return "one agent has both live"
    if c.reason == LOW_SHARE:
        return (f"under {c.settings.merge_min_share:.0%} of the photos match, too few to merge on photos alone "
                "until tier 2 checks the rooms")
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
            found[m.confidence] += 1
            note = f" ({m.reason})" if m.reason else ""
            done = (" stored" + (f", house {m.dwelling_id}" if m.dwelling_id else "")) if m.stored else ""
            print(f"  {pair[0]} ~ {pair[1]}: {share_text(len(m.pairs), m.compared)} -> {m.confidence}{note}{done}")

    candidates, with_photos = stats.get("candidates", {}), stats.get("with_photos", {})
    print(f"\n{len(targets)} listing(s) compared: {len(candidates)} candidate pair(s), "
          f"{len(with_photos)} with photos on both sides.")
    print(f"  {'':<26} {'candidates':>10} {'with photos':>12} {'MATCH':>6} {'POSSIBLE':>9}")
    for band, label in ((NEAR, "same address or ~35 m"), (WIDE, f"35 to {settings.wide_metres:g} m, same street")):
        in_band = [m for pair, m in seen.items() if candidates.get(pair) == band]
        print(f"  {label:<26} {sum(1 for b in candidates.values() if b == band):>10} "
              f"{sum(1 for b in with_photos.values() if b == band):>12} "
              f"{sum(1 for m in in_band if m.confidence == 'MATCH'):>6} "
              f"{sum(1 for m in in_band if m.confidence == 'POSSIBLE'):>9}")
    print(f"Photo matches: {found['MATCH']} MATCH, {found['POSSIBLE']} POSSIBLE."
          + ("" if apply else " Dry run: nothing stored; add --apply to store and merge."))
    return 0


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
