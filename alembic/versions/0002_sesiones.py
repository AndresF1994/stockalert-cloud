"""Sesiones de servidor revocables (fase 3, C6).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0002'
down_revision: str | None = '0001'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('sesion',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('usuario_id', sa.BigInteger(), nullable=False),
    sa.Column('uid_externo', sa.String(length=128), nullable=False),
    sa.Column('hash_identificador', sa.LargeBinary(), nullable=False),
    sa.Column('hash_csrf', sa.LargeBinary(), nullable=False),
    sa.Column('segundo_factor', sa.String(length=10), nullable=False),
    sa.Column('autenticado_en', sa.DateTime(timezone=True), nullable=False),
    sa.Column('creada_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('ultima_actividad_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('expira_en', sa.DateTime(timezone=True), nullable=False),
    sa.Column('revocada_en', sa.DateTime(timezone=True), nullable=True),
    sa.Column('motivo_revocacion', sa.String(length=30), nullable=True),
    sa.Column('dispositivo', sa.String(length=200), nullable=True),
    sa.CheckConstraint('octet_length(hash_identificador) = 32', name=op.f('ck_sesion_hash_identificador_sha256')),
    sa.CheckConstraint('octet_length(hash_csrf) = 32', name=op.f('ck_sesion_hash_csrf_sha256')),
    sa.CheckConstraint("segundo_factor = 'totp'", name=op.f('ck_sesion_mfa_totp')),
    sa.CheckConstraint('expira_en > creada_en', name=op.f('ck_sesion_expiracion_posterior')),
    sa.CheckConstraint('(revocada_en IS NULL) = (motivo_revocacion IS NULL)', name=op.f('ck_sesion_revocacion_coherente')),
    sa.CheckConstraint("motivo_revocacion IS NULL OR motivo_revocacion IN ('CIERRE', 'REVOCACION_INDIVIDUAL', 'REVOCACION_TOTAL', 'REEMPLAZADA')", name=op.f('ck_sesion_motivo_revocacion_valido')),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuario.id'], name=op.f('fk_sesion_usuario_id_usuario'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_sesion')),
    sa.UniqueConstraint('hash_identificador', name=op.f('uq_sesion_hash_identificador'))
    )
    op.create_index(op.f('ix_sesion_usuario_id'), 'sesion', ['usuario_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_sesion_usuario_id'), table_name='sesion')
    op.drop_table('sesion')
