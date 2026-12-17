"""listing_floorplans.room_graph: which rooms of each plan open into which

Revision ID: 061
Revises: 060
Create Date: 2026-12-17

FR-7.23: the floorplan task, and manage_photos.py floorplan-graphs for the
plans stored before it, send each plan to Claude Haiku, and to Claude
Sonnet where Haiku is unsure (utils/floorplan_graph.py), for its room
graph: the rooms of each floor and the pairs one walks directly between,
by a door or an opening. room_graph holds it as JSON:

    model               the model whose reading is kept
    is_floorplan        false for an image that is no plan
    floors              [{floor, rooms: [name], links: [{a, b, via}]}]
    walk_through        [{floor, bedroom, through: [bedroom]}]: bedrooms
                        whose links all go to bedrooms (the "2+1")
    model_walk_through  the bedrooms the model itself named so
    confidence, notes   the model's
    tokens              {model: [input, output]} for each reading
    first_read          Haiku's reading, when Sonnet's is kept

NULL until read. house_condition in db/estimate_price.sql reads a walk-
through bedroom as the layout two_plus_one (FR-12.15).

Downgrade drops the column.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '061'
down_revision = '060'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE listing_floorplans
                  ADD COLUMN room_graph jsonb CONSTRAINT listing_floorplans_room_graph_object
                      CHECK (room_graph IS NULL OR jsonb_typeof(room_graph) = 'object')""")
    op.execute("""COMMENT ON COLUMN listing_floorplans.room_graph IS
                  'Which rooms of the plan open into which (FR-7.23), as Claude read it: model, is_floorplan, '
                  'floors [{floor, rooms, links [{a, b, via}]}], walk_through [{floor, bedroom, through}], '
                  'model_walk_through, confidence, notes, tokens; NULL until read'""")


def downgrade() -> None:
    op.execute("ALTER TABLE listing_floorplans DROP COLUMN room_graph")
