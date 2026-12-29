"""Stored_Files table: uploaded file contents

Revision ID: a9d2e5f7c3b1
Revises: f3b8d2e6a4c1
Create Date: 2026-12-29 10:00:00.000000

Uploads used to live only on the server's disk, which the cloud host wipes on every
restart. services/storage.py now keeps the bytes here as well.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'a9d2e5f7c3b1'
down_revision: Union[str, Sequence[str], None] = 'f3b8d2e6a4c1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'Stored_Files',
        sa.Column('id', sa.BigInteger(), nullable=False),
        sa.Column('storage_key', sa.Unicode(length=500), nullable=False),
        sa.Column('content', sa.LargeBinary(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('storage_key', name='UQ_StoredFiles_StorageKey'),
    )


def downgrade() -> None:
    op.drop_table('Stored_Files')
