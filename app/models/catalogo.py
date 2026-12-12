"""Sedes y catálogo compartido: medicamentos, presentaciones, fabricantes y lotes."""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    true,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, marca_tiempo, pk_id


class Sede(Base):
    """Droguería de la cadena. Una sola base central para las tres sedes."""

    __tablename__ = "sede"

    id: Mapped[int] = pk_id()
    codigo: Mapped[str] = mapped_column(String(20), unique=True)
    nombre: Mapped[str] = mapped_column(String(120), unique=True)
    activa: Mapped[bool] = mapped_column(Boolean, server_default=true())
    creada_en: Mapped[datetime] = marca_tiempo()

    __table_args__ = (
        CheckConstraint("btrim(codigo) <> ''", name="codigo_no_vacio"),
        CheckConstraint("btrim(nombre) <> ''", name="nombre_no_vacio"),
    )


class Fabricante(Base):
    __tablename__ = "fabricante"

    id: Mapped[int] = pk_id()
    nombre: Mapped[str] = mapped_column(String(160), unique=True)
    activo: Mapped[bool] = mapped_column(Boolean, server_default=true())
    creado_en: Mapped[datetime] = marca_tiempo()

    __table_args__ = (CheckConstraint("btrim(nombre) <> ''", name="nombre_no_vacio"),)


class Medicamento(Base):
    __tablename__ = "medicamento"

    id: Mapped[int] = pk_id()
    nombre: Mapped[str] = mapped_column(String(160), unique=True)
    principio_activo: Mapped[str] = mapped_column(String(160))
    activo: Mapped[bool] = mapped_column(Boolean, server_default=true())
    creado_en: Mapped[datetime] = marca_tiempo()

    presentaciones: Mapped[list["Presentacion"]] = relationship(
        back_populates="medicamento"
    )

    __table_args__ = (
        CheckConstraint("btrim(nombre) <> ''", name="nombre_no_vacio"),
        CheckConstraint("btrim(principio_activo) <> ''", name="principio_no_vacio"),
    )


class Presentacion(Base):
    """Unidad que se inventaría, se mueve y se reserva (PN-05: cantidades enteras
    en la unidad de la presentación; sin venta fraccionada)."""

    __tablename__ = "presentacion"

    id: Mapped[int] = pk_id()
    medicamento_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("medicamento.id", ondelete="RESTRICT"), index=True
    )
    descripcion: Mapped[str] = mapped_column(String(200))
    forma_farmaceutica: Mapped[str] = mapped_column(String(80))
    concentracion: Mapped[str] = mapped_column(String(80))
    unidad: Mapped[str] = mapped_column(String(40))
    # PN-09 (APROBADO): indicadores regulatorios. control_especial excluye la
    # presentación de entradas, salidas, ajustes y reservas en el MVP.
    # cadena_frio: excluye de ventas y nuevas reservas (APROBADO 2026-12-08).
    # requiere_formula: informativo (PN-09.P1 pendiente para venta bajo fórmula).
    control_especial: Mapped[bool] = mapped_column(Boolean, server_default=false())
    requiere_formula: Mapped[bool] = mapped_column(Boolean, server_default=false())
    cadena_frio: Mapped[bool] = mapped_column(Boolean, server_default=false())
    registro_sanitario: Mapped[str | None] = mapped_column(String(60))
    activa: Mapped[bool] = mapped_column(Boolean, server_default=true())
    creada_en: Mapped[datetime] = marca_tiempo()

    medicamento: Mapped[Medicamento] = relationship(back_populates="presentaciones")

    __table_args__ = (
        UniqueConstraint("medicamento_id", "descripcion"),
        CheckConstraint("btrim(descripcion) <> ''", name="descripcion_no_vacia"),
        CheckConstraint("btrim(unidad) <> ''", name="unidad_no_vacia"),
    )


class PrecioVenta(Base):
    """Precio de venta vigente de una presentación, ÚNICO para toda la cadena
    (decisión del equipo, 2026-12-11). Pesos colombianos enteros. Lo fija solo
    el administrador global; no se borra (el rol de BD no tiene DELETE)."""

    __tablename__ = "precio_venta"

    presentacion_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("presentacion.id", ondelete="RESTRICT"), primary_key=True
    )
    precio_cop: Mapped[int] = mapped_column(Integer)
    actualizado_en: Mapped[datetime] = marca_tiempo()

    __table_args__ = (
        CheckConstraint("precio_cop > 0", name="precio_positivo"),
    )


class PrecioCompetidor(Base):
    """Último precio de un competidor para una presentación, extraído por el Job
    de IA (ia_precios, Gemini) de páginas de competidores SIMULADAS. Solo lo
    escribe ese Job; la API lo lee para comparar con el precio de venta."""

    __tablename__ = "precio_competidor"

    presentacion_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("presentacion.id", ondelete="RESTRICT"), primary_key=True
    )
    competidor: Mapped[str] = mapped_column(String(120), primary_key=True)
    nombre_en_pagina: Mapped[str] = mapped_column(String(200))
    precio_cop: Mapped[int] = mapped_column(Integer)
    confianza: Mapped[str] = mapped_column(String(10))
    extraido_en: Mapped[datetime] = marca_tiempo()

    __table_args__ = (
        CheckConstraint("precio_cop > 0", name="precio_positivo"),
        CheckConstraint("confianza IN ('alta', 'media', 'baja')", name="confianza_valida"),
        CheckConstraint("btrim(competidor) <> ''", name="competidor_no_vacio"),
    )


class Lote(Base):
    """PN-07 (APROBADO): identidad = (presentación, fabricante, número de lote).
    La fecha de vencimiento es un atributo; un mismo lote con otra fecha se
    rechaza (ver servicios)."""

    __tablename__ = "lote"

    id: Mapped[int] = pk_id()
    presentacion_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("presentacion.id", ondelete="RESTRICT")
    )
    fabricante_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("fabricante.id", ondelete="RESTRICT"), index=True
    )
    numero: Mapped[str] = mapped_column(String(60))
    # PN-06 (APROBADO): fecha completa obligatoria.
    fecha_vencimiento: Mapped[date] = mapped_column(Date)
    creado_en: Mapped[datetime] = marca_tiempo()

    presentacion: Mapped[Presentacion] = relationship()
    fabricante: Mapped[Fabricante] = relationship()

    __table_args__ = (
        UniqueConstraint("presentacion_id", "fabricante_id", "numero"),
        CheckConstraint("btrim(numero) <> ''", name="numero_no_vacio"),
        Index("ix_lote_presentacion_vencimiento", "presentacion_id", "fecha_vencimiento"),
    )
