"""Store the verified external service identifier.

Revision ID: 47ae713ab2c0
Revises: 5b7f1401a44d
"""
from alembic import op
import sqlalchemy as sa

revision = "47ae713ab2c0"
down_revision = "5b7f1401a44d"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("service_mapping", sa.Column("external_service_id", sa.UUID(), nullable=True))

def downgrade():
    op.drop_column("service_mapping", "external_service_id")
