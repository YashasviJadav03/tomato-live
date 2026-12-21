"""Store one indexed current geography per rider."""

import sqlalchemy as sa
from geoalchemy2 import Geography

from alembic import op

revision = "0004_locations"
down_revision = "0003_orders"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rider_locations",
        sa.Column("rider_id", sa.Uuid(), primary_key=True),
        sa.Column("position", Geography("POINT", srid=4326, spatial_index=False), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("device_recorded_at", sa.DateTime(timezone=True)),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["rider_id"], ["rider_profiles.actor_id"], ondelete="CASCADE"),
        sa.CheckConstraint("revision > 0", name="ck_rider_locations_revision"),
    )
    op.create_index(
        "ix_rider_locations_position", "rider_locations", ["position"], postgresql_using="gist"
    )


def downgrade() -> None:
    op.drop_table("rider_locations")
