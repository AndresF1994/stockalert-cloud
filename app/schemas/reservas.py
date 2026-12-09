"""Esquemas de reservas (servicios de la fase 1 y API HTTP de la fase 2)."""

from datetime import datetime

from pydantic import BaseModel, Field


class ReservaCrear(BaseModel):
    sede_recogida_id: int = Field(gt=0, description="Sede que tiene el medicamento y donde se recoge.")
    presentacion_id: int = Field(gt=0)
    cantidad: int = Field(gt=0, le=1_000_000)
    # D2: la sede solicitante es siempre la del operador. Si se envía, debe
    # coincidir con ella; en otro caso se responde 403.
    sede_solicitante_id: int | None = Field(
        default=None, gt=0,
        description="Opcional. Si se indica, debe ser la sede del operador (D2); por defecto se usa esa sede.",
    )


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


class ReservaEntregadaLeer(ReservaLeer):
    """Respuesta de la entrega: la reserva COMPLETADA y la salida que la registró."""

    movimiento_salida_id: int = Field(description="Movimiento SALIDA_RESERVA generado por la entrega.")


class ReservaConsultaLeer(ReservaLeer):
    """Consulta de una reserva (D4)."""

    vencida: bool = Field(
        description="Calculado con el reloj de PostgreSQL: true si ya pasó `expira_en`. NO es el estado "
        "persistido: una reserva puede estar `ACTIVA` con `vencida=true` mientras su expiración no se haya "
        "procesado (tarea de expiración o una transición autorizada). La consulta nunca la modifica."
    )
