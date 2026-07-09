"""Drop unused 'For Sale' status and renumber RESERVED onto its id

Revision ID: 018
Revises: 017
Create Date: 2026-07-09

Production state before this migration:

  id=3    'For Sale'   (legacy, no code path writes it any more and no
                        properties row references it)
  id=124  'RESERVED'   (auto-created by the scraper's get-or-create on
                        2026-07-08 when the first RESERVED lozenge was
                        seen - property 90607695)

'For Sale' is dead weight: active listings carry status NULL /
'Available', never 'For Sale'. RESERVED is a real lifecycle status
(sales equivalent of UNDER OFFER, common on new builds) and takes over
the freed low id so the statuses table stays compact.

Ids are resolved by name, not hardcoded - fresh CI databases assign
different SERIAL values. Idempotent: each step is a no-op if already
applied.
"""
from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = '018'
down_revision = '017'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    for_sale_id = conn.execute(text(
        "SELECT id FROM statuses WHERE name = 'For Sale'"
    )).scalar()
    reserved_id = conn.execute(text(
        "SELECT id FROM statuses WHERE name = 'RESERVED'"
    )).scalar()

    if for_sale_id is None:
        print("[018] No 'For Sale' row - nothing to drop or renumber")
        return

    # Premise check: 'For Sale' must be unreferenced. If anything points
    # at it, deleting would either fail on the FK or silently orphan
    # semantics - abort with a clear message instead.
    refs = conn.execute(text(
        "SELECT COUNT(*) FROM properties WHERE status_id = :fid"
    ), {"fid": for_sale_id}).scalar()
    if refs:
        raise RuntimeError(
            f"[018] 'For Sale' (id={for_sale_id}) is referenced by {refs} "
            "properties rows; expected it to be unused. Aborting."
        )

    conn.execute(text(
        "DELETE FROM statuses WHERE id = :fid"
    ), {"fid": for_sale_id})
    print(f"[018] Deleted unused 'For Sale' status (id={for_sale_id})")

    if reserved_id is None:
        print("[018] No 'RESERVED' row to renumber - done")
        return

    # Renumber RESERVED onto the freed id. The PK cannot be updated in
    # place while properties rows reference it (FK is NO ACTION), so:
    #   1. insert a placeholder row at the target id, keeping RESERVED's
    #      created_at (a temp name, because statuses.name is UNIQUE)
    #   2. redirect properties to the new id
    #   3. delete the old row (frees the 'RESERVED' name)
    #   4. rename the placeholder to RESERVED
    conn.execute(text("""
        INSERT INTO statuses (id, name, created_at)
        SELECT :fid, '__reserved_renumber__', created_at
        FROM statuses WHERE id = :rid
    """), {"fid": for_sale_id, "rid": reserved_id})

    redirected = conn.execute(text(
        "UPDATE properties SET status_id = :fid WHERE status_id = :rid"
    ), {"fid": for_sale_id, "rid": reserved_id})
    print(f"[018] Redirected {redirected.rowcount} properties from "
          f"status_id={reserved_id} to status_id={for_sale_id}")

    conn.execute(text(
        "DELETE FROM statuses WHERE id = :rid"
    ), {"rid": reserved_id})

    conn.execute(text(
        "UPDATE statuses SET name = 'RESERVED' WHERE id = :fid"
    ), {"fid": for_sale_id})
    print(f"[018] RESERVED renumbered {reserved_id} -> {for_sale_id}")


def downgrade() -> None:
    """Best-effort reversal: re-insert 'For Sale' with a fresh SERIAL id.
    RESERVED keeps its current id - the original id was freed and cannot
    be reconstructed reliably."""
    conn = op.get_bind()

    conn.execute(text("""
        INSERT INTO statuses (name)
        VALUES ('For Sale')
        ON CONFLICT (name) DO NOTHING
    """))
    print("[018] Re-inserted 'For Sale' (new id); RESERVED id unchanged")
