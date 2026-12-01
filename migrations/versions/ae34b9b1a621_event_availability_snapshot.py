"""Capture employee availability before scheduled event overrides.

Revision ID: ae34b9b1a621
Revises: 19e1349d2b05
"""
from alembic import op
import sqlalchemy as sa

revision = "ae34b9b1a621"
down_revision = "19e1349d2b05"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("availability_event", sa.Column("prior_availability", sa.Boolean(), nullable=True))


def downgrade():
    op.drop_column("availability_event", "prior_availability")
