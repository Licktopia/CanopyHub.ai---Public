"""merge quality signals and feedback migrations

Revision ID: 133cf6b8d680
Revises: e2f3a4b5c6d7, f1a2b3c4d5e6
Create Date: 2026-03-10 22:48:06.588442
"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '133cf6b8d680'
down_revision: Union[str, None] = ('e2f3a4b5c6d7', 'f1a2b3c4d5e6')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
