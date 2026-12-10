"""Esquemas de alertas y umbrales de stock mínimo (fase 4, F4-5)."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class AlertaLeer(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tipo: str
    sede_id: int
    presentacion_id: int | None
    lote_id: int | None
    estado: str
    detalle: dict[str, Any]
    abierta_en: datetime
    cerrada_en: datetime | None


class UmbralLeer(BaseModel):
    sede_id: int
    presentacion_id: int
    cantidad_minima: int
    actualizado_en: datetime


class UmbralFijar(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cantidad_minima: int = Field(ge=0, le=1_000_000, strict=True)


class UmbralResultado(UmbralLeer):
    """Umbral guardado y resultado de reevaluar su alerta en la misma transacción."""

    disponible: int
    alerta: Literal["ABIERTA", "CERRADA", "SIN_CAMBIO"]
