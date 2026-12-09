"""Reservas entre sedes (PN-01 APROBADO) y su historial."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, marca_tiempo, pk_id

ESTADO_ACTIVA = "ACTIVA"
ESTADO_COMPLETADA = "COMPLETADA"
ESTADO_CANCELADA = "CANCELADA"
ESTADO_EXPIRADA = "EXPIRADA"
ESTADOS_FINALES = (ESTADO_COMPLETADA, ESTADO_CANCELADA, ESTADO_EXPIRADA)

MOTIVO_ENTREGA = "ENTREGA"
MOTIVO_CANCELACION_OPERADOR = "CANCELACION_OPERADOR"
MOTIVO_EXPIRACION = "EXPIRACION"
MOTIVO_LOTE_BLOQUEADO = "LOTE_BLOQUEADO"  # PN-01.A
MOTIVO_PERDIDA_INVENTARIO = "PERDIDA_INVENTARIO"  # PN-08


class Reserva(Base):
    __tablename__ = "reserva"

    id: Mapped[int] = pk_id()
    codigo: Mapped[str] = mapped_column(String(20), unique=True)
    sede_solicitante_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("sede.id", ondelete="RESTRICT")
    )
    sede_recogida_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("sede.id", ondelete="RESTRICT")
    )
    # PN-01.E: una presentación por reserva.
    presentacion_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("presentacion.id", ondelete="RESTRICT"), index=True
    )
    cantidad: Mapped[int] = mapped_column(Integer)
    estado: Mapped[str] = mapped_column(String(12), server_default=ESTADO_ACTIVA)
    creada_por: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("usuario.id", ondelete="RESTRICT")
    )
    creada_en: Mapped[datetime] = marca_tiempo()
    expira_en: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cerrada_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cerrada_por: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("usuario.id", ondelete="RESTRICT")
    )
    cierre_por_sistema: Mapped[bool] = mapped_column(Boolean, server_default=false())
    motivo_cierre: Mapped[str | None] = mapped_column(String(40))
    # Operación que cerró la reserva: salida de entrega o ajuste con liberación
    # (PN-08), o bloqueo del lote (PN-01.A).
    movimiento_cierre_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "movimiento.id",
            ondelete="RESTRICT",
            use_alter=True,
            name="fk_reserva_movimiento_cierre_id_movimiento",
        ),
    )
    bloqueo_cierre_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("bloqueo_existencia.id", ondelete="RESTRICT")
    )

    asignaciones: Mapped[list["ReservaAsignacion"]] = relationship(
        back_populates="reserva", order_by="ReservaAsignacion.existencia_id"
    )

    __table_args__ = (
        CheckConstraint("cantidad > 0", name="cantidad_positiva"),
        CheckConstraint(
            "estado IN ('ACTIVA', 'COMPLETADA', 'CANCELADA', 'EXPIRADA')",
            name="estado_valido",
        ),
        CheckConstraint(
            "sede_solicitante_id <> sede_recogida_id", name="sedes_distintas"
        ),
        CheckConstraint("expira_en > creada_en", name="expira_despues_de_crear"),
        CheckConstraint(
            "(estado = 'ACTIVA') = (cerrada_en IS NULL)", name="cierre_segun_estado"
        ),
        CheckConstraint(
            "estado = 'ACTIVA' OR motivo_cierre IS NOT NULL", name="motivo_al_cerrar"
        ),
        CheckConstraint(
            "estado <> 'COMPLETADA' OR movimiento_cierre_id IS NOT NULL",
            name="completada_con_salida",
        ),
        CheckConstraint(
            "cerrada_por IS NULL OR NOT cierre_por_sistema", name="cierre_usuario_o_sistema"
        ),
        Index(
            "ix_reserva_activa_expira_en",
            "expira_en",
            postgresql_where=text("estado = 'ACTIVA'"),
        ),
        Index("ix_reserva_recogida_estado", "sede_recogida_id", "estado"),
        Index("ix_reserva_solicitante_estado", "sede_solicitante_id", "estado"),
    )


class ReservaAsignacion(Base):
    """Unidades apartadas por una reserva en cada existencia (sede, lote).
    Las asignaciones no cambian después de crear la reserva."""

    __tablename__ = "reserva_asignacion"

    reserva_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("reserva.id", ondelete="RESTRICT"), primary_key=True
    )
    existencia_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("existencia.id", ondelete="RESTRICT"),
        primary_key=True,
        index=True,
    )
    cantidad: Mapped[int] = mapped_column(Integer)

    reserva: Mapped[Reserva] = relationship(back_populates="asignaciones")

    __table_args__ = (CheckConstraint("cantidad > 0", name="cantidad_positiva"),)


class ReservaHistorial(Base):
    """Transiciones de estado de una reserva. Inmutable (trigger en BD)."""

    __tablename__ = "reserva_historial"

    id: Mapped[int] = pk_id()
    reserva_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("reserva.id", ondelete="RESTRICT"), index=True
    )
    estado_anterior: Mapped[str | None] = mapped_column(String(12))
    estado_nuevo: Mapped[str] = mapped_column(String(12))
    usuario_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("usuario.id", ondelete="RESTRICT")
    )
    por_sistema: Mapped[bool] = mapped_column(Boolean, server_default=false())
    motivo: Mapped[str | None] = mapped_column(String(40))
    registrado_en: Mapped[datetime] = marca_tiempo()

    __table_args__ = (
        CheckConstraint(
            "(usuario_id IS NOT NULL) <> por_sistema", name="autor_usuario_o_sistema"
        ),
    )
