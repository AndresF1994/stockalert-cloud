"""Existencias por sede y lote, bloqueos y movimientos (inmutables)."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, marca_tiempo, pk_id
from app.models.catalogo import Lote, Sede

# Tipos de movimiento (catálogo cargado por la migración inicial).
TIPO_ENTRADA = "ENTRADA"
TIPO_SALIDA = "SALIDA"
TIPO_AJUSTE_POSITIVO = "AJUSTE_POSITIVO"
TIPO_AJUSTE_NEGATIVO = "AJUSTE_NEGATIVO"
TIPO_SALIDA_RESERVA = "SALIDA_RESERVA"
TIPOS_AJUSTE = (TIPO_AJUSTE_POSITIVO, TIPO_AJUSTE_NEGATIVO)

ACCION_BLOQUEO = "BLOQUEO"
ACCION_DESBLOQUEO = "DESBLOQUEO"


class Existencia(Base):
    """Existencia de un lote en una sede.

    PT-02 (APROBADO): cantidad física (F) y reservada (R) como columnas con
    restricciones 0 <= R <= F. Disponible = F - R (nunca negativa).
    PN-07: el bloqueo es por (sede, lote).
    """

    __tablename__ = "existencia"

    id: Mapped[int] = pk_id()
    sede_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("sede.id", ondelete="RESTRICT")
    )
    lote_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("lote.id", ondelete="RESTRICT"), index=True
    )
    cantidad_fisica: Mapped[int] = mapped_column(Integer, server_default="0")
    cantidad_reservada: Mapped[int] = mapped_column(Integer, server_default="0")
    bloqueada: Mapped[bool] = mapped_column(Boolean, server_default=false())
    actualizada_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    sede: Mapped[Sede] = relationship()
    lote: Mapped[Lote] = relationship()

    __table_args__ = (
        UniqueConstraint("sede_id", "lote_id"),
        CheckConstraint("cantidad_fisica >= 0", name="fisica_no_negativa"),
        CheckConstraint("cantidad_reservada >= 0", name="reservada_no_negativa"),
        CheckConstraint(
            "cantidad_reservada <= cantidad_fisica", name="reservada_no_supera_fisica"
        ),
    )


class BloqueoExistencia(Base):
    """Registro inmutable de bloqueos y desbloqueos (trazabilidad, PN-01.A)."""

    __tablename__ = "bloqueo_existencia"

    id: Mapped[int] = pk_id()
    existencia_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("existencia.id", ondelete="RESTRICT"), index=True
    )
    accion: Mapped[str] = mapped_column(String(12))
    motivo: Mapped[str] = mapped_column(String(300))
    usuario_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("usuario.id", ondelete="RESTRICT")
    )
    registrado_en: Mapped[datetime] = marca_tiempo()

    __table_args__ = (
        CheckConstraint(
            f"accion IN ('{ACCION_BLOQUEO}', '{ACCION_DESBLOQUEO}')", name="accion_valida"
        ),
        CheckConstraint("btrim(motivo) <> ''", name="motivo_no_vacio"),
    )


class TipoMovimiento(Base):
    __tablename__ = "tipo_movimiento"

    codigo: Mapped[str] = mapped_column(String(30), primary_key=True)
    descripcion: Mapped[str] = mapped_column(String(160))
    signo: Mapped[int] = mapped_column(SmallInteger)

    __table_args__ = (CheckConstraint("signo IN (-1, 1)", name="signo_valido"),)


class MotivoAjuste(Base):
    """PN-08 (APROBADO): lista cerrada de motivos de ajuste."""

    __tablename__ = "motivo_ajuste"

    codigo: Mapped[str] = mapped_column(String(40), primary_key=True)
    descripcion: Mapped[str] = mapped_column(String(160))
    requiere_observacion: Mapped[bool] = mapped_column(Boolean, server_default=false())


class Movimiento(Base):
    """Cabecera de un movimiento de inventario. Inmutable (trigger en BD)."""

    __tablename__ = "movimiento"

    id: Mapped[int] = pk_id()
    tipo_codigo: Mapped[str] = mapped_column(
        String(30), ForeignKey("tipo_movimiento.codigo", ondelete="RESTRICT")
    )
    sede_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("sede.id", ondelete="RESTRICT")
    )
    usuario_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("usuario.id", ondelete="RESTRICT")
    )
    motivo_ajuste_codigo: Mapped[str | None] = mapped_column(
        String(40), ForeignKey("motivo_ajuste.codigo", ondelete="RESTRICT")
    )
    observacion: Mapped[str | None] = mapped_column(Text)
    reserva_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("reserva.id", ondelete="RESTRICT"), index=True
    )
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    registrado_en: Mapped[datetime] = marca_tiempo()

    detalles: Mapped[list["MovimientoDetalle"]] = relationship(
        back_populates="movimiento", order_by="MovimientoDetalle.id"
    )

    __table_args__ = (
        CheckConstraint(
            "(tipo_codigo IN ('AJUSTE_POSITIVO', 'AJUSTE_NEGATIVO')) = "
            "(motivo_ajuste_codigo IS NOT NULL)",
            name="motivo_solo_en_ajustes",
        ),
        CheckConstraint(
            "(tipo_codigo = 'SALIDA_RESERVA') = (reserva_id IS NOT NULL)",
            name="reserva_solo_en_salida_reserva",
        ),
        Index("ix_movimiento_sede_registrado", "sede_id", "registrado_en"),
    )


class MovimientoDetalle(Base):
    __tablename__ = "movimiento_detalle"

    id: Mapped[int] = pk_id()
    movimiento_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("movimiento.id", ondelete="RESTRICT")
    )
    existencia_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("existencia.id", ondelete="RESTRICT"), index=True
    )
    cantidad: Mapped[int] = mapped_column(Integer)
    # Saldo físico de la existencia después de aplicar el detalle (trazabilidad).
    fisica_resultante: Mapped[int] = mapped_column(Integer)

    movimiento: Mapped[Movimiento] = relationship(back_populates="detalles")
    existencia: Mapped[Existencia] = relationship()

    __table_args__ = (
        UniqueConstraint("movimiento_id", "existencia_id"),
        CheckConstraint("cantidad > 0", name="cantidad_positiva"),
        CheckConstraint("fisica_resultante >= 0", name="resultante_no_negativa"),
    )
