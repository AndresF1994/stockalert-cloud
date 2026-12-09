"""Esquemas de existencias, movimientos y disponibilidad."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.comun import TextoCorto, TextoLargo

# PN-05 (APROBADO): cantidades enteras positivas en la unidad de la presentación.
Cantidad = Field(gt=0, le=1_000_000)


class LineaEntrada(BaseModel):
    presentacion_id: int = Field(gt=0)
    fabricante_id: int = Field(gt=0)
    numero_lote: TextoCorto
    fecha_vencimiento: date
    cantidad: int = Cantidad


class EntradaCrear(BaseModel):
    lineas: list[LineaEntrada] = Field(min_length=1, max_length=100)
    observacion: TextoLargo | None = None

    @model_validator(mode="after")
    def _lotes_unicos(self) -> "EntradaCrear":
        claves = [(l.presentacion_id, l.fabricante_id, l.numero_lote) for l in self.lineas]
        if len(claves) != len(set(claves)):
            raise ValueError("Un mismo lote no puede repetirse en la entrada.")
        return self


class LineaSalida(BaseModel):
    lote_id: int = Field(gt=0)
    cantidad: int = Cantidad


class SalidaCrear(BaseModel):
    # PN-04: el operador indica el lote real que sale (el sistema sugiere FEFO).
    lineas: list[LineaSalida] = Field(min_length=1, max_length=100)
    observacion: TextoLargo | None = None

    @field_validator("lineas")
    @classmethod
    def _lotes_unicos(cls, lineas: list[LineaSalida]) -> list[LineaSalida]:
        if len({l.lote_id for l in lineas}) != len(lineas):
            raise ValueError("Un mismo lote no puede repetirse en la salida.")
        return lineas


class AjusteCrear(BaseModel):
    lote_id: int = Field(gt=0)
    # Variación de la existencia física: positiva o negativa, nunca cero.
    cantidad: int = Field(ge=-1_000_000, le=1_000_000)
    motivo_codigo: TextoCorto
    observacion: TextoLargo | None = None
    # PN-08: reservas que el operador decide cancelar cuando una pérdida afecta
    # unidades reservadas (ajuste con liberación).
    reservas_a_cancelar: list[int] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def _validar(self) -> "AjusteCrear":
        if self.cantidad == 0:
            raise ValueError("La cantidad del ajuste no puede ser cero.")
        if self.cantidad > 0 and self.reservas_a_cancelar:
            raise ValueError("Solo un ajuste negativo puede liberar reservas.")
        if len(set(self.reservas_a_cancelar)) != len(self.reservas_a_cancelar):
            raise ValueError("Reservas repetidas en el ajuste.")
        return self


class BloqueoCrear(BaseModel):
    motivo: TextoCorto


class BloqueoLeer(BaseModel):
    existencia_id: int
    bloqueada: bool
    cambio_aplicado: bool
    reservas_canceladas: list[int]
    reservas_expiradas: list[int]


class MovimientoDetalleLeer(BaseModel):
    existencia_id: int
    lote_id: int
    numero_lote: str
    cantidad: int
    fisica_resultante: int


class MovimientoLeer(BaseModel):
    id: int
    tipo: str
    sede_id: int
    usuario_id: int
    motivo_ajuste: str | None
    observacion: str | None
    reserva_id: int | None
    registrado_en: datetime
    detalles: list[MovimientoDetalleLeer]
    reservas_canceladas: list[int] = Field(default_factory=list)


EstadoExistencia = Literal["VIGENTE", "VENCIDO", "BLOQUEADO"]


class ExistenciaLeer(BaseModel):
    existencia_id: int
    sede_id: int
    lote_id: int
    numero_lote: str
    fabricante_id: int
    presentacion_id: int
    presentacion: str
    medicamento: str
    fecha_vencimiento: date
    cantidad_fisica: int
    cantidad_reservada: int
    cantidad_disponible: int
    disponible_para_venta: int
    estado: EstadoExistencia
    control_especial: bool
    presentacion_activa: bool


class DisponibilidadSede(BaseModel):
    sede_id: int
    sede: str
    cantidad_fisica: int
    cantidad_reservada: int
    disponible_para_venta: int
    unidades_vencidas: int
    unidades_bloqueadas: int


class DisponibilidadLeer(BaseModel):
    presentacion_id: int
    presentacion: str
    medicamento: str
    operable: bool
    nota: str | None
    sedes: list[DisponibilidadSede]


class SugerenciaLote(BaseModel):
    lote_id: int
    numero_lote: str
    fecha_vencimiento: date
    disponible: int
    cantidad_sugerida: int


class SugerenciaFefoLeer(BaseModel):
    sede_id: int
    presentacion_id: int
    cantidad_solicitada: int
    cantidad_cubierta: int
    lotes: list[SugerenciaLote]
