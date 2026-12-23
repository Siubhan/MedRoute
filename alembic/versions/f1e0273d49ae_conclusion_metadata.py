"""Preserve original author and creation time with each remote conclusion.

Revision ID: f1e0273d49ae
Revises: 47ae713ab2c0
"""
from alembic import op
import sqlalchemy as sa

revision="f1e0273d49ae"
down_revision="47ae713ab2c0"
branch_labels=None
depends_on=None

def upgrade():
    op.add_column("remote_conclusion",sa.Column("author_ref",sa.String(length=128),nullable=False))
    op.add_column("remote_conclusion",sa.Column("created_at",sa.DateTime(timezone=True),nullable=False))

    op.add_column("event_inbox",sa.Column("next_attempt_at",sa.DateTime(timezone=True),server_default=sa.text("now()"),nullable=False))
    op.create_index("ix_event_inbox_retry","event_inbox",["status","next_attempt_at"])

def downgrade():
    op.drop_index("ix_event_inbox_retry",table_name="event_inbox")
    op.drop_column("event_inbox","next_attempt_at")
    op.drop_column("remote_conclusion","created_at")
    op.drop_column("remote_conclusion","author_ref")
