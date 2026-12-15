"""Add epc_certificates and epc_postcodes

Revision ID: 050
Revises: 049
Create Date: 2026-12-15

FR-12.2: each sale takes the total floor area of its address's Energy
Performance Certificate. The certificates are fetched from the register
once per postcode and kept here, so matching them to sales can run again
without fetching them again:

    epc_certificates  a domestic certificate: its address lines, postcode,
                      UPRN and the date it was lodged, as a postcode search
                      gives them, and its total floor area, which only the
                      full certificate holds and which is fetched only for
                      the certificates that sales are matched to
    epc_postcodes     each postcode looked up, with how many certificates
                      it had and when, so a postcode with none is not asked
                      for again

Nothing existed before; downgrade drops both tables. The floor areas
already given to sales stay in sold_prices.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = '050'
down_revision = '049'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE epc_certificates (
            certificate_id text        PRIMARY KEY,     -- the register's certificate number
            postcode       text        NOT NULL,
            address1       text,
            address2       text,
            address3       text,
            address4       text,
            uprn           text,
            floor_m2       numeric     CHECK (floor_m2 > 0),
            lodged_on      date,
            fetched_at     timestamptz NOT NULL DEFAULT now(),
            details_at     timestamptz                  -- the full certificate read; NULL not yet
        )""")
    op.execute("CREATE INDEX idx_epc_certificates_postcode ON epc_certificates (postcode)")
    op.execute("""
        CREATE TABLE epc_postcodes (
            postcode     text        PRIMARY KEY,
            certificates integer     NOT NULL,
            fetched_at   timestamptz NOT NULL DEFAULT now()
        )""")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS epc_postcodes")
    op.execute("DROP TABLE IF EXISTS epc_certificates")
