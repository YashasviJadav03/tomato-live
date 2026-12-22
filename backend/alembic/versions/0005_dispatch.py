"""persist rider offers and delivery assignments

Revision ID: 0005_dispatch
Revises: 0004_locations
Create Date: 2026-12-22 12:06:10.159105
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_dispatch"
down_revision: str | Sequence[str] | None = "0004_locations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "rider_offers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("rider_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "ACCEPTED",
                "EXPIRED",
                "REVOKED",
                name="ck_rider_offers_status",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_reason", sa.String(length=64), nullable=True),
        sa.CheckConstraint(
            "(status = 'PENDING') = (resolved_at IS NULL) AND "
            "(status = 'ACCEPTED') = (accepted_at IS NOT NULL) AND "
            "(accepted_at IS NULL OR (accepted_at >= created_at AND accepted_at < expires_at))",
            name="ck_rider_offers_resolution",
        ),
        sa.CheckConstraint(
            "expires_at = created_at + interval '30 seconds'", name="ck_rider_offers_duration"
        ),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["rider_id"], ["rider_profiles.actor_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "order_id", "rider_id", name="uq_rider_offers_identity"),
    )
    op.create_index(
        "ix_rider_offers_history",
        "rider_offers",
        ["order_id", "rider_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_rider_offers_pending_rider",
        "rider_offers",
        ["rider_id", "expires_at"],
        unique=False,
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.create_index(
        "uq_rider_offers_pending_order",
        "rider_offers",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.create_table(
        "delivery_assignments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("rider_id", sa.Uuid(), nullable=False),
        sa.Column("accepted_offer_id", sa.Uuid(), nullable=False),
        sa.Column(
            "state",
            sa.Enum(
                "ACTIVE",
                "PICKED_UP",
                "DELIVERED",
                name="ck_delivery_assignments_state",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("picked_up_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["accepted_offer_id", "order_id", "rider_id"],
            ["rider_offers.id", "rider_offers.order_id", "rider_offers.rider_id"],
            name="fk_delivery_assignments_offer_identity",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["rider_id"], ["rider_profiles.actor_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("accepted_offer_id", name="uq_delivery_assignments_offer"),
    )
    op.create_index(
        "ix_delivery_assignments_active_rider",
        "delivery_assignments",
        ["rider_id"],
        unique=False,
        postgresql_where=sa.text("state IN ('ACTIVE', 'PICKED_UP')"),
    )
    op.create_index(
        "uq_delivery_assignments_active_order",
        "delivery_assignments",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("state IN ('ACTIVE', 'PICKED_UP')"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_delivery_assignments_active_order",
        table_name="delivery_assignments",
        postgresql_where=sa.text("state IN ('ACTIVE', 'PICKED_UP')"),
    )
    op.drop_index(
        "ix_delivery_assignments_active_rider",
        table_name="delivery_assignments",
        postgresql_where=sa.text("state IN ('ACTIVE', 'PICKED_UP')"),
    )
    op.drop_table("delivery_assignments")
    op.drop_index(
        "uq_rider_offers_pending_order",
        table_name="rider_offers",
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.drop_index(
        "ix_rider_offers_pending_rider",
        table_name="rider_offers",
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.drop_index("ix_rider_offers_history", table_name="rider_offers")
    op.drop_table("rider_offers")
