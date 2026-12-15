"""
Viewings and findings (FR-11, Alembic 046): what a viewing of a house
saw, stored on the house (dwelling) and reached through any of its
listings, so a listing matched to the house later shows them too.

- viewings: a viewing of a dwelling, with the listing it was booked
  through, the date, who went, a first impression and notes (FR-11.1).
- viewing_photos: the rows of the photos taken on a viewing; a key is
  stored once (FR-11.2). A photo, like a finding, names its room or the
  place outside it shows (PLACES). utils/viewing_photos.py uploads them. The
  photos are private: never in an email, a push, an issue or a link.
- findings: what was seen, its room, category, severity, fix, cost as a
  low and a high figure, the specialist who must look first, whether it
  is optional, and its status (FR-11.3); finding_photos links the photos
  that show it, named by id or by file name.
- findings_from_json reads an assessment made elsewhere, and
  import_findings stores it in one go: all of it or nothing, skipping a
  finding the house holds already (FR-11.6).
- estimate: the house's refurbishment estimate (FR-11.4, FR-11.5), as
  refurb_estimate() in db/estimate_price.sql reads it for offer_price.

On a merge the house that stays takes the other's viewings and findings
(MERGE_VIEWINGS_SQL). On a split a viewing goes with the listing it was
booked through, and its findings with it; findings of no viewing stay
(SPLIT_VIEWINGS_SQL). A photo's key keeps the dwelling it was stored
under.
"""
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

import asyncpg

from utils.floorplan_rooms import KINDS as ROOM_KINDS
from utils.viewing_photos import photo_key  # noqa: F401  (where a photo is stored; upload_photos stores it)

IMPRESSIONS = ("go_on", "maybe", "no")
# Where a photo or a finding is: a room kind of the floorplan reader
# (FR-7.21), or a place outside the house, which no floorplan shows.
OUTSIDE = ("front", "rear", "side", "garden", "roof")
PLACES = ROOM_KINDS + OUTSIDE
# FR-11.3; 'other' takes the rest.
CATEGORIES = ("damp", "cracks", "roof", "heating", "electrics", "plumbing", "windows", "asbestos",
              "garden_fences", "trees", "layout", "other")
SEVERITIES = ("cosmetic", "moderate", "serious", "deal_breaker")
STATUSES = ("open", "confirmed", "dismissed", "fixed")

# What a finding's change may set (update_finding).
_FINDING_FIELDS = ("room_kind", "category", "severity", "description", "fix", "cost_low", "cost_high",
                   "specialist", "optional", "status", "viewing_id")

# A photo named by its id, or by its file name on the house's viewings.
PhotoRef = Union[int, str]

# FR-11.1: when dwelling $2 (newer) is merged into $1 (older), its viewings
# and findings move to the survivor. Run inside the merge transaction.
MERGE_VIEWINGS_SQL = (
    "UPDATE viewings SET dwelling_id = $1 WHERE dwelling_id = $2",
    "UPDATE findings SET dwelling_id = $1, updated_at = now() WHERE dwelling_id = $2",
)

# After a rejected match splits dwelling $1, a viewing follows the listing
# it was booked through, and its findings follow it. Run inside the split
# transaction, after the listings have moved.
SPLIT_VIEWINGS_SQL = (
    """UPDATE viewings v
          SET dwelling_id = l.dwelling_id
         FROM listings l
        WHERE v.dwelling_id = $1
          AND l.listing_id = v.listing_id
          AND l.dwelling_id <> $1""",
    """UPDATE findings f
          SET dwelling_id = v.dwelling_id, updated_at = now()
         FROM viewings v
        WHERE f.dwelling_id = $1
          AND v.id = f.viewing_id
          AND v.dwelling_id <> $1""",
)

_DWELLING_OF_LISTING_SQL = "SELECT dwelling_id FROM listings WHERE listing_id = $1"

# FR-11.4, FR-11.5: the sums of the low and the high costs of the open and
# confirmed findings, optional ones left out; provisional while a counted
# finding is serious or a deal-breaker, waits for a specialist, or has no
# cost. The same as refurb_estimate() in db/estimate_price.sql, which
# offer_price reads; tests/integration/test_refurb_estimate.py holds them
# to one answer.
COUNTED = ("open", "confirmed")
_ESTIMATE_SQL = """
WITH counted AS (
    SELECT f.* FROM findings f
    WHERE f.dwelling_id = $1 AND f.status IN ('open', 'confirmed') AND NOT f.optional
), reasons AS (
    SELECT r, c.id FROM counted c, LATERAL unnest(ARRAY[
        CASE WHEN c.severity IN ('serious', 'deal_breaker')
             THEN replace(c.severity, '_', '-') || ': ' || c.description END,
        CASE WHEN c.specialist IS NOT NULL THEN c.specialist || ' to look first: ' || c.description END,
        CASE WHEN c.cost_low IS NULL THEN 'no cost yet: ' || c.description END]) AS r
    WHERE r IS NOT NULL
)
SELECT (SELECT coalesce(sum(c.cost_low), 0) FROM counted c)::integer AS low,
       (SELECT coalesce(sum(c.cost_high), 0) FROM counted c)::integer AS high,
       (SELECT count(*) FROM counted)::integer AS findings,
       EXISTS (SELECT 1 FROM reasons) AS provisional,
       coalesce((SELECT array_agg(r ORDER BY id, r) FROM reasons), '{}') AS why
"""

# Findings with the ids of the photos that show them, by a condition on f.
_FINDINGS_SQL = """
    SELECT f.*, COALESCE(array_agg(fp.photo_id ORDER BY fp.photo_id)
                         FILTER (WHERE fp.photo_id IS NOT NULL), '{{}}') AS photo_ids
    FROM findings f
    LEFT JOIN finding_photos fp ON fp.finding_id = f.id
    WHERE {where}
    GROUP BY f.id
    ORDER BY f.id
"""


class NoHouse(LookupError):
    """A listing with no dwelling, or none known."""


def _one_of(name: str, value: Optional[str], allowed: Sequence[str]) -> None:
    if value is not None and value not in allowed:
        raise ValueError(f"Unknown {name} {value!r}: one of {', '.join(allowed)}")


def _check_finding(values: Dict[str, Any]) -> None:
    """Raise ValueError for a finding's value the tables would refuse, with
    the allowed values named."""
    _one_of("category", values.get("category"), CATEGORIES)
    _one_of("severity", values.get("severity"), SEVERITIES)
    _one_of("status", values.get("status"), STATUSES)
    _one_of("room kind", values.get("room_kind"), PLACES)
    low, high = values.get("cost_low"), values.get("cost_high")
    if (low is not None and low < 0) or (low is not None and high is not None and high < low):
        raise ValueError(f"A cost runs from 0 up, its low figure first: {low} to {high}")


def _costs(low: Optional[int], high: Optional[int]) -> tuple:
    """A single figure stands for both ends of the range."""
    return (high if low is None else low), (low if high is None else high)


def _same(category: str, description: str) -> Tuple[str, str]:
    """A finding's identity on a house, case and spacing aside."""
    return category, " ".join(description.lower().split())


def _finding_spec(values: Dict[str, Any]) -> Dict[str, Any]:
    """A new finding's values, checked (_check_finding), with every column
    and its photos; a single cost stands for both ends."""
    spec = {"fix": None, "cost_low": None, "cost_high": None, "specialist": None, "optional": False,
            "status": "open", "room_kind": None, "viewing_id": None, "photos": (), **values}
    for required in ("category", "severity", "description"):
        if not spec.get(required) or not str(spec[required]).strip():
            raise ValueError(f"A finding needs a {required}")
    spec["description"] = spec["description"].strip()
    spec["cost_low"], spec["cost_high"] = _costs(spec["cost_low"], spec["cost_high"])
    _check_finding(spec)
    return spec


def _word(value: Any) -> Any:
    """'Garden and fences' -> 'garden_fences', 'deal-breaker' -> 'deal_breaker'."""
    if not isinstance(value, str):
        return value
    return "_".join(value.strip().lower().replace(" and ", " ").replace("-", " ").replace("&", " ").split())


def _cost_range(value: Any) -> Tuple[Optional[int], Optional[int]]:
    if value is None:
        return None, None
    if isinstance(value, bool):
        raise ValueError("a cost is a number, [low, high] or {\"low\": .., \"high\": ..}")
    if isinstance(value, (int, float)):
        return int(value), int(value)
    if isinstance(value, list) and len(value) == 2:
        low, high = value
    elif isinstance(value, dict) and set(value) <= {"low", "high"}:
        low, high = value.get("low"), value.get("high")
    else:
        raise ValueError("a cost is a number, [low, high] or {\"low\": .., \"high\": ..}")
    if any(v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))) for v in (low, high)):
        raise ValueError("a cost's figures are numbers")
    return (None if low is None else int(low)), (None if high is None else int(high))


# The keys of a finding in an imported file (findings_from_json).
JSON_KEYS = ("category", "severity", "description", "room", "fix", "cost", "cost_low", "cost_high", "specialist",
             "optional", "status", "photos", "viewing")


def findings_from_json(doc: Any) -> Tuple[Optional[int], List[Dict[str, Any]]]:
    """(viewing id or None, findings) from an assessment file: a list of
    findings, or {"viewing": 12, "findings": [...]}. A finding is
    {"category", "severity", "description"} with "room", "fix", "cost"
    (a number, [low, high] or {"low", "high"}), "specialist", "optional",
    "status", "photos" (file names or ids) and "viewing" if it has them.
    Words are read loosely ("Garden and fences", "deal-breaker"). Every
    problem is raised at once, as one ValueError, by the finding's number."""
    viewing = None
    if isinstance(doc, dict):
        unknown = set(doc) - {"viewing", "findings"}
        if unknown or not isinstance(doc.get("findings"), list):
            raise ValueError('The file is a list of findings, or {"viewing": 12, "findings": [...]}')
        viewing, items = doc.get("viewing"), doc["findings"]
        if viewing is not None and (isinstance(viewing, bool) or not isinstance(viewing, int)):
            raise ValueError("viewing is a viewing's id, a whole number")
    elif isinstance(doc, list):
        items = doc
    else:
        raise ValueError('The file is a list of findings, or {"viewing": 12, "findings": [...]}')
    if not items:
        raise ValueError("The file holds no findings")

    findings, problems = [], []
    for n, item in enumerate(items, start=1):
        try:
            if not isinstance(item, dict):
                raise ValueError("a finding is an object")
            unknown = set(item) - set(JSON_KEYS)
            if unknown:
                raise ValueError(f"no field {', '.join(sorted(unknown))}: the fields are {', '.join(JSON_KEYS)}")
            low, high = _cost_range(item.get("cost"))
            low = item.get("cost_low", low)
            high = item.get("cost_high", high)
            photos = item.get("photos") or []
            if not isinstance(photos, list) or any(isinstance(p, bool) or not isinstance(p, (int, str))
                                                   for p in photos):
                raise ValueError("photos is a list of file names or ids")
            optional = item.get("optional", False)
            if not isinstance(optional, bool):
                raise ValueError("optional is true or false")
            finding = {
                "category": _word(item.get("category")), "severity": _word(item.get("severity")),
                "description": item.get("description"), "room_kind": _word(item.get("room")),
                "fix": item.get("fix"), "cost_low": low, "cost_high": high, "specialist": item.get("specialist"),
                "optional": optional, "status": _word(item.get("status")) or "open",
                "viewing_id": item.get("viewing"), "photos": tuple(photos),
            }
            for text in ("description", "fix", "specialist"):
                if finding[text] is not None and not isinstance(finding[text], str):
                    raise ValueError(f"{text} is text")
            findings.append(_finding_spec(finding))
        except ValueError as e:
            problems.append(f"finding {n}: {e}")
    if problems:
        raise ValueError("; ".join(problems))
    return viewing, findings


class ViewingRepository:
    """viewings, viewing_photos, findings and finding_photos, reached
    through any listing of the house."""

    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    @staticmethod
    async def _dwelling(conn, listing_id: str) -> int:
        dwelling_id = await conn.fetchval(_DWELLING_OF_LISTING_SQL, listing_id)
        if dwelling_id is None:
            raise NoHouse(f"No house is known for listing {listing_id}")
        return dwelling_id

    # Viewings (FR-11.1)

    async def add_viewing(self, listing_id: str, viewed_on: date, attendees: Optional[str] = None,
                          impression: Optional[str] = None, notes: Optional[str] = None) -> Dict:
        """Record a viewing of the house of listing_id, booked through it."""
        _one_of("impression", impression, IMPRESSIONS)
        async with self.pool.acquire() as conn:
            dwelling_id = await self._dwelling(conn, listing_id)
            return dict(await conn.fetchrow(
                """INSERT INTO viewings (dwelling_id, listing_id, viewed_on, attendees, impression, notes)
                   VALUES ($1, $2, $3, $4, $5, $6) RETURNING *""",
                dwelling_id, listing_id, viewed_on, attendees, impression, notes))

    async def viewing(self, viewing_id: int) -> Optional[Dict]:
        """A viewing by its id, or None."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM viewings WHERE id = $1", viewing_id)
        return dict(row) if row else None

    async def viewings(self, listing_id: str) -> List[Dict]:
        """The viewings of the house of listing_id, newest first, each with
        its number of photos."""
        async with self.pool.acquire() as conn:
            dwelling_id = await self._dwelling(conn, listing_id)
            return [dict(r) for r in await conn.fetch(
                """SELECT v.*, (SELECT count(*) FROM viewing_photos p WHERE p.viewing_id = v.id) AS photos
                   FROM viewings v WHERE v.dwelling_id = $1 ORDER BY v.viewed_on DESC, v.id DESC""",
                dwelling_id)]

    # Photos (FR-11.2): the rows; the files are MinIO's.

    async def add_photo(self, viewing_id: int, image_key: str, taken_at: Optional[datetime] = None,
                        room_kind: Optional[str] = None, caption: Optional[str] = None) -> Optional[int]:
        """Record a photo of a viewing. Returns its id, or None when the key
        is stored already."""
        _one_of("room kind", room_kind, PLACES)
        async with self.pool.acquire() as conn:
            return await conn.fetchval(
                """INSERT INTO viewing_photos (viewing_id, image_key, taken_at, room_kind, caption)
                   VALUES ($1, $2, $3, $4, $5)
                   ON CONFLICT (image_key) DO NOTHING RETURNING id""",
                viewing_id, image_key, taken_at, room_kind, caption)

    async def photo_keys(self, viewing_id: int) -> Set[str]:
        """The keys of a viewing's photos."""
        async with self.pool.acquire() as conn:
            return {r["image_key"] for r in await conn.fetch(
                "SELECT image_key FROM viewing_photos WHERE viewing_id = $1", viewing_id)}

    async def describe_photo(self, viewing_id: int, photo_id: int, **changes) -> Optional[Dict]:
        """Set what a viewing's photo shows: room_kind (PLACES) and
        caption, either of them None to clear it. Returns the photo, or None
        when the viewing has no photo with that id."""
        unknown = set(changes) - {"room_kind", "caption"}
        if unknown:
            raise ValueError(f"A photo has no {', '.join(sorted(unknown))}: only room_kind and caption")
        _one_of("room kind", changes.get("room_kind"), PLACES)
        async with self.pool.acquire() as conn:
            if not changes:
                row = await conn.fetchrow(
                    "SELECT * FROM viewing_photos WHERE id = $1 AND viewing_id = $2", photo_id, viewing_id)
            else:
                fields = sorted(changes)
                assignments = ", ".join(f"{f} = ${i}" for i, f in enumerate(fields, start=3))
                row = await conn.fetchrow(
                    f"UPDATE viewing_photos SET {assignments} WHERE id = $1 AND viewing_id = $2 RETURNING *",
                    photo_id, viewing_id, *[changes[f] for f in fields])
        return dict(row) if row else None

    async def photos(self, viewing_id: int) -> List[Dict]:
        """A viewing's photos, in the order they were taken."""
        async with self.pool.acquire() as conn:
            return [dict(r) for r in await conn.fetch(
                "SELECT * FROM viewing_photos WHERE viewing_id = $1 ORDER BY taken_at NULLS LAST, id", viewing_id)]

    # Findings (FR-11.3)

    async def add_finding(self, listing_id: str, *, category: str, severity: str, description: str,
                          fix: Optional[str] = None, cost_low: Optional[int] = None, cost_high: Optional[int] = None,
                          specialist: Optional[str] = None, optional: bool = False, status: str = "open",
                          room_kind: Optional[str] = None, viewing_id: Optional[int] = None,
                          photos: Sequence[PhotoRef] = ()) -> Dict:
        """Record a finding on the house of listing_id, with the photos that
        show it, by id or file name. A single cost figure stands for both
        ends of the range."""
        spec = _finding_spec(dict(category=category, severity=severity, description=description, fix=fix,
                                  cost_low=cost_low, cost_high=cost_high, specialist=specialist, optional=optional,
                                  status=status, room_kind=room_kind, viewing_id=viewing_id, photos=photos))
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                dwelling_id = await self._dwelling(conn, listing_id)
                return await self._finding(conn, await self._insert(conn, dwelling_id, spec))

    async def import_findings(self, listing_id: str, findings: Sequence[Dict], viewing_id: Optional[int] = None,
                              dry_run: bool = False) -> Dict[str, List[Dict]]:
        """Add findings (findings_from_json) to the house of listing_id in one
        transaction: all of them or, on any error, none. viewing_id is the
        viewing of those that name none. One whose category and description,
        case and spacing aside, the house holds already is skipped, so a
        file imported again adds nothing. Returns {"added": [finding, ...],
        "skipped": [spec, ...]}; dry_run checks everything and stores
        nothing."""
        specs = [_finding_spec({**f, "viewing_id": f.get("viewing_id") or viewing_id}) for f in findings]
        added, skipped = [], []
        async with self.pool.acquire() as conn:
            tx = conn.transaction()
            await tx.start()
            try:
                dwelling_id = await self._dwelling(conn, listing_id)
                held = {_same(r["category"], r["description"]) for r in await conn.fetch(
                    "SELECT category, description FROM findings WHERE dwelling_id = $1", dwelling_id)}
                for spec in specs:
                    key = _same(spec["category"], spec["description"])
                    if key in held:
                        skipped.append(spec)
                        continue
                    added.append(await self._finding(conn, await self._insert(conn, dwelling_id, spec)))
                    held.add(key)
            except BaseException:
                await tx.rollback()
                raise
            if dry_run:
                await tx.rollback()
            else:
                await tx.commit()
        return {"added": added, "skipped": skipped}

    async def estimate(self, listing_id: str) -> Dict[str, Any]:
        """The house's refurbishment estimate: {"low", "high", "findings"
        (counted), "provisional", "why" (what makes it provisional)}."""
        async with self.pool.acquire() as conn:
            dwelling_id = await self._dwelling(conn, listing_id)
            return dict(await conn.fetchrow(_ESTIMATE_SQL, dwelling_id))

    async def finding(self, finding_id: int) -> Optional[Dict]:
        """A finding by its id, with its photos' ids, or None."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(_FINDINGS_SQL.format(where="f.id = $1"), finding_id)
        return dict(row) if row else None

    async def update_finding(self, finding_id: int, *, photos: Optional[Sequence[PhotoRef]] = None,
                             **changes) -> Optional[Dict]:
        """Change a finding's fields (dismiss it with status='dismissed'),
        and add the photos that show it, by id or file name. Returns the
        finding, or None when there is none with that id."""
        unknown = set(changes) - set(_FINDING_FIELDS)
        if unknown:
            raise ValueError(f"A finding has no {', '.join(sorted(unknown))}: one of {', '.join(_FINDING_FIELDS)}")
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                current = await conn.fetchrow("SELECT * FROM findings WHERE id = $1 FOR UPDATE", finding_id)
                if current is None:
                    return None
                merged = {**dict(current), **changes}
                if "cost_low" in changes or "cost_high" in changes:
                    merged["cost_low"], merged["cost_high"] = _costs(merged["cost_low"], merged["cost_high"])
                _check_finding(merged)
                await self._check_viewing(conn, merged["viewing_id"], current["dwelling_id"])
                fields = [f for f in _FINDING_FIELDS if f in changes or f in ("cost_low", "cost_high")]
                assignments = ", ".join(f"{f} = ${i}" for i, f in enumerate(fields, start=2))
                await conn.execute(
                    f"UPDATE findings SET {assignments}, updated_at = now() WHERE id = $1",
                    finding_id, *[merged[f] for f in fields])
                await self._link(conn, finding_id, current["dwelling_id"], photos or (), merged["viewing_id"])
                return await self._finding(conn, finding_id)

    async def findings(self, listing_id: str) -> List[Dict]:
        """The findings on the house of listing_id, oldest first, each with
        the ids of the photos that show it."""
        async with self.pool.acquire() as conn:
            dwelling_id = await self._dwelling(conn, listing_id)
            return [dict(r) for r in await conn.fetch(_FINDINGS_SQL.format(where="f.dwelling_id = $1"), dwelling_id)]

    @staticmethod
    async def _finding(conn, finding_id: int) -> Dict:
        return dict(await conn.fetchrow(_FINDINGS_SQL.format(where="f.id = $1"), finding_id))

    @staticmethod
    async def _check_viewing(conn, viewing_id: Optional[int], dwelling_id: int) -> None:
        if viewing_id is None:
            return
        found = await conn.fetchval("SELECT dwelling_id FROM viewings WHERE id = $1", viewing_id)
        if found != dwelling_id:
            raise ValueError(f"Viewing {viewing_id} is not of this house")

    async def _insert(self, conn, dwelling_id: int, spec: Dict) -> int:
        """Insert a checked finding (_finding_spec) and link its photos."""
        await self._check_viewing(conn, spec["viewing_id"], dwelling_id)
        finding_id = await conn.fetchval(
            """INSERT INTO findings (dwelling_id, viewing_id, room_kind, category, severity, description, fix,
                                     cost_low, cost_high, specialist, optional, status)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12) RETURNING id""",
            dwelling_id, spec["viewing_id"], spec["room_kind"], spec["category"], spec["severity"],
            spec["description"], spec["fix"], spec["cost_low"], spec["cost_high"], spec["specialist"],
            spec["optional"], spec["status"])
        await self._link(conn, finding_id, dwelling_id, spec["photos"], spec["viewing_id"])
        return finding_id

    @staticmethod
    async def _link(conn, finding_id: int, dwelling_id: int, photos: Sequence[PhotoRef],
                    viewing_id: Optional[int] = None) -> None:
        """Link photos of the house's viewings to a finding: ids, or file
        names, looked for on viewing_id first when a name is on several."""
        ids = sorted({p for p in photos if isinstance(p, int)})
        names = sorted({p for p in photos if isinstance(p, str)})
        if ids:
            ours = {r["id"] for r in await conn.fetch(
                """SELECT p.id FROM viewing_photos p JOIN viewings v ON v.id = p.viewing_id
                   WHERE p.id = ANY($1::int[]) AND v.dwelling_id = $2""", ids, dwelling_id)}
            others = [i for i in ids if i not in ours]
            if others:
                raise ValueError(f"Not photos of this house's viewings: {', '.join(map(str, others))}")
        if names:
            found: Dict[str, List[Tuple[int, int]]] = {}
            for r in await conn.fetch(
                    """SELECT p.id, p.viewing_id, regexp_replace(p.image_key, '^.*/', '') AS name
                       FROM viewing_photos p JOIN viewings v ON v.id = p.viewing_id
                       WHERE v.dwelling_id = $1 AND regexp_replace(p.image_key, '^.*/', '') = ANY($2::text[])""",
                    dwelling_id, names):
                found.setdefault(r["name"], []).append((r["id"], r["viewing_id"]))
            missing = [n for n in names if n not in found]
            if missing:
                raise ValueError(f"No photo of this house's viewings is named {', '.join(missing)}")
            for name in names:
                hits = found[name]
                if len(hits) > 1:
                    hits = [h for h in hits if h[1] == viewing_id] or hits
                if len(hits) > 1:
                    raise ValueError(f"{name} is a photo of viewings {', '.join(str(h[1]) for h in hits)}: "
                                     f"name the viewing")
                ids.append(hits[0][0])
        if ids:
            await conn.executemany(
                "INSERT INTO finding_photos (finding_id, photo_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                [(finding_id, i) for i in sorted(set(ids))])


# FR-11.8: findings on an email card, the gravest first.
_SEVERITY_ORDER = "CASE f.severity WHEN 'deal_breaker' THEN 0 WHEN 'serious' THEN 1 WHEN 'moderate' THEN 2 ELSE 3 END"


async def viewing_summaries(conn, listing_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """FR-11.8: for each of listing_ids whose house was viewed, what its
    email card shows: {"last_viewed", "impression", "viewings" (how many),
    "findings" (open and confirmed, the gravest first: severity, category,
    description, cost_low, cost_high, optional), "deal_breakers"
    (descriptions) and "estimate" (as ViewingRepository.estimate)}.
    Listings of houses never viewed are not in it."""
    rows = await conn.fetch(
        """SELECT l.listing_id, l.dwelling_id FROM listings l
           WHERE l.listing_id = ANY($1::text[])
             AND EXISTS (SELECT 1 FROM viewings v WHERE v.dwelling_id = l.dwelling_id)""", list(listing_ids))
    houses: Dict[int, Dict[str, Any]] = {}
    for dwelling_id in {r["dwelling_id"] for r in rows}:
        viewings = await conn.fetch(
            "SELECT viewed_on, impression FROM viewings WHERE dwelling_id = $1 ORDER BY viewed_on DESC, id DESC",
            dwelling_id)
        findings = [dict(r) for r in await conn.fetch(
            f"""SELECT f.severity, f.category, f.description, f.cost_low, f.cost_high, f.optional
                FROM findings f WHERE f.dwelling_id = $1 AND f.status IN ('open', 'confirmed')
                ORDER BY {_SEVERITY_ORDER}, f.id""", dwelling_id)]
        houses[dwelling_id] = {
            "last_viewed": viewings[0]["viewed_on"],
            "impression": viewings[0]["impression"],
            "viewings": len(viewings),
            "findings": findings,
            "deal_breakers": [f["description"] for f in findings if f["severity"] == "deal_breaker"],
            "estimate": dict(await conn.fetchrow(_ESTIMATE_SQL, dwelling_id)),
        }
    return {r["listing_id"]: houses[r["dwelling_id"]] for r in rows}
