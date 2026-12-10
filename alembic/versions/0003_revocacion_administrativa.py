"""Motivo de revocación ADMINISTRATIVA para sesiones (fase 3, C9).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = '0003'
down_revision: str | None = '0002'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NOMBRE = op.f('ck_sesion_motivo_revocacion_valido')  # nombre final (sin convención)
_BASE = "'CIERRE', 'REVOCACION_INDIVIDUAL', 'REVOCACION_TOTAL', 'REEMPLAZADA'"


def upgrade() -> None:
    op.drop_constraint(_NOMBRE, 'sesion', type_='check')
    op.create_check_constraint(
        _NOMBRE, 'sesion', f"motivo_revocacion IS NULL OR motivo_revocacion IN ({_BASE}, 'ADMINISTRATIVA')"
    )


def downgrade() -> None:
    # Las sesiones revocadas administrativamente se conservan como revocación total.
    op.execute("UPDATE sesion SET motivo_revocacion = 'REVOCACION_TOTAL' WHERE motivo_revocacion = 'ADMINISTRATIVA'")
    op.drop_constraint(_NOMBRE, 'sesion', type_='check')
    op.create_check_constraint(_NOMBRE, 'sesion', f"motivo_revocacion IS NULL OR motivo_revocacion IN ({_BASE})")
