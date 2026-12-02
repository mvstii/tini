"""vote_event.client_event_id, unheard_event.client_event_id (idempotency; nullable, additive)

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0025'
down_revision: Union[str, Sequence[str], None] = '0024'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    for table in ('vote_event', 'unheard_event'):
        op.add_column(table, sa.Column('client_event_id', sa.String(length=64), nullable=True))
        op.create_index(
            f'uq_{table}_user_client_event',
            table,
            ['user_id', 'client_event_id'],
            unique=True,
            postgresql_where=sa.text('client_event_id IS NOT NULL'),
        )


def downgrade() -> None:
    for table in ('unheard_event', 'vote_event'):
        op.drop_index(f'uq_{table}_user_client_event', table_name=table)
        op.drop_column(table, 'client_event_id')
