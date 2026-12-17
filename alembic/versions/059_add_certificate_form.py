"""Certificates keep the form of the house, to size a listing that gives no area

Revision ID: 059
Revises: 058
Create Date: 2026-12-17

FR-12.10: a listing that gives no floor area was valued at the usual area
of houses like it for sale within 1 to 3 km. An estate is built to one
size, often smaller than the streets around it: one mid-terrace valued
at the usual 80 m² was 65 m² by its certificate, and its estimate 24%
too high for that alone. The certificates of its own postcode, of its
built form and as many rooms, size it better.

epc_certificates.built_form, property_type and habitable_rooms, as the
full certificate gives them, kind the D, S, T or F they make
(utils/epc.py: kind_of), and form_read_at when they were read
(manage_sold_prices.py areas reads the latest certificate of each
address in the postcodes of houses for sale without an area;
db/estimate_price.sql's certificate_area takes their median).

Downgrade drops the columns.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '059'
down_revision = '058'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE epc_certificates
                  ADD COLUMN built_form      text,
                  ADD COLUMN property_type   text,
                  ADD COLUMN kind            text CHECK (kind IN ('D', 'S', 'T', 'F')),
                  ADD COLUMN habitable_rooms integer CHECK (habitable_rooms > 0),
                  ADD COLUMN form_read_at    timestamptz""")


def downgrade() -> None:
    op.execute("""ALTER TABLE epc_certificates
                  DROP COLUMN built_form, DROP COLUMN property_type, DROP COLUMN kind,
                  DROP COLUMN habitable_rooms, DROP COLUMN form_read_at""")
