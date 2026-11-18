"""
Photo Matching CLI (FR-7.2, FR-7.13, phase 7)

Usage:
    python manage_photos.py backfill [--listing ID ...] [--all] [--limit N]
    python manage_photos.py whitest [--top 30] [--save DIR]
    python manage_photos.py compare <listing_id> <other_listing_id>
    python manage_photos.py report
    python manage_photos.py match [--listing ID ...] [--apply]

backfill  fingerprint the photos already in MinIO: a perceptual hash and
          the share of near-white pixels per image. By default only
          listings whose stored keys are not all hashed yet, so a run that
          stops can be started again; --all hashes everything again.
whitest   the images with the highest white share, and how many images
          reach each share. With --save, copies them to DIR to look at:
          floorplans and sketches should be among them, and the share they
          start from sets WHITE_CANVAS_SHARE (db/repositories/photos.py).
compare   two listings' photos side by side: the matching pairs, what was
          left out, and what photo matching would store for the pair.
report    the share of matched pairs (listing_matches) that photos
          confirm, by confidence and basis.
match     run photo matching on every listing with hashes, or on the given
          ones. A dry run unless --apply: --apply stores the matches and
          merges the houses.

Run inside the worker container on the VPS, where MinIO is reachable:
    dc run --rm --no-deps postgres_worker python manage_photos.py backfill
"""
import argparse
import asyncio
import os
import sys
from collections import Counter
from pathlib import Path
from typing import List, Optional

import asyncpg

from db.config import DB_CONFIG
from db.photo_matching import PhotoSettings, compare_listings, match_photos, photo_pairs, usable_photos
from db.repositories.photos import PhotoRepository, frequent_hashes, hashes_for
from manage_watchlist import UsageError, parse_listing_id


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


async def backfill(pool, listing_ids: Optional[List[str]], everything: bool, limit: Optional[int]) -> int:
    from utils.photo_fingerprint import fingerprint
    repo = PhotoRepository(pool)
    stored = await repo.stored_images(listing_ids)
    hashed = {} if everything else await repo.hashed_keys(listing_ids)
    todo = [x for x in sorted(stored) if everything or set(stored[x]) != hashed.get(x, set())]
    if limit is not None:
        todo = todo[:limit]
    print(f"{len(stored)} listing(s) with stored images; {len(todo)} to hash.")
    if not todo:
        return 0

    client, bucket = _minio()
    totals = Counter()
    for done, listing_id in enumerate(todo, 1):
        rows = []
        for key in stored[listing_id]:
            try:
                result = fingerprint(_read_object(client, bucket, key))
            except Exception as e:
                totals["failed"] += 1
                print(f"  {listing_id} {key}: {type(e).__name__}: {e}")
                continue
            rows.append((key, result.phash, result.white_ratio))
        count, removed = await repo.store(listing_id, rows)
        totals["images"] += count
        totals["removed"] += removed
        totals["listings"] += 1
        if done % 50 == 0 or done == len(todo):
            print(f"  {done}/{len(todo)} listings, {totals['images']} images hashed, {totals['failed']} failed")
    print(f"Done: {totals['listings']} listing(s), {totals['images']} image(s) hashed, "
          f"{totals['failed']} could not be read, {totals['removed']} old row(s) removed.")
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
    print(f"  Matching pairs (at most {PhotoSettings().max_distance} bits apart): {len(c.pairs)}")
    for key_a, key_b, bits in c.pairs:
        print(f"    {Path(key_a).name:<8} = {Path(key_b).name:<8} {bits} bit(s)")
    if c.would_store == "MATCH":
        print("  Photo matching would store a MATCH by PHOTO_HASH and merge the houses.")
    elif c.would_store == "POSSIBLE":
        print("  Photo matching would store a POSSIBLE by PHOTO_HASH for review: the house numbers differ.")
    else:
        print("  Photo matching would store nothing for this pair.")
    print()
    return 0


async def report(pool) -> int:
    """Phase 7 measurement: of the matched pairs, how many have at least
    the minimum of matching photo pairs."""
    settings = PhotoSettings()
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
    stats, seen, found = {}, set(), Counter()
    for listing_id in targets:
        for m in await match_photos(pool, listing_id, apply=apply, stats=stats):
            pair = tuple(sorted((m.listing_id, m.other_listing_id)))
            if pair in seen:
                continue
            seen.add(pair)
            found[m.confidence] += 1
            note = f" ({m.reason})" if m.reason else ""
            done = (" stored" + (f", house {m.dwelling_id}" if m.dwelling_id else "")) if m.stored else ""
            print(f"  {pair[0]} ~ {pair[1]}: {len(m.pairs)} photo pair(s) -> {m.confidence}{note}{done}")
    print(f"\n{len(targets)} listing(s) compared, {stats.get('candidates', 0)} candidate pair(s) "
          f"(each counted from both sides), {stats.get('with_photos', 0)} with photos on both sides.")
    print(f"Photo matches: {found['MATCH']} MATCH, {found['POSSIBLE']} POSSIBLE."
          + ("" if apply else " Dry run: nothing stored; add --apply to store and merge."))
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
