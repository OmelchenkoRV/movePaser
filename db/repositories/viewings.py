"""
Viewings and findings (FR-11, Alembic 046): what a viewing of a house
saw, stored on the house (dwelling) and reached through any of its
listings, so a listing matched to the house later shows them too.

- viewings: a viewing of a dwelling, with the listing it was booked
  through, the date, who went, a first impression and notes (FR-11.1).
- viewing_photos: the rows of the photos taken on a viewing; a key is
  stored once (FR-11.2). utils/viewing_photos.py uploads them. The
  photos are private: never in an email, a push, an issue or a link.
- findings: what was seen, its room, category, severity, fix, cost as a
  low and a high figure, the specialist who must look first, whether it
  is optional, and its status (FR-11.3); finding_photos links the photos
  that show it.

On a merge the house that stays takes the other's viewings and findings
(MERGE_VIEWINGS_SQL). On a split a viewing goes with the listing it was
booked through, and its findings with it; findings of no viewing stay
(SPLIT_VIEWINGS_SQL). A photo's key keeps the dwelling it was stored
under.
"""
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Sequence, Set

import asyncpg

from utils.floorplan_rooms import KINDS as ROOM_KINDS
from utils.viewing_photos import photo_key  # noqa: F401  (where a photo is stored; upload_photos stores it)

IMPRESSIONS = ("go_on", "maybe", "no")
# FR-11.3; 'other' takes the rest.
CATEGORIES = ("damp", "cracks", "roof", "heating", "electrics", "plumbing", "windows", "asbestos",
              "garden_fences", "trees", "layout", "other")
SEVERITIES = ("cosmetic", "moderate", "serious", "deal_breaker")
STATUSES = ("open", "confirmed", "dismissed", "fixed")

# What a finding's change may set (update_finding).
_FINDING_FIELDS = ("room_kind", "category", "severity", "description", "fix", "cost_low", "cost_high",
                   "specialist", "optional", "status", "viewing_id")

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
    _one_of("room kind", values.get("room_kind"), ROOM_KINDS)
    low, high = values.get("cost_low"), values.get("cost_high")
    if (low is not None and low < 0) or (low is not None and high is not None and high < low):
        raise ValueError(f"A cost runs from 0 up, its low figure first: {low} to {high}")


def _costs(low: Optional[int], high: Optional[int]) -> tuple:
    """A single figure stands for both ends of the range."""
    return (high if low is None else low), (low if high is None else high)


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
        _one_of("room kind", room_kind, ROOM_KINDS)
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
        """Set what a viewing's photo shows: room_kind (FR-7.21's kinds) and
        caption, either of them None to clear it. Returns the photo, or None
        when the viewing has no photo with that id."""
        unknown = set(changes) - {"room_kind", "caption"}
        if unknown:
            raise ValueError(f"A photo has no {', '.join(sorted(unknown))}: only room_kind and caption")
        _one_of("room kind", changes.get("room_kind"), ROOM_KINDS)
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
                          photo_ids: Sequence[int] = ()) -> Dict:
        """Record a finding on the house of listing_id, with the photos that
        show it. A single cost figure stands for both ends of the range."""
        cost_low, cost_high = _costs(cost_low, cost_high)
        values = dict(category=category, severity=severity, status=status, room_kind=room_kind,
                      cost_low=cost_low, cost_high=cost_high)
        _check_finding(values)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                dwelling_id = await self._dwelling(conn, listing_id)
                await self._check_viewing(conn, viewing_id, dwelling_id)
                row = await conn.fetchrow(
                    """INSERT INTO findings (dwelling_id, viewing_id, room_kind, category, severity, description, fix,
                                             cost_low, cost_high, specialist, optional, status)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12) RETURNING id""",
                    dwelling_id, viewing_id, room_kind, category, severity, description, fix, cost_low, cost_high,
                    specialist, optional, status)
                await self._link(conn, row["id"], dwelling_id, photo_ids)
                return await self._finding(conn, row["id"])

    async def update_finding(self, finding_id: int, *, photo_ids: Optional[Sequence[int]] = None,
                             **changes) -> Optional[Dict]:
        """Change a finding's fields (dismiss it with status='dismissed'),
        and add the photos that show it. Returns the finding, or None when
        there is none with that id."""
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
                await self._link(conn, finding_id, current["dwelling_id"], photo_ids or ())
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

    @staticmethod
    async def _link(conn, finding_id: int, dwelling_id: int, photo_ids: Sequence[int]) -> None:
        """Link photos of the house's viewings to a finding."""
        ids = sorted(set(photo_ids))
        if not ids:
            return
        ours = {r["id"] for r in await conn.fetch(
            """SELECT p.id FROM viewing_photos p JOIN viewings v ON v.id = p.viewing_id
               WHERE p.id = ANY($1::int[]) AND v.dwelling_id = $2""", ids, dwelling_id)}
        others = [i for i in ids if i not in ours]
        if others:
            raise ValueError(f"Not photos of this house's viewings: {', '.join(map(str, others))}")
        await conn.executemany(
            "INSERT INTO finding_photos (finding_id, photo_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
            [(finding_id, i) for i in ids])
