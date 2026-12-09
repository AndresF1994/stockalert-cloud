"""Esquemas de reservas (servicios de la fase 1; la API pública es de la fase 2)."""

from datetime import datetime

from pydantic import BaseModel, Field


class ReservaCrear(BaseModel):
    sede_recogida_id: int = Field(gt=0)
    presentacion_id: int = Field(gt=0)
    cantidad: int = Field(gt=0, le=1_000_000)
    # Solo para administradores; el operador reserva desde su propia sede.
    sede_solicitante_id: int | None = Field(default=None, gt=0)


class AsignacionLeer(BaseModel):
    existencia_id: int
    lote_id: int
    cantidad: int


class ReservaLeer(BaseModel):
    id: int
    codigo: str
    sede_solicitante_id: int
    sede_recogida_id: int
    presentacion_id: int
    cantidad: int
    estado: str
    creada_en: datetime
    expira_en: datetime
    cerrada_en: datetime | None
    motivo_cierre: str | None
    asignaciones: list[AsignacionLeer]
