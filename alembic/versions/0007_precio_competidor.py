"""Precios de competidores extraídos por el Job de IA (ia_precios).

Tabla nueva: no modifica ni borra datos existentes.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0007'
down_revision: str | None = '0006'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'precio_competidor',
        sa.Column('presentacion_id', sa.BigInteger(), nullable=False),
        sa.Column('competidor', sa.String(length=120), nullable=False),
        sa.Column('nombre_en_pagina', sa.String(length=200), nullable=False),
        sa.Column('precio_cop', sa.Integer(), nullable=False),
        sa.Column('confianza', sa.String(length=10), nullable=False),
        sa.Column('extraido_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("btrim(competidor) <> ''", name=op.f('ck_precio_competidor_competidor_no_vacio')),
        sa.CheckConstraint("confianza IN ('alta', 'media', 'baja')",
                           name=op.f('ck_precio_competidor_confianza_valida')),
        sa.CheckConstraint('precio_cop > 0', name=op.f('ck_precio_competidor_precio_positivo')),
        sa.ForeignKeyConstraint(['presentacion_id'], ['presentacion.id'],
                                name=op.f('fk_precio_competidor_presentacion_id_presentacion'), ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('presentacion_id', 'competidor', name=op.f('pk_precio_competidor')),
    )


def downgrade() -> None:
    op.drop_table('precio_competidor')
