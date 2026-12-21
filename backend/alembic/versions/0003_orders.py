"""add transactional orders payments and dispatch queue

Revision ID: 0003_orders
Revises: 0002_identity
Create Date: 2026-12-21 17:04:16.032947
"""

from collections.abc import Sequence

import sqlalchemy as sa
from geoalchemy2 import Geography
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0003_orders"
down_revision: str | Sequence[str] | None = "0002_identity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("restaurant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PLACED",
                "ACCEPTED",
                "READY",
                "PICKED_UP",
                "DELIVERED",
                "CANCELLED",
                name="ck_orders_status",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column(
            "payment_status",
            sa.Enum(
                "PENDING",
                "SUCCEEDED",
                name="ck_orders_payment_status",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("total", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column(
            "delivery_location", Geography("POINT", srid=4326, spatial_index=False), nullable=False
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("refund_review_required", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("picked_up_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancellation_reason", sa.String(length=240), nullable=True),
        sa.CheckConstraint("currency = 'INR'", name="ck_orders_currency"),
        sa.CheckConstraint(
            "refund_review_required = (status = 'CANCELLED' AND payment_status = 'SUCCEEDED')",
            name="ck_orders_refund_review",
        ),
        sa.CheckConstraint(
            "status IN ('PLACED', 'CANCELLED') OR payment_status = 'SUCCEEDED'",
            name="ck_orders_fulfillment_requires_payment",
        ),
        sa.CheckConstraint("total BETWEEN 1 AND 1000000000000", name="ck_orders_total"),
        sa.CheckConstraint("version > 0", name="ck_orders_version"),
        sa.ForeignKeyConstraint(["customer_id"], ["actors.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["restaurant_id"], ["restaurant_profiles.actor_id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_orders_customer", "orders", ["customer_id"], unique=False)
    op.create_index("ix_orders_restaurant", "orders", ["restaurant_id"], unique=False)
    op.create_table(
        "dispatch_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(length=10), server_default="PENDING", nullable=False),
        sa.Column("run_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_failure_code", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(state = 'LEASED' AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL) OR "
            "(state <> 'LEASED' AND lease_owner IS NULL AND lease_expires_at IS NULL)",
            name="ck_dispatch_jobs_lease",
        ),
        sa.CheckConstraint(
            "state IN ('PENDING', 'LEASED', 'DONE', 'FAILED')", name="ck_dispatch_jobs_state"
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_dispatch_jobs_attempts"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("order_id", name="uq_dispatch_jobs_order"),
    )
    op.create_index(
        "ix_dispatch_jobs_due",
        "dispatch_jobs",
        ["run_after", "id"],
        unique=False,
        postgresql_where=sa.text("state = 'PENDING'"),
    )
    op.create_index(
        "ix_dispatch_jobs_expired_lease",
        "dispatch_jobs",
        ["lease_expires_at"],
        unique=False,
        postgresql_where=sa.text("state = 'LEASED'"),
    )
    op.create_table(
        "order_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=50), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("version > 0", name="ck_order_events_version"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("order_id", "version", name="uq_order_events_version"),
    )
    op.create_index(
        "ix_order_events_unpublished",
        "order_events",
        ["occurred_at", "id"],
        unique=False,
        postgresql_where=sa.text("published_at IS NULL"),
    )
    op.create_table(
        "order_idempotency",
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=False),
        sa.Column("response_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["customer_id"], ["actors.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], initially="DEFERRED", deferrable=True),
        sa.PrimaryKeyConstraint("customer_id", "idempotency_key"),
        sa.UniqueConstraint("order_id", name="uq_order_idempotency_order"),
    )
    op.create_table(
        "order_items",
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("position >= 0", name="ck_order_items_position"),
        sa.CheckConstraint("quantity BETWEEN 1 AND 1000", name="ck_order_items_quantity"),
        sa.CheckConstraint(
            "unit_price BETWEEN 1 AND 1000000000000", name="ck_order_items_unit_price"
        ),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("order_id", "position"),
    )
    op.create_table(
        "order_status_history",
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column(
            "previous_status",
            sa.Enum(
                "PLACED",
                "ACCEPTED",
                "READY",
                "PICKED_UP",
                "DELIVERED",
                "CANCELLED",
                name="ck_history_previous_status",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=True,
        ),
        sa.Column(
            "new_status",
            sa.Enum(
                "PLACED",
                "ACCEPTED",
                "READY",
                "PICKED_UP",
                "DELIVERED",
                "CANCELLED",
                name="ck_history_new_status",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.String(length=240), nullable=True),
        sa.CheckConstraint("version > 0", name="ck_order_status_history_version"),
        sa.ForeignKeyConstraint(["actor_id"], ["actors.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("order_id", "version"),
    )
    op.create_table(
        "payment_events",
        sa.Column("provider_event_id", sa.String(length=128), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("body_digest", sa.String(length=64), nullable=False),
        sa.CheckConstraint("event_type = 'payment.succeeded'", name="ck_payment_events_type"),
        sa.CheckConstraint("amount BETWEEN 1 AND 1000000000000", name="ck_payment_events_amount"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("provider_event_id"),
        sa.UniqueConstraint("order_id", name="uq_payment_events_order"),
    )


def downgrade() -> None:
    op.drop_table("payment_events")
    op.drop_table("order_status_history")
    op.drop_table("order_items")
    op.drop_table("order_idempotency")
    op.drop_index(
        "ix_order_events_unpublished",
        table_name="order_events",
        postgresql_where=sa.text("published_at IS NULL"),
    )
    op.drop_table("order_events")
    op.drop_index(
        "ix_dispatch_jobs_expired_lease",
        table_name="dispatch_jobs",
        postgresql_where=sa.text("state = 'LEASED'"),
    )
    op.drop_index(
        "ix_dispatch_jobs_due",
        table_name="dispatch_jobs",
        postgresql_where=sa.text("state = 'PENDING'"),
    )
    op.drop_table("dispatch_jobs")
    op.drop_index("ix_orders_restaurant", table_name="orders")
    op.drop_index("ix_orders_customer", table_name="orders")
    op.drop_table("orders")
