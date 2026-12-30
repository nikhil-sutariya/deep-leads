"""lead purpose, search brief, fit score and verification status

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-30 13:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'e5f6a7b8c9d0'
down_revision = 'd4e5f6a7b8c9'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('leads', sa.Column('purpose', sa.String(), nullable=True))
    op.add_column('leads', sa.Column('search_brief', sa.JSON(), nullable=True))
    op.add_column('leads', sa.Column('fit_score', sa.Integer(), nullable=True))
    op.add_column('leads', sa.Column('verification_status', sa.String(), nullable=True))
    op.create_index(op.f('ix_leads_purpose'), 'leads', ['purpose'], unique=False)
    op.create_index(op.f('ix_leads_verification_status'), 'leads', ['verification_status'], unique=False)
    op.add_column('saved_searches', sa.Column('purpose', sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column('saved_searches', 'purpose')
    op.drop_index(op.f('ix_leads_verification_status'), table_name='leads')
    op.drop_index(op.f('ix_leads_purpose'), table_name='leads')
    op.drop_column('leads', 'verification_status')
    op.drop_column('leads', 'fit_score')
    op.drop_column('leads', 'search_brief')
    op.drop_column('leads', 'purpose')
