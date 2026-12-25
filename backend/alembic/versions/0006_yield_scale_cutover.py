"""yield scale cutover: record when ^TNX/^TYX quotes moved to percent

Data only. connectors.yahoo scales ^TNX and ^TYX by 0.1, so price alerts and
watchlist targets set before this revision are still in the old x10 unit.
The marker pauses those alerts until scripts.convert_yield_alerts --apply
writes yield_alerts_converted.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-25

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0006'
down_revision: Union[str, None] = '0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO maintenance_runs (name, ran_at) "
        "VALUES ('yield_scale_cutover', now()) ON CONFLICT (name) DO NOTHING"
    )


def downgrade() -> None:
    op.execute("DELETE FROM maintenance_runs WHERE name = 'yield_scale_cutover'")
