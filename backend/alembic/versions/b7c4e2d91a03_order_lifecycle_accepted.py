"""Replace order lifecycle status CONFIRMED with ACCEPTED and enforce unique status events.

Revision ID: b7c4e2d91a03
Revises: 8ed8e06a8893
Create Date: 2026-12-26 21:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7c4e2d91a03"
down_revision: str | Sequence[str] | None = "8ed8e06a8893"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW_CHECK = (
    "status IN ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')"
)
_OLD_CHECK = (
    "status IN ('PLACED', 'CONFIRMED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')"
)


def upgrade() -> None:
    op.drop_constraint("ck_orders_status", "orders", type_="check")
    op.execute("UPDATE orders SET status = 'ACCEPTED' WHERE status = 'CONFIRMED'")
    op.execute(
        "UPDATE order_status_events SET status = 'ACCEPTED' WHERE status = 'CONFIRMED'"
    )
    # Remove any hypothetical duplicate (order_id, status) rows keeping the earliest.
    op.execute(
        """
        DELETE FROM order_status_events a
        USING order_status_events b
        WHERE a.order_id = b.order_id
          AND a.status = b.status
          AND (a.created_at > b.created_at OR (a.created_at = b.created_at AND a.id::text > b.id::text))
        """
    )
    op.create_check_constraint("ck_orders_status", "orders", _NEW_CHECK)
    op.create_unique_constraint(
        "uq_order_status_events_order_id_status",
        "order_status_events",
        ["order_id", "status"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_order_status_events_order_id_status",
        "order_status_events",
        type_="unique",
    )
    op.drop_constraint("ck_orders_status", "orders", type_="check")
    op.execute("UPDATE orders SET status = 'CONFIRMED' WHERE status = 'ACCEPTED'")
    op.execute(
        "UPDATE order_status_events SET status = 'CONFIRMED' WHERE status = 'ACCEPTED'"
    )
    op.create_check_constraint("ck_orders_status", "orders", _OLD_CHECK)
