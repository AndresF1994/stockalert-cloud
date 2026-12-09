"""Esquema inicial de StockAlert Cloud (fase 1).

Revision ID: 0001
Revises:
Create Date: 2026-12-08 18:27:09.408886
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0001'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('fabricante',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('nombre', sa.String(length=160), nullable=False),
    sa.Column('activo', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('creado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("btrim(nombre) <> ''", name=op.f('ck_fabricante_nombre_no_vacio')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_fabricante')),
    sa.UniqueConstraint('nombre', name=op.f('uq_fabricante_nombre'))
    )
    op.create_table('medicamento',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('nombre', sa.String(length=160), nullable=False),
    sa.Column('principio_activo', sa.String(length=160), nullable=False),
    sa.Column('activo', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('creado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("btrim(nombre) <> ''", name=op.f('ck_medicamento_nombre_no_vacio')),
    sa.CheckConstraint("btrim(principio_activo) <> ''", name=op.f('ck_medicamento_principio_no_vacio')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_medicamento')),
    sa.UniqueConstraint('nombre', name=op.f('uq_medicamento_nombre'))
    )
    op.create_table('motivo_ajuste',
    sa.Column('codigo', sa.String(length=40), nullable=False),
    sa.Column('descripcion', sa.String(length=160), nullable=False),
    sa.Column('requiere_observacion', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.PrimaryKeyConstraint('codigo', name=op.f('pk_motivo_ajuste'))
    )
    op.create_table('outbox_evento',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('tipo_evento', sa.String(length=80), nullable=False),
    sa.Column('agregado', sa.String(length=40), nullable=False),
    sa.Column('agregado_id', sa.String(length=64), nullable=False),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('creado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('publicado_en', sa.DateTime(timezone=True), nullable=True),
    sa.Column('intentos', sa.Integer(), server_default='0', nullable=False),
    sa.CheckConstraint('intentos >= 0', name=op.f('ck_outbox_evento_intentos_no_negativos')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_outbox_evento'))
    )
    op.create_index('ix_outbox_evento_pendientes', 'outbox_evento', ['creado_en'], unique=False, postgresql_where=sa.text('publicado_en IS NULL'))
    op.create_table('sede',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('codigo', sa.String(length=20), nullable=False),
    sa.Column('nombre', sa.String(length=120), nullable=False),
    sa.Column('activa', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('creada_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("btrim(codigo) <> ''", name=op.f('ck_sede_codigo_no_vacio')),
    sa.CheckConstraint("btrim(nombre) <> ''", name=op.f('ck_sede_nombre_no_vacio')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_sede')),
    sa.UniqueConstraint('codigo', name=op.f('uq_sede_codigo')),
    sa.UniqueConstraint('nombre', name=op.f('uq_sede_nombre'))
    )
    op.create_table('tipo_movimiento',
    sa.Column('codigo', sa.String(length=30), nullable=False),
    sa.Column('descripcion', sa.String(length=160), nullable=False),
    sa.Column('signo', sa.SmallInteger(), nullable=False),
    sa.CheckConstraint('signo IN (-1, 1)', name=op.f('ck_tipo_movimiento_signo_valido')),
    sa.PrimaryKeyConstraint('codigo', name=op.f('pk_tipo_movimiento'))
    )
    op.create_table('usuario',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('uid_externo', sa.String(length=128), nullable=False),
    sa.Column('nombre_visible', sa.String(length=120), nullable=False),
    sa.Column('activo', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('creado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("btrim(uid_externo) <> ''", name=op.f('ck_usuario_uid_no_vacio')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_usuario')),
    sa.UniqueConstraint('uid_externo', name=op.f('uq_usuario_uid_externo'))
    )
    op.create_table('asignacion_rol',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('usuario_id', sa.BigInteger(), nullable=False),
    sa.Column('rol', sa.String(length=20), nullable=False),
    sa.Column('sede_id', sa.BigInteger(), nullable=True),
    sa.Column('asignada_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(rol = 'ADMINISTRADOR' AND sede_id IS NULL) OR (rol = 'OPERADOR' AND sede_id IS NOT NULL)", name=op.f('ck_asignacion_rol_sede_segun_rol')),
    sa.CheckConstraint("rol IN ('ADMINISTRADOR', 'OPERADOR')", name=op.f('ck_asignacion_rol_rol_valido')),
    sa.ForeignKeyConstraint(['sede_id'], ['sede.id'], name=op.f('fk_asignacion_rol_sede_id_sede'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuario.id'], name=op.f('fk_asignacion_rol_usuario_id_usuario'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_asignacion_rol')),
    sa.UniqueConstraint('usuario_id', name=op.f('uq_asignacion_rol_usuario_id'))
    )
    op.create_index(op.f('ix_asignacion_rol_sede_id'), 'asignacion_rol', ['sede_id'], unique=False)
    op.create_table('idempotencia',
    sa.Column('usuario_id', sa.BigInteger(), nullable=False),
    sa.Column('operacion', sa.String(length=60), nullable=False),
    sa.Column('clave', sa.String(length=100), nullable=False),
    sa.Column('hash_peticion', sa.String(length=64), nullable=False),
    sa.Column('codigo_http', sa.Integer(), nullable=True),
    sa.Column('respuesta', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('creada_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('length(clave) BETWEEN 8 AND 100', name=op.f('ck_idempotencia_clave_longitud')),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuario.id'], name=op.f('fk_idempotencia_usuario_id_usuario'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('usuario_id', 'operacion', 'clave', name=op.f('pk_idempotencia'))
    )
    op.create_table('operacion_auditoria',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('registrado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('usuario_id', sa.BigInteger(), nullable=True),
    sa.Column('sede_id', sa.BigInteger(), nullable=True),
    sa.Column('operacion', sa.String(length=60), nullable=False),
    sa.Column('entidad', sa.String(length=60), nullable=False),
    sa.Column('entidad_id', sa.String(length=64), nullable=True),
    sa.Column('resultado', sa.String(length=10), nullable=False),
    sa.Column('detalle', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('correlation_id', sa.String(length=64), nullable=True),
    sa.CheckConstraint("resultado IN ('EXITO', 'RECHAZO')", name=op.f('ck_operacion_auditoria_resultado_valido')),
    sa.ForeignKeyConstraint(['sede_id'], ['sede.id'], name=op.f('fk_operacion_auditoria_sede_id_sede'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuario.id'], name=op.f('fk_operacion_auditoria_usuario_id_usuario'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_operacion_auditoria'))
    )
    op.create_index('ix_operacion_auditoria_entidad', 'operacion_auditoria', ['entidad', 'entidad_id'], unique=False)
    op.create_index(op.f('ix_operacion_auditoria_usuario_id'), 'operacion_auditoria', ['usuario_id'], unique=False)
    op.create_table('presentacion',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('medicamento_id', sa.BigInteger(), nullable=False),
    sa.Column('descripcion', sa.String(length=200), nullable=False),
    sa.Column('forma_farmaceutica', sa.String(length=80), nullable=False),
    sa.Column('concentracion', sa.String(length=80), nullable=False),
    sa.Column('unidad', sa.String(length=40), nullable=False),
    sa.Column('control_especial', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('requiere_formula', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('cadena_frio', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('registro_sanitario', sa.String(length=60), nullable=True),
    sa.Column('activa', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('creada_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("btrim(descripcion) <> ''", name=op.f('ck_presentacion_descripcion_no_vacia')),
    sa.CheckConstraint("btrim(unidad) <> ''", name=op.f('ck_presentacion_unidad_no_vacia')),
    sa.ForeignKeyConstraint(['medicamento_id'], ['medicamento.id'], name=op.f('fk_presentacion_medicamento_id_medicamento'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_presentacion')),
    sa.UniqueConstraint('medicamento_id', 'descripcion', name=op.f('uq_presentacion_medicamento_id_descripcion'))
    )
    op.create_index(op.f('ix_presentacion_medicamento_id'), 'presentacion', ['medicamento_id'], unique=False)
    op.create_table('lote',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('presentacion_id', sa.BigInteger(), nullable=False),
    sa.Column('fabricante_id', sa.BigInteger(), nullable=False),
    sa.Column('numero', sa.String(length=60), nullable=False),
    sa.Column('fecha_vencimiento', sa.Date(), nullable=False),
    sa.Column('creado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("btrim(numero) <> ''", name=op.f('ck_lote_numero_no_vacio')),
    sa.ForeignKeyConstraint(['fabricante_id'], ['fabricante.id'], name=op.f('fk_lote_fabricante_id_fabricante'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['presentacion_id'], ['presentacion.id'], name=op.f('fk_lote_presentacion_id_presentacion'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_lote')),
    sa.UniqueConstraint('presentacion_id', 'fabricante_id', 'numero', name=op.f('uq_lote_presentacion_id_fabricante_id_numero'))
    )
    op.create_index(op.f('ix_lote_fabricante_id'), 'lote', ['fabricante_id'], unique=False)
    op.create_index('ix_lote_presentacion_vencimiento', 'lote', ['presentacion_id', 'fecha_vencimiento'], unique=False)
    op.create_table('stock_minimo',
    sa.Column('sede_id', sa.BigInteger(), nullable=False),
    sa.Column('presentacion_id', sa.BigInteger(), nullable=False),
    sa.Column('cantidad_minima', sa.Integer(), nullable=False),
    sa.Column('actualizado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('cantidad_minima >= 0', name=op.f('ck_stock_minimo_minimo_no_negativo')),
    sa.ForeignKeyConstraint(['presentacion_id'], ['presentacion.id'], name=op.f('fk_stock_minimo_presentacion_id_presentacion'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['sede_id'], ['sede.id'], name=op.f('fk_stock_minimo_sede_id_sede'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('sede_id', 'presentacion_id', name=op.f('pk_stock_minimo'))
    )
    op.create_table('alerta',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('tipo', sa.String(length=20), nullable=False),
    sa.Column('sede_id', sa.BigInteger(), nullable=False),
    sa.Column('presentacion_id', sa.BigInteger(), nullable=True),
    sa.Column('lote_id', sa.BigInteger(), nullable=True),
    sa.Column('estado', sa.String(length=10), server_default='ABIERTA', nullable=False),
    sa.Column('detalle', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('abierta_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('cerrada_en', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("(estado = 'ABIERTA') = (cerrada_en IS NULL)", name=op.f('ck_alerta_cierre_segun_estado')),
    sa.CheckConstraint("(tipo = 'STOCK_MINIMO' AND presentacion_id IS NOT NULL AND lote_id IS NULL) OR (tipo = 'VENCIMIENTO' AND lote_id IS NOT NULL)", name=op.f('ck_alerta_objeto_segun_tipo')),
    sa.CheckConstraint("estado IN ('ABIERTA', 'CERRADA')", name=op.f('ck_alerta_estado_valido')),
    sa.CheckConstraint("tipo IN ('STOCK_MINIMO', 'VENCIMIENTO')", name=op.f('ck_alerta_tipo_valido')),
    sa.ForeignKeyConstraint(['lote_id'], ['lote.id'], name=op.f('fk_alerta_lote_id_lote'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['presentacion_id'], ['presentacion.id'], name=op.f('fk_alerta_presentacion_id_presentacion'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['sede_id'], ['sede.id'], name=op.f('fk_alerta_sede_id_sede'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_alerta'))
    )
    op.create_index('uq_alerta_abierta_por_objeto', 'alerta', ['tipo', 'sede_id', sa.literal_column('coalesce(presentacion_id, 0)'), sa.literal_column('coalesce(lote_id, 0)')], unique=True, postgresql_where=sa.text("estado = 'ABIERTA'"))
    op.create_table('existencia',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('sede_id', sa.BigInteger(), nullable=False),
    sa.Column('lote_id', sa.BigInteger(), nullable=False),
    sa.Column('cantidad_fisica', sa.Integer(), server_default='0', nullable=False),
    sa.Column('cantidad_reservada', sa.Integer(), server_default='0', nullable=False),
    sa.Column('bloqueada', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('actualizada_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('cantidad_fisica >= 0', name=op.f('ck_existencia_fisica_no_negativa')),
    sa.CheckConstraint('cantidad_reservada <= cantidad_fisica', name=op.f('ck_existencia_reservada_no_supera_fisica')),
    sa.CheckConstraint('cantidad_reservada >= 0', name=op.f('ck_existencia_reservada_no_negativa')),
    sa.ForeignKeyConstraint(['lote_id'], ['lote.id'], name=op.f('fk_existencia_lote_id_lote'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['sede_id'], ['sede.id'], name=op.f('fk_existencia_sede_id_sede'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_existencia')),
    sa.UniqueConstraint('sede_id', 'lote_id', name=op.f('uq_existencia_sede_id_lote_id'))
    )
    op.create_index(op.f('ix_existencia_lote_id'), 'existencia', ['lote_id'], unique=False)
    op.create_table('bloqueo_existencia',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('existencia_id', sa.BigInteger(), nullable=False),
    sa.Column('accion', sa.String(length=12), nullable=False),
    sa.Column('motivo', sa.String(length=300), nullable=False),
    sa.Column('usuario_id', sa.BigInteger(), nullable=False),
    sa.Column('registrado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("accion IN ('BLOQUEO', 'DESBLOQUEO')", name=op.f('ck_bloqueo_existencia_accion_valida')),
    sa.CheckConstraint("btrim(motivo) <> ''", name=op.f('ck_bloqueo_existencia_motivo_no_vacio')),
    sa.ForeignKeyConstraint(['existencia_id'], ['existencia.id'], name=op.f('fk_bloqueo_existencia_existencia_id_existencia'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuario.id'], name=op.f('fk_bloqueo_existencia_usuario_id_usuario'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_bloqueo_existencia'))
    )
    op.create_index(op.f('ix_bloqueo_existencia_existencia_id'), 'bloqueo_existencia', ['existencia_id'], unique=False)
    op.create_table('reserva',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('codigo', sa.String(length=20), nullable=False),
    sa.Column('sede_solicitante_id', sa.BigInteger(), nullable=False),
    sa.Column('sede_recogida_id', sa.BigInteger(), nullable=False),
    sa.Column('presentacion_id', sa.BigInteger(), nullable=False),
    sa.Column('cantidad', sa.Integer(), nullable=False),
    sa.Column('estado', sa.String(length=12), server_default='ACTIVA', nullable=False),
    sa.Column('creada_por', sa.BigInteger(), nullable=False),
    sa.Column('creada_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('expira_en', sa.DateTime(timezone=True), nullable=False),
    sa.Column('cerrada_en', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cerrada_por', sa.BigInteger(), nullable=True),
    sa.Column('cierre_por_sistema', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('motivo_cierre', sa.String(length=40), nullable=True),
    sa.Column('movimiento_cierre_id', sa.BigInteger(), nullable=True),
    sa.Column('bloqueo_cierre_id', sa.BigInteger(), nullable=True),
    sa.CheckConstraint("(estado = 'ACTIVA') = (cerrada_en IS NULL)", name=op.f('ck_reserva_cierre_segun_estado')),
    sa.CheckConstraint("estado <> 'COMPLETADA' OR movimiento_cierre_id IS NOT NULL", name=op.f('ck_reserva_completada_con_salida')),
    sa.CheckConstraint("estado = 'ACTIVA' OR motivo_cierre IS NOT NULL", name=op.f('ck_reserva_motivo_al_cerrar')),
    sa.CheckConstraint("estado IN ('ACTIVA', 'COMPLETADA', 'CANCELADA', 'EXPIRADA')", name=op.f('ck_reserva_estado_valido')),
    sa.CheckConstraint('cantidad > 0', name=op.f('ck_reserva_cantidad_positiva')),
    sa.CheckConstraint('cerrada_por IS NULL OR NOT cierre_por_sistema', name=op.f('ck_reserva_cierre_usuario_o_sistema')),
    sa.CheckConstraint('expira_en > creada_en', name=op.f('ck_reserva_expira_despues_de_crear')),
    sa.CheckConstraint('sede_solicitante_id <> sede_recogida_id', name=op.f('ck_reserva_sedes_distintas')),
    sa.ForeignKeyConstraint(['bloqueo_cierre_id'], ['bloqueo_existencia.id'], name=op.f('fk_reserva_bloqueo_cierre_id_bloqueo_existencia'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['cerrada_por'], ['usuario.id'], name=op.f('fk_reserva_cerrada_por_usuario'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['creada_por'], ['usuario.id'], name=op.f('fk_reserva_creada_por_usuario'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['presentacion_id'], ['presentacion.id'], name=op.f('fk_reserva_presentacion_id_presentacion'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['sede_recogida_id'], ['sede.id'], name=op.f('fk_reserva_sede_recogida_id_sede'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['sede_solicitante_id'], ['sede.id'], name=op.f('fk_reserva_sede_solicitante_id_sede'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_reserva')),
    sa.UniqueConstraint('codigo', name=op.f('uq_reserva_codigo'))
    )
    op.create_index('ix_reserva_activa_expira_en', 'reserva', ['expira_en'], unique=False, postgresql_where=sa.text("estado = 'ACTIVA'"))
    op.create_index(op.f('ix_reserva_presentacion_id'), 'reserva', ['presentacion_id'], unique=False)
    op.create_index('ix_reserva_recogida_estado', 'reserva', ['sede_recogida_id', 'estado'], unique=False)
    op.create_index('ix_reserva_solicitante_estado', 'reserva', ['sede_solicitante_id', 'estado'], unique=False)
    op.create_table('movimiento',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('tipo_codigo', sa.String(length=30), nullable=False),
    sa.Column('sede_id', sa.BigInteger(), nullable=False),
    sa.Column('usuario_id', sa.BigInteger(), nullable=False),
    sa.Column('motivo_ajuste_codigo', sa.String(length=40), nullable=True),
    sa.Column('observacion', sa.Text(), nullable=True),
    sa.Column('reserva_id', sa.BigInteger(), nullable=True),
    sa.Column('correlation_id', sa.String(length=64), nullable=True),
    sa.Column('registrado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(tipo_codigo = 'SALIDA_RESERVA') = (reserva_id IS NOT NULL)", name=op.f('ck_movimiento_reserva_solo_en_salida_reserva')),
    sa.CheckConstraint("(tipo_codigo IN ('AJUSTE_POSITIVO', 'AJUSTE_NEGATIVO')) = (motivo_ajuste_codigo IS NOT NULL)", name=op.f('ck_movimiento_motivo_solo_en_ajustes')),
    sa.ForeignKeyConstraint(['motivo_ajuste_codigo'], ['motivo_ajuste.codigo'], name=op.f('fk_movimiento_motivo_ajuste_codigo_motivo_ajuste'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['reserva_id'], ['reserva.id'], name=op.f('fk_movimiento_reserva_id_reserva'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['sede_id'], ['sede.id'], name=op.f('fk_movimiento_sede_id_sede'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['tipo_codigo'], ['tipo_movimiento.codigo'], name=op.f('fk_movimiento_tipo_codigo_tipo_movimiento'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuario.id'], name=op.f('fk_movimiento_usuario_id_usuario'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_movimiento'))
    )
    op.create_index(op.f('ix_movimiento_reserva_id'), 'movimiento', ['reserva_id'], unique=False)
    op.create_index('ix_movimiento_sede_registrado', 'movimiento', ['sede_id', 'registrado_en'], unique=False)
    op.create_table('reserva_asignacion',
    sa.Column('reserva_id', sa.BigInteger(), nullable=False),
    sa.Column('existencia_id', sa.BigInteger(), nullable=False),
    sa.Column('cantidad', sa.Integer(), nullable=False),
    sa.CheckConstraint('cantidad > 0', name=op.f('ck_reserva_asignacion_cantidad_positiva')),
    sa.ForeignKeyConstraint(['existencia_id'], ['existencia.id'], name=op.f('fk_reserva_asignacion_existencia_id_existencia'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['reserva_id'], ['reserva.id'], name=op.f('fk_reserva_asignacion_reserva_id_reserva'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('reserva_id', 'existencia_id', name=op.f('pk_reserva_asignacion'))
    )
    op.create_index(op.f('ix_reserva_asignacion_existencia_id'), 'reserva_asignacion', ['existencia_id'], unique=False)
    op.create_table('reserva_historial',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('reserva_id', sa.BigInteger(), nullable=False),
    sa.Column('estado_anterior', sa.String(length=12), nullable=True),
    sa.Column('estado_nuevo', sa.String(length=12), nullable=False),
    sa.Column('usuario_id', sa.BigInteger(), nullable=True),
    sa.Column('por_sistema', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('motivo', sa.String(length=40), nullable=True),
    sa.Column('registrado_en', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('(usuario_id IS NOT NULL) <> por_sistema', name=op.f('ck_reserva_historial_autor_usuario_o_sistema')),
    sa.ForeignKeyConstraint(['reserva_id'], ['reserva.id'], name=op.f('fk_reserva_historial_reserva_id_reserva'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuario.id'], name=op.f('fk_reserva_historial_usuario_id_usuario'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_reserva_historial'))
    )
    op.create_index(op.f('ix_reserva_historial_reserva_id'), 'reserva_historial', ['reserva_id'], unique=False)
    op.create_table('movimiento_detalle',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('movimiento_id', sa.BigInteger(), nullable=False),
    sa.Column('existencia_id', sa.BigInteger(), nullable=False),
    sa.Column('cantidad', sa.Integer(), nullable=False),
    sa.Column('fisica_resultante', sa.Integer(), nullable=False),
    sa.CheckConstraint('cantidad > 0', name=op.f('ck_movimiento_detalle_cantidad_positiva')),
    sa.CheckConstraint('fisica_resultante >= 0', name=op.f('ck_movimiento_detalle_resultante_no_negativa')),
    sa.ForeignKeyConstraint(['existencia_id'], ['existencia.id'], name=op.f('fk_movimiento_detalle_existencia_id_existencia'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['movimiento_id'], ['movimiento.id'], name=op.f('fk_movimiento_detalle_movimiento_id_movimiento'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_movimiento_detalle')),
    sa.UniqueConstraint('movimiento_id', 'existencia_id', name=op.f('uq_movimiento_detalle_movimiento_id_existencia_id'))
    )
    op.create_index(op.f('ix_movimiento_detalle_existencia_id'), 'movimiento_detalle', ['existencia_id'], unique=False)
    # Referencia circular reserva <-> movimiento: se crea al final.
    op.create_foreign_key('fk_reserva_movimiento_cierre_id_movimiento', 'reserva', 'movimiento', ['movimiento_cierre_id'], ['id'], ondelete='RESTRICT')
    _crear_triggers_inmutabilidad()
    _cargar_catalogos()


def downgrade() -> None:
    for tabla in TABLAS_INMUTABLES:
        op.execute(f'DROP TRIGGER IF EXISTS trg_{tabla}_inmutable ON {tabla}')
    op.execute('DROP FUNCTION IF EXISTS impedir_modificacion()')
    op.drop_constraint('fk_reserva_movimiento_cierre_id_movimiento', 'reserva', type_='foreignkey')
    op.drop_index(op.f('ix_movimiento_detalle_existencia_id'), table_name='movimiento_detalle')
    op.drop_table('movimiento_detalle')
    op.drop_index(op.f('ix_reserva_historial_reserva_id'), table_name='reserva_historial')
    op.drop_table('reserva_historial')
    op.drop_index(op.f('ix_reserva_asignacion_existencia_id'), table_name='reserva_asignacion')
    op.drop_table('reserva_asignacion')
    op.drop_index('ix_movimiento_sede_registrado', table_name='movimiento')
    op.drop_index(op.f('ix_movimiento_reserva_id'), table_name='movimiento')
    op.drop_table('movimiento')
    op.drop_index('ix_reserva_solicitante_estado', table_name='reserva')
    op.drop_index('ix_reserva_recogida_estado', table_name='reserva')
    op.drop_index(op.f('ix_reserva_presentacion_id'), table_name='reserva')
    op.drop_index('ix_reserva_activa_expira_en', table_name='reserva', postgresql_where=sa.text("estado = 'ACTIVA'"))
    op.drop_table('reserva')
    op.drop_index(op.f('ix_bloqueo_existencia_existencia_id'), table_name='bloqueo_existencia')
    op.drop_table('bloqueo_existencia')
    op.drop_index(op.f('ix_existencia_lote_id'), table_name='existencia')
    op.drop_table('existencia')
    op.drop_index('uq_alerta_abierta_por_objeto', table_name='alerta', postgresql_where=sa.text("estado = 'ABIERTA'"))
    op.drop_table('alerta')
    op.drop_table('stock_minimo')
    op.drop_index('ix_lote_presentacion_vencimiento', table_name='lote')
    op.drop_index(op.f('ix_lote_fabricante_id'), table_name='lote')
    op.drop_table('lote')
    op.drop_index(op.f('ix_presentacion_medicamento_id'), table_name='presentacion')
    op.drop_table('presentacion')
    op.drop_index(op.f('ix_operacion_auditoria_usuario_id'), table_name='operacion_auditoria')
    op.drop_index('ix_operacion_auditoria_entidad', table_name='operacion_auditoria')
    op.drop_table('operacion_auditoria')
    op.drop_table('idempotencia')
    op.drop_index(op.f('ix_asignacion_rol_sede_id'), table_name='asignacion_rol')
    op.drop_table('asignacion_rol')
    op.drop_table('usuario')
    op.drop_table('tipo_movimiento')
    op.drop_table('sede')
    op.drop_index('ix_outbox_evento_pendientes', table_name='outbox_evento', postgresql_where=sa.text('publicado_en IS NULL'))
    op.drop_table('outbox_evento')
    op.drop_table('motivo_ajuste')
    op.drop_table('medicamento')
    op.drop_table('fabricante')


# Tablas de trazabilidad: solo admiten INSERT (RF9, movimientos inmutables).
TABLAS_INMUTABLES = (
    "movimiento",
    "movimiento_detalle",
    "bloqueo_existencia",
    "reserva_historial",
    "operacion_auditoria",
)


def _crear_triggers_inmutabilidad() -> None:
    op.execute(
        """
        CREATE FUNCTION impedir_modificacion() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'La tabla % es inmutable: no admite %', TG_TABLE_NAME, TG_OP
                USING ERRCODE = 'restrict_violation';
        END;
        $$
        """
    )
    for tabla in TABLAS_INMUTABLES:
        op.execute(
            f"CREATE TRIGGER trg_{tabla}_inmutable BEFORE UPDATE OR DELETE ON {tabla} "
            "FOR EACH ROW EXECUTE FUNCTION impedir_modificacion()"
        )


def _cargar_catalogos() -> None:
    tipo = sa.table(
        "tipo_movimiento",
        sa.column("codigo", sa.String),
        sa.column("descripcion", sa.String),
        sa.column("signo", sa.SmallInteger),
    )
    op.bulk_insert(
        tipo,
        [
            {"codigo": "ENTRADA", "descripcion": "Entrada de inventario", "signo": 1},
            {"codigo": "SALIDA", "descripcion": "Salida de inventario", "signo": -1},
            {"codigo": "AJUSTE_POSITIVO", "descripcion": "Ajuste que aumenta la existencia", "signo": 1},
            {"codigo": "AJUSTE_NEGATIVO", "descripcion": "Ajuste que disminuye la existencia", "signo": -1},
            {"codigo": "SALIDA_RESERVA", "descripcion": "Salida por entrega de una reserva", "signo": -1},
        ],
    )
    # PN-08 (APROBADO): lista cerrada de motivos de ajuste.
    motivo = sa.table(
        "motivo_ajuste",
        sa.column("codigo", sa.String),
        sa.column("descripcion", sa.String),
        sa.column("requiere_observacion", sa.Boolean),
    )
    op.bulk_insert(
        motivo,
        [
            {"codigo": "CONTEO_FISICO", "descripcion": "Conteo físico", "requiere_observacion": False},
            {"codigo": "DANO_ROTURA", "descripcion": "Daño o rotura", "requiere_observacion": False},
            {"codigo": "VENCIMIENTO_DESTRUCCION", "descripcion": "Vencimiento o destrucción", "requiere_observacion": False},
            {"codigo": "ERROR_REGISTRO", "descripcion": "Error de registro", "requiere_observacion": False},
            {"codigo": "OTRO", "descripcion": "Otro (observación obligatoria)", "requiere_observacion": True},
        ],
    )
