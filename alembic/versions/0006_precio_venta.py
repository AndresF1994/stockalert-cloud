"""Precio de venta por presentación, único para la cadena.

Tabla nueva: no modifica ni borra datos existentes.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0006'
down_revision: str | None = '0005'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'precio_venta',
        sa.Column('presentacion_id', sa.BigInteger(), nullable=False),
        sa.Column('precio_cop', sa.Integer(), nullable=False),
        sa.Column('actualizado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('precio_cop > 0', name=op.f('ck_precio_venta_precio_positivo')),
        sa.ForeignKeyConstraint(['presentacion_id'], ['presentacion.id'],
                                name=op.f('fk_precio_venta_presentacion_id_presentacion'), ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('presentacion_id', name=op.f('pk_precio_venta')),
    )


def downgrade() -> None:
    op.drop_table('precio_venta')
