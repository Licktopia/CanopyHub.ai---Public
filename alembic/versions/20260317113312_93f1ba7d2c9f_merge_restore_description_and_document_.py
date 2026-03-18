"""merge restore description and document ids branches

Revision ID: 93f1ba7d2c9f
Revises: a8b9c0d1e2f3, 5df487e1342f
Create Date: 2026-03-17 11:33:12.038631
"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '93f1ba7d2c9f'
down_revision: Union[str, None] = ('a8b9c0d1e2f3', '5df487e1342f')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
