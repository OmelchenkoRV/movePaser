"""A sale keeps which certificate sized it, to check its type against

Revision ID: 065
Revises: 064
Create Date: 2026-12-24

FR-12.18: the Land Registry's type of a sale is what its conveyancer
wrote, and some are wrong: a house in the middle of a terrace of four was
registered semi-detached, and so valued semi-detached houses near it at a
terraced house's price. Its Energy Performance Certificate gives its built
form.

sold_prices.epc_certificate_id is the certificate its floor area came
from (EpcRepository.match, and link_sales for the sales sized before).
manage_sold_prices.py check-types reads the forms not read yet and lists
the sales whose types disagree; sold_comps gives each comparable's
(certificate_form).

Downgrade drops the column.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '065'
down_revision = '064'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE sold_prices
                  ADD COLUMN epc_certificate_id text REFERENCES epc_certificates (certificate_id) ON DELETE SET NULL""")


def downgrade() -> None:
    op.execute("ALTER TABLE sold_prices DROP COLUMN epc_certificate_id")
