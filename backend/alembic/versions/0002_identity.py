"""Create actors and the rider and restaurant profiles."""

import sqlalchemy as sa
from geoalchemy2 import Geography

from alembic import op

revision = "0002_identity"
down_revision = "0001_enable_postgis"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "actors",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "role",
            sa.Enum(
                "customer",
                "restaurant",
                "rider",
                "admin",
                name="ck_actors_role",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("email", sa.String(254)),
        sa.Column("password_hash", sa.Text()),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("is_evaluation", sa.Boolean(), server_default="false", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("email", name="uq_actors_email"),
        sa.CheckConstraint(
            "email IS NULL OR (email = lower(btrim(email)) "
            "AND email ~ '^[^[:space:]@]+@[^[:space:]@]+[.][^[:space:]@]+$')",
            name="ck_actors_normalized_email",
        ),
        sa.CheckConstraint(
            "(is_evaluation AND role <> 'admin' AND email IS NULL AND password_hash IS NULL) "
            "OR (NOT is_evaluation AND email IS NOT NULL AND password_hash IS NOT NULL "
            "AND password_hash LIKE '$argon2id$%')",
            name="ck_actors_credentials",
        ),
    )
    op.create_table(
        "rider_profiles",
        sa.Column(
            "actor_id", sa.Uuid(), sa.ForeignKey("actors.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("capacity", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("capacity > 0", name="ck_rider_profiles_capacity"),
    )
    op.create_table(
        "restaurant_profiles",
        sa.Column(
            "actor_id", sa.Uuid(), sa.ForeignKey("actors.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column(
            "pickup_location", Geography("POINT", srid=4326, spatial_index=False), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_restaurant_profiles_pickup_gist",
        "restaurant_profiles",
        ["pickup_location"],
        postgresql_using="gist",
    )


def downgrade() -> None:
    op.drop_index("ix_restaurant_profiles_pickup_gist", table_name="restaurant_profiles")
    op.drop_table("restaurant_profiles")
    op.drop_table("rider_profiles")
    op.drop_table("actors")
