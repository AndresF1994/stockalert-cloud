"""Auditoría, idempotencia, outbox, stock mínimo y alertas."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, marca_tiempo, pk_id

RESULTADO_EXITO = "EXITO"
RESULTADO_RECHAZO = "RECHAZO"


class OperacionAuditoria(Base):
    """Historial de operaciones (RF9). Inmutable (trigger en BD).
    PN-11 (retención y auditoría de lecturas) sigue PENDIENTE: solo se
    registran operaciones de escritura y rechazos relevantes."""

    __tablename__ = "operacion_auditoria"

    id: Mapped[int] = pk_id()
    registrado_en: Mapped[datetime] = marca_tiempo()
    usuario_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("usuario.id", ondelete="RESTRICT"), index=True
    )
    sede_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("sede.id", ondelete="RESTRICT")
    )
    operacion: Mapped[str] = mapped_column(String(60))
    entidad: Mapped[str] = mapped_column(String(60))
    entidad_id: Mapped[str | None] = mapped_column(String(64))
    resultado: Mapped[str] = mapped_column(String(10))
    detalle: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    correlation_id: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        CheckConstraint("resultado IN ('EXITO', 'RECHAZO')", name="resultado_valido"),
        Index("ix_operacion_auditoria_entidad", "entidad", "entidad_id"),
    )


class Idempotencia(Base):
    """Claves de idempotencia por usuario y operación (R9)."""

    __tablename__ = "idempotencia"

    usuario_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("usuario.id", ondelete="RESTRICT"), primary_key=True
    )
    operacion: Mapped[str] = mapped_column(String(60), primary_key=True)
    clave: Mapped[str] = mapped_column(String(100), primary_key=True)
    hash_peticion: Mapped[str] = mapped_column(String(64))
    codigo_http: Mapped[int | None] = mapped_column(Integer)
    respuesta: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    creada_en: Mapped[datetime] = marca_tiempo()

    __table_args__ = (
        CheckConstraint("length(clave) BETWEEN 8 AND 100", name="clave_longitud"),
    )


class OutboxEvento(Base):
    """Transactional Outbox: se escribe en la misma transacción que el cambio de
    negocio; el publicador (app/services/publicador_outbox.py, F4-2) lo envía
    después. Su modalidad de ejecución sigue pendiente (PT-03)."""

    __tablename__ = "outbox_evento"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tipo_evento: Mapped[str] = mapped_column(String(80))
    agregado: Mapped[str] = mapped_column(String(40))
    agregado_id: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    creado_en: Mapped[datetime] = marca_tiempo()
    publicado_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    intentos: Mapped[int] = mapped_column(Integer, server_default="0")
    siguiente_intento_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ultimo_error: Mapped[str | None] = mapped_column(String(120))

    __table_args__ = (
        CheckConstraint("intentos >= 0", name="intentos_no_negativos"),
        Index(
            "ix_outbox_evento_pendientes",
            "creado_en",
            postgresql_where=text("publicado_en IS NULL"),
        ),
    )


class EventoProcesado(Base):
    """F4-3: eventos ya aplicados por el consumidor (desduplicación). Se inserta
    en la misma transacción que el efecto del evento."""

    __tablename__ = "evento_procesado"

    evento_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    tipo_evento: Mapped[str] = mapped_column(String(80))
    resultado: Mapped[str] = mapped_column(String(20))
    procesado_en: Mapped[datetime] = marca_tiempo()

    __table_args__ = (
        CheckConstraint("resultado IN ('PROCESADO', 'IGNORADO')", name="resultado_valido"),
    )


class StockMinimo(Base):
    """PN-03 (APROBADO): mínimo por (sede, presentación)."""

    __tablename__ = "stock_minimo"

    sede_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("sede.id", ondelete="RESTRICT"), primary_key=True
    )
    presentacion_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("presentacion.id", ondelete="RESTRICT"), primary_key=True
    )
    cantidad_minima: Mapped[int] = mapped_column(Integer)
    actualizado_en: Mapped[datetime] = marca_tiempo()

    __table_args__ = (
        CheckConstraint("cantidad_minima >= 0", name="minimo_no_negativo"),
    )


ALERTA_STOCK_MINIMO = "STOCK_MINIMO"
ALERTA_VENCIMIENTO = "VENCIMIENTO"


class Alerta(Base):
    """Estructura inicial de alertas (la generación es de la fase 4).
    PN-03: una sola alerta abierta por objeto y tipo."""

    __tablename__ = "alerta"

    id: Mapped[int] = pk_id()
    tipo: Mapped[str] = mapped_column(String(20))
    sede_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("sede.id", ondelete="RESTRICT")
    )
    presentacion_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("presentacion.id", ondelete="RESTRICT")
    )
    lote_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("lote.id", ondelete="RESTRICT")
    )
    estado: Mapped[str] = mapped_column(String(10), server_default="ABIERTA")
    detalle: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    abierta_en: Mapped[datetime] = marca_tiempo()
    cerrada_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("tipo IN ('STOCK_MINIMO', 'VENCIMIENTO')", name="tipo_valido"),
        CheckConstraint("estado IN ('ABIERTA', 'CERRADA')", name="estado_valido"),
        CheckConstraint(
            "(estado = 'ABIERTA') = (cerrada_en IS NULL)", name="cierre_segun_estado"
        ),
        CheckConstraint(
            "(tipo = 'STOCK_MINIMO' AND presentacion_id IS NOT NULL AND lote_id IS NULL)"
            " OR (tipo = 'VENCIMIENTO' AND lote_id IS NOT NULL)",
            name="objeto_segun_tipo",
        ),
        Index(
            "uq_alerta_abierta_por_objeto",
            "tipo",
            "sede_id",
            func.coalesce(text("presentacion_id"), 0),
            func.coalesce(text("lote_id"), 0),
            unique=True,
            postgresql_where=text("estado = 'ABIERTA'"),
        ),
    )
