"""comment moderation (reports, blocks, terms acceptance, hidden comments)

Revision ID: 0025
Revises: 0024
Create Date: 2026-11-29
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0025'
down_revision: Union[str, Sequence[str], None] = '0024'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('user_account', sa.Column('terms_accepted_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('track_comment', sa.Column('hidden_at', sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        'comment_report',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('comment_id', sa.BigInteger(), nullable=False),
        sa.Column('reporter_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('reason', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['comment_id'], ['track_comment.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['reporter_id'], ['user_account.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('comment_id', 'reporter_id'),
    )
    op.create_table(
        'user_block',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('blocker_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('blocked_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('blocker_id <> blocked_id'),
        sa.ForeignKeyConstraint(['blocker_id'], ['user_account.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['blocked_id'], ['user_account.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('blocker_id', 'blocked_id'),
    )
    op.create_index('ix_comment_report_reporter_id', 'comment_report', ['reporter_id'])
    op.create_index('ix_user_block_blocked_id', 'user_block', ['blocked_id'])


def downgrade() -> None:
    op.drop_table('user_block')
    op.drop_table('comment_report')
    op.drop_column('track_comment', 'hidden_at')
    op.drop_column('user_account', 'terms_accepted_at')
