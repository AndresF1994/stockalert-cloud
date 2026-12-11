"""Desduplicación del consumidor de eventos (fase 4, F4-3).

Tabla nueva: no modifica ni borra datos existentes.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0005'
down_revision: str | None = '0004'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'evento_procesado',
        sa.Column('evento_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('tipo_evento', sa.String(length=80), nullable=False),
        sa.Column('resultado', sa.String(length=20), nullable=False),
        sa.Column('procesado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("resultado IN ('PROCESADO', 'IGNORADO')",
                           name=op.f('ck_evento_procesado_resultado_valido')),
        sa.PrimaryKeyConstraint('evento_id', name=op.f('pk_evento_procesado')),
    )


def downgrade() -> None:
    op.drop_table('evento_procesado')
