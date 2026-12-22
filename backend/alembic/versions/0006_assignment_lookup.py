"""Index order and rider assignment lookups including delivered history."""

from alembic import op

revision = "0006_assignment_lookup"
down_revision = "0005_dispatch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_delivery_assignments_order_rider", "delivery_assignments", ["order_id", "rider_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_delivery_assignments_order_rider", table_name="delivery_assignments")
