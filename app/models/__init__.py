"""Modelos ORM. Importarlos aquí registra todas las tablas en Base.metadata."""

from app.models.base import Base
from app.models.catalogo import Fabricante, Lote, Medicamento, PrecioCompetidor, PrecioVenta, Presentacion, Sede
from app.models.inventario import (
    BloqueoExistencia,
    Existencia,
    MotivoAjuste,
    Movimiento,
    MovimientoDetalle,
    TipoMovimiento,
)
from app.models.reservas import Reserva, ReservaAsignacion, ReservaHistorial
from app.models.seguridad import AsignacionRol, Sesion, Usuario
from app.models.soporte import (
    Alerta,
    EventoProcesado,
    Idempotencia,
    OperacionAuditoria,
    OutboxEvento,
    StockMinimo,
)

__all__ = [
    "Alerta",
    "EventoProcesado",
    "AsignacionRol",
    "Base",
    "BloqueoExistencia",
    "Existencia",
    "Fabricante",
    "Idempotencia",
    "Lote",
    "Medicamento",
    "MotivoAjuste",
    "Movimiento",
    "MovimientoDetalle",
    "OperacionAuditoria",
    "OutboxEvento",
    "PrecioCompetidor",
    "PrecioVenta",
    "Presentacion",
    "Reserva",
    "ReservaAsignacion",
    "ReservaHistorial",
    "Sede",
    "Sesion",
    "StockMinimo",
    "TipoMovimiento",
    "Usuario",
]
