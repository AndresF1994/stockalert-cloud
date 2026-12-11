"""Reintentos del publicador del outbox (fase 4, F4-2).

Columnas nuevas y anulables: no modifica ni borra datos existentes.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0004'
down_revision: str | None = '0003'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column('outbox_evento', sa.Column('siguiente_intento_en', sa.DateTime(timezone=True), nullable=True))
    op.add_column('outbox_evento', sa.Column('ultimo_error', sa.String(length=120), nullable=True))


def downgrade() -> None:
    op.drop_column('outbox_evento', 'ultimo_error')
    op.drop_column('outbox_evento', 'siguiente_intento_en')
