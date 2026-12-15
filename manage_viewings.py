"""
Viewings and findings CLI (FR-11.1 to FR-11.3, FR-11.6)

A viewing and its findings belong to the house (dwelling); any listing ID
of the house, or its Rightmove URL, names it. Photos are best uploaded
through the API (POST /api/viewings/{id}/photos); --photos and photos
take a folder this process can read, such as /app/viewings_inbox in the
worker container.

Usage:
    python manage_viewings.py add <listing_id> --date 2026-12-13 [--who TEXT] [--impression go_on|maybe|no]
                                  [--notes TEXT] [--photos FOLDER]
    python manage_viewings.py photos <viewing_id> FOLDER
    python manage_viewings.py show <listing_id>
    python manage_viewings.py finding <listing_id> --category damp --severity moderate --description TEXT
                                      [--room bathroom] [--fix TEXT] [--cost 300-800] [--specialist TEXT]
                                      [--optional] [--status open] [--viewing ID] [--photo NAME_OR_ID ...]
    python manage_viewings.py change <finding_id> [--category ...] [--severity ...] [--description ...]
                                     [--room ...] [--fix ...] [--cost ...] [--specialist ...]
                                     [--optional yes|no] [--status ...] [--viewing ID] [--photo NAME_OR_ID ...]
    python manage_viewings.py dismiss <finding_id>
    python manage_viewings.py import <listing_id> FILE.json [--viewing ID] [--dry-run]

add       record a viewing of the house, booked through the listing, and
          upload a folder of its photos with the time each was taken. A
          viewing of the house on that date is used again, so the same
          command run twice stores nothing new.
photos    upload a folder to a viewing; a file name it holds is skipped.
show      the house's viewings and findings, and its refurbishment
          estimate: the open and confirmed findings' costs, optional ones
          left out, provisional while one is serious, waits for a
          specialist, or has no cost.
finding   record a finding: category damp, cracks, roof, heating,
          electrics, plumbing, windows, asbestos, garden_fences, trees,
          layout or other; severity cosmetic, moderate, serious or
          deal_breaker; --cost 500, 300-800 or 1.5k-3k; --photo a photo's
          file name or id, as often as needed.
change    change a finding's fields and add photos to it; "-" clears a
          text field.
dismiss   mark a finding dismissed: it stays listed and is not counted.
import    add the findings of an assessment file (README: "Importing
          findings") in one go: all of them or, on any error, none. A
          finding the house holds already is skipped, so a file imported
          again adds nothing.
"""
import argparse
import asyncio
import json
import os
import re
import sys
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import asyncpg

from db.config import DB_CONFIG
from db.repositories.dwellings import DwellingRepository
from db.repositories.viewings import (
    CATEGORIES, IMPRESSIONS, SEVERITIES, STATUSES, NoHouse, ViewingRepository, findings_from_json,
)
from manage_dwellings import fmt_dwelling
from manage_watchlist import UsageError, fmt_time, parse_listing_id
from utils.floorplan_rooms import KINDS as ROOM_KINDS
from utils.viewing_photos import VIEWING_BUCKET, ensure_private_bucket, photo_files, upload_photos

_TEXT_FIELDS = ("description", "fix", "specialist")


def parse_cost(text: Optional[str]) -> Tuple[Optional[int], Optional[int]]:
    """'500', '300-800', '£1,500-£3,000' or '1.5k-3k' as (low, high)."""
    if text is None:
        return None, None

    def amount(part: str) -> int:
        part = part.strip().lower().replace("£", "").replace(",", "")
        match = re.fullmatch(r"(\d+(?:\.\d+)?)(k?)", part)
        if not match:
            raise UsageError(f"Not a cost: {text!r}: give 500, 300-800 or 1.5k-3k")
        return round(float(match.group(1)) * (1000 if match.group(2) else 1))

    parts = text.split("-")
    if len(parts) > 2:
        raise UsageError(f"Not a cost: {text!r}: give 500, 300-800 or 1.5k-3k")
    low, high = amount(parts[0]), amount(parts[-1])
    if high < low:
        raise UsageError(f"A cost runs from its low figure to its high one: {text!r}")
    return low, high


def parse_photo(text: str):
    """A photo's id, or its file name."""
    return int(text) if text.isdigit() else text


def fmt_cost(low: Optional[int], high: Optional[int]) -> str:
    if low is None and high is None:
        return "cost not known"
    return f"£{low:,}" if low == high else f"£{low:,}–£{high:,}"


def fmt_finding(f: Dict, names: Dict[int, str]) -> List[str]:
    tags = [f["status"], f["severity"], f["category"]] + ([f["room_kind"]] if f["room_kind"] else [])
    optional = ", optional" if f["optional"] else ""
    lines = [f"    #{f['id']:<5} {' · '.join(tags)}{optional}   {fmt_cost(f['cost_low'], f['cost_high'])}",
             f"           {f['description']}"]
    if f["fix"]:
        lines.append(f"           fix: {f['fix']}")
    if f["specialist"]:
        lines.append(f"           ask first: {f['specialist']}")
    if f["photo_ids"]:
        lines.append(f"           photos: {', '.join(names.get(i, str(i)) for i in f['photo_ids'])}")
    return lines


def fmt_estimate(e: Dict) -> List[str]:
    """The refurbishment estimate (FR-11.4, FR-11.5) as show prints it."""
    if not e["findings"]:
        return ["  Estimate: nothing counted (no open or confirmed finding that is not optional)."]
    mark = ", PROVISIONAL" if e["provisional"] else ""
    lines = [f"  Estimate: {fmt_cost(e['low'], e['high'])} from {e['findings']} finding(s){mark}"]
    lines += [f"    {why}" for why in e["why"]]
    return lines


def _minio():
    from workers.minio_config import get_minio_client    # needs MinIO's credentials
    client = get_minio_client()
    ensure_private_bucket(client, VIEWING_BUCKET)
    return client


async def _upload(repo: ViewingRepository, viewing: Dict, folder: Path) -> int:
    if not photo_files(folder):
        print(f"  No photos in {folder} (JPEG, PNG, WebP or HEIC).")
        return 1
    result = await upload_photos(repo, _minio(), VIEWING_BUCKET, viewing, folder)
    print(f"  Photos: {len(result.stored)} stored, {len(result.skipped)} held already, {len(result.failed)} failed"
          + (f"; {len(result.undated)} without a time" if result.undated else ""))
    for name, why in result.failed:
        print(f"    {name}: {why}")
    return 1 if result.failed else 0


def _folder(text: str) -> Path:
    folder = Path(text)
    if not folder.is_dir():
        raise UsageError(f"Not a folder: {text}")
    return folder


async def add(pool, listing_id: str, viewed_on: date, who: Optional[str], impression: Optional[str],
              notes: Optional[str], photos: Optional[str]) -> int:
    folder = _folder(photos) if photos else None
    repo = ViewingRepository(pool)
    same_day = [v for v in await repo.viewings(listing_id) if v["viewed_on"] == viewed_on]
    if same_day:
        viewing = same_day[0]
        print(f"Viewing {viewing['id']} of house {viewing['dwelling_id']} on {viewed_on} is recorded already: "
              f"adding the photos to it.")
    else:
        viewing = await repo.add_viewing(listing_id, viewed_on, who, impression, notes)
        print(f"Viewing {viewing['id']} of house {viewing['dwelling_id']} on {viewed_on}, "
              f"booked through {listing_id}.")
    return await _upload(repo, viewing, folder) if folder else 0


async def photos(pool, viewing_id: int, folder_text: str) -> int:
    folder = _folder(folder_text)
    repo = ViewingRepository(pool)
    viewing = await repo.viewing(viewing_id)
    if viewing is None:
        print(f"No viewing {viewing_id}.")
        return 1
    print(f"Viewing {viewing_id} of house {viewing['dwelling_id']}:")
    return await _upload(repo, viewing, folder)


async def show(pool, listing_id: str) -> int:
    repo = ViewingRepository(pool)
    house = await DwellingRepository(pool).for_listing(listing_id)
    if house is None:
        print(f"Listing {listing_id} has no dwelling yet: it gets one at its first live scrape.")
        return 1
    viewings = await repo.viewings(listing_id)
    findings = await repo.findings(listing_id)
    names = {}
    for v in viewings:
        names.update({p["id"]: p["image_key"].rsplit("/", 1)[-1] for p in await repo.photos(v["id"])})

    print(f"\nHouse {house['id']}: {fmt_dwelling(await DwellingRepository(pool).get(house['id']))}")
    print("  Viewings:" if viewings else "  No viewings.")
    for v in viewings:
        bits = [str(v["viewed_on"]), f"via {v['listing_id']}" if v["listing_id"] else None,
                v["impression"], f"{v['photos']} photo(s)", v["attendees"]]
        print(f"    #{v['id']:<5} " + "   ".join(b for b in bits if b))
        if v["notes"]:
            print(f"           {v['notes']}")
    print("  Findings:" if findings else "  No findings.")
    for f in findings:
        for line in fmt_finding(f, names):
            print(line)
    if findings:
        for line in fmt_estimate(await repo.estimate(listing_id)):
            print(line)
    return 0


async def finding(pool, listing_id: str, args) -> int:
    low, high = parse_cost(args.cost)
    row = await ViewingRepository(pool).add_finding(
        listing_id, category=args.category, severity=args.severity, description=args.description,
        fix=args.fix, cost_low=low, cost_high=high, specialist=args.specialist, optional=args.optional,
        status=args.status, room_kind=args.room, viewing_id=args.viewing,
        photos=[parse_photo(p) for p in args.photo or []])
    print(f"Finding {row['id']} recorded on house {row['dwelling_id']}.")
    return 0


async def change(pool, finding_id: int, args) -> int:
    changes = {}
    for field, option in (("category", "category"), ("severity", "severity"), ("status", "status"),
                          ("room_kind", "room"), ("viewing_id", "viewing"),
                          ("description", "description"), ("fix", "fix"), ("specialist", "specialist")):
        value = getattr(args, option)
        if value is not None:
            changes[field] = None if value == "-" and field in _TEXT_FIELDS + ("room_kind",) else value
    if changes.get("description", "") is None:
        raise UsageError("A finding keeps its description")
    if args.cost is not None:
        changes["cost_low"], changes["cost_high"] = (None, None) if args.cost == "-" else parse_cost(args.cost)
    if args.optional is not None:
        changes["optional"] = args.optional == "yes"
    photos_given = [parse_photo(p) for p in args.photo or []]
    if not changes and not photos_given:
        raise UsageError("Nothing to change: give a field to set, or --photo")
    row = await ViewingRepository(pool).update_finding(finding_id, photos=photos_given, **changes)
    if row is None:
        print(f"No finding {finding_id}.")
        return 1
    print(f"Finding {finding_id} changed: {row['status']}, {row['severity']}, "
          f"{fmt_cost(row['cost_low'], row['cost_high'])}.")
    return 0


async def dismiss(pool, finding_id: int) -> int:
    row = await ViewingRepository(pool).update_finding(finding_id, status="dismissed")
    if row is None:
        print(f"No finding {finding_id}.")
        return 1
    print(f"Finding {finding_id} dismissed: listed, not counted.")
    return 0


async def import_file(pool, listing_id: str, path: str, viewing: Optional[int], dry_run: bool) -> int:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise UsageError(f"No file {path}")
    except json.JSONDecodeError as e:
        raise UsageError(f"{path} is not JSON: {e}")
    file_viewing, findings = findings_from_json(doc)
    result = await ViewingRepository(pool).import_findings(listing_id, findings, viewing or file_viewing, dry_run)
    verb = "would add" if dry_run else "added"
    print(f"{len(findings)} finding(s) in {path}: {verb} {len(result['added'])}, "
          f"{len(result['skipped'])} held already.")
    for f in result["added"]:
        print(f"  {'-' if dry_run else '#' + str(f['id'])}  {f['severity']} {f['category']}: {f['description']}")
    for f in result["skipped"]:
        print(f"  held: {f['category']}: {f['description']}")
    if dry_run:
        print("Dry run: nothing stored.")
    return 0


def _finding_options(parser, change: bool = False) -> None:
    keep = " (- clears it)" if change else ""
    parser.add_argument("--category", choices=CATEGORIES, required=not change)
    parser.add_argument("--severity", choices=SEVERITIES, required=not change)
    parser.add_argument("--description", required=not change, help="what was seen")
    parser.add_argument("--room", metavar="KIND", choices=ROOM_KINDS + (("-",) if change else ()),
                        help="the room: " + ", ".join(ROOM_KINDS) + keep)
    parser.add_argument("--fix", help="the work it needs" + keep)
    parser.add_argument("--cost", help="500, 300-800 or 1.5k-3k" + keep)
    parser.add_argument("--specialist", help="who must look first, e.g. structural engineer" + keep)
    parser.add_argument("--status", choices=STATUSES, default=None if change else "open")
    parser.add_argument("--viewing", type=int, help="the viewing it was found on")
    parser.add_argument("--photo", action="append", metavar="NAME_OR_ID",
                        help="a photo that shows it, by file name or id; repeat for more")
    if change:
        parser.add_argument("--optional", choices=("yes", "no"), help="listed but not counted in the estimate")
    else:
        parser.add_argument("--optional", action="store_true", help="listed but not counted in the estimate")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Viewings of a house and what they found (FR-11)",
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    a = sub.add_parser("add", help="record a viewing, with a folder of its photos")
    a.add_argument("listing_id")
    a.add_argument("--date", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    a.add_argument("--who", help="who went")
    a.add_argument("--impression", choices=IMPRESSIONS)
    a.add_argument("--notes")
    a.add_argument("--photos", metavar="FOLDER", help="a folder of the viewing's photos")

    p = sub.add_parser("photos", help="upload a folder of photos to a viewing")
    p.add_argument("viewing_id", type=int)
    p.add_argument("folder")

    s = sub.add_parser("show", help="the house's viewings and findings")
    s.add_argument("listing_id")

    f = sub.add_parser("finding", help="record a finding on the house")
    f.add_argument("listing_id")
    _finding_options(f)

    c = sub.add_parser("change", help="change a finding")
    c.add_argument("finding_id", type=int)
    _finding_options(c, change=True)

    d = sub.add_parser("dismiss", help="dismiss a finding")
    d.add_argument("finding_id", type=int)

    i = sub.add_parser("import", help="add the findings of an assessment file")
    i.add_argument("listing_id")
    i.add_argument("file")
    i.add_argument("--viewing", type=int, help="the viewing of findings that name none")
    i.add_argument("--dry-run", action="store_true", help="check the file and the photos, store nothing")
    return parser


async def run(args) -> int:
    pool = await asyncpg.create_pool(**DB_CONFIG, min_size=1, max_size=2)
    try:
        if args.command == "photos":
            return await photos(pool, args.viewing_id, args.folder)
        if args.command == "change":
            return await change(pool, args.finding_id, args)
        if args.command == "dismiss":
            return await dismiss(pool, args.finding_id)
        listing_id = parse_listing_id(args.listing_id)
        if args.command == "add":
            return await add(pool, listing_id, args.date, args.who, args.impression, args.notes, args.photos)
        if args.command == "show":
            return await show(pool, listing_id)
        if args.command == "finding":
            return await finding(pool, listing_id, args)
        return await import_file(pool, listing_id, args.file, args.viewing, args.dry_run)
    finally:
        await pool.close()


def main(argv: Optional[List[str]] = None) -> int:
    from utils.logging_config import setup_logging
    os.environ["LOG_LEVEL"] = "WARNING"
    setup_logging()

    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(run(args))
    except (UsageError, ValueError, NoHouse) as e:
        print(f"Error: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
