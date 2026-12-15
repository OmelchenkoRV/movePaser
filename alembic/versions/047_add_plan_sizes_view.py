"""Add v_plan_sizes: the size and living area a listing's plans give it

Revision ID: 047
Revises: 046
Create Date: 2026-12-15

db/estimate_price.sql valued a house by the largest total printed on its
plans, which is one floor where GIRAFFE360 draws a floor per plan, and
the house with its garage and outbuildings where it draws them apart.
The location rule (FR-4.14) settles a listing's size from its plans
(db/repositories/floorplans.py: measured_size_sql, measured_living_sql);
this view gives that size to SQL run by hand, such as estimate_price,
which falls back on the agent's size where the plans settle none.

The view is the rule as it stands today, written out below. A change to
the rule needs a revision that creates the view again:
tests/unit/db/test_plan_sizes_view.py fails until there is one.
Downgrade drops the view; estimate_price then fails until the file is
run again from an older checkout.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '047'
down_revision = '046'
branch_labels = None
depends_on = None

# plan_sizes_view_sql() on 15 December 2026.
VIEW_SQL = """CREATE OR REPLACE VIEW v_plan_sizes AS
SELECT f.listing_id,
       CASE WHEN (count(*) = count(*) FILTER (WHERE f.area_source = 'TOTAL') AND max(f.area_sqft) <= min(f.area_sqft) * 1.02) OR ((count(*) = count(*) FILTER (WHERE f.area_source = 'TOTAL') AND count(*) >= 3 AND abs(2 * max(f.area_sqft) - sum(f.area_sqft)) <= 0.02 * max(f.area_sqft)) OR count(*) FILTER (WHERE f.area_source = 'ROOMS') = 0 AND count(f.area_sqft) >= 2 AND (array_agg(f.area_sqft ORDER BY f.area_sqft DESC NULLS LAST))[2] * 1.02 >= max(f.area_sqft)) THEN max(f.area_sqft) ELSE CASE WHEN count(*) = count(*) FILTER (WHERE f.area_source = 'TOTAL') AND count(*) >= 5 THEN (SELECT t.v FROM unnest(array_agg(f.area_sqft), array_agg(f.area_sqft)) AS t(a, v) WHERE t.a < max(f.area_sqft) AND 2 * t.a >= max(f.area_sqft) AND abs(sum(f.area_sqft) - 2 * max(f.area_sqft) - t.a) <= 0.02 * max(f.area_sqft) ORDER BY t.a DESC LIMIT 1) END END AS size_sqft,
       CASE WHEN count(*) = count(*) FILTER (WHERE f.area_source = 'TOTAL') AND max(f.area_sqft) <= min(f.area_sqft) * 1.02 THEN CASE WHEN count(*) = count(f.living_area_sqft) AND max(f.living_area_sqft) <= min(f.living_area_sqft) * 1.02 THEN max(f.living_area_sqft) END WHEN ((count(*) = count(*) FILTER (WHERE f.area_source = 'TOTAL') AND count(*) >= 3 AND abs(2 * max(f.area_sqft) - sum(f.area_sqft)) <= 0.02 * max(f.area_sqft)) OR count(*) FILTER (WHERE f.area_source = 'ROOMS') = 0 AND count(f.area_sqft) >= 2 AND (array_agg(f.area_sqft ORDER BY f.area_sqft DESC NULLS LAST))[2] * 1.02 >= max(f.area_sqft)) THEN (array_agg(f.living_area_sqft ORDER BY f.area_sqft DESC NULLS LAST))[1] ELSE CASE WHEN count(*) = count(*) FILTER (WHERE f.area_source = 'TOTAL') AND count(*) >= 5 THEN (SELECT t.v FROM unnest(array_agg(f.area_sqft), array_agg(f.living_area_sqft)) AS t(a, v) WHERE t.a < max(f.area_sqft) AND 2 * t.a >= max(f.area_sqft) AND abs(sum(f.area_sqft) - 2 * max(f.area_sqft) - t.a) <= 0.02 * max(f.area_sqft) ORDER BY t.a DESC LIMIT 1) END END AS living_sqft
FROM listing_floorplans f
GROUP BY f.listing_id"""


def upgrade() -> None:
    op.execute(VIEW_SQL)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_plan_sizes")
