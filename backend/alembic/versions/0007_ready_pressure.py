"""Index geographically scoped waiting order pressure without historical orders."""

from sqlalchemy import text

from alembic import op

revision = "0007_ready_pressure"
down_revision = "0006_assignment_lookup"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_orders_ready_pressure",
        "orders",
        ["restaurant_id"],
        postgresql_where=text("status = 'READY' AND payment_status = 'SUCCEEDED'"),
    )


def downgrade() -> None:
    op.drop_index("ix_orders_ready_pressure", table_name="orders")
