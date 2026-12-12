"""Esquemas de precios de venta (precio único por presentación para la cadena)."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

PRECIO_MAXIMO_COP = 100_000_000


class CompetenciaLeer(BaseModel):
    """Menor precio de la competencia (confianza alta o media) y la alerta."""

    competidor: str
    nombre_en_pagina: str
    precio_cop: int
    extraido_en: datetime
    diferencia_pct: float
    alerta: bool


class PrecioLeer(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    presentacion_id: int
    precio_cop: int
    actualizado_en: datetime
    competencia: CompetenciaLeer | None = None


class PrecioFijar(BaseModel):
    model_config = ConfigDict(extra="forbid")

    precio_cop: int = Field(gt=0, le=PRECIO_MAXIMO_COP, strict=True,
                            description="Precio de venta en pesos colombianos enteros.")
