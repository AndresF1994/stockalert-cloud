"""Fase 4, F4-1: alertas de stock mínimo (PN-03, APROBADO 2026-12-08).

- Mínimo por (sede, presentación) en `stock_minimo`; sin fila no hay umbral y
  nunca se inventa uno.
- Se compara con la cantidad DISPONIBLE VENDIBLE de la sede: excluye lotes
  vencidos (reloj de la BD, PN-06), existencias bloqueadas, unidades reservadas
  y presentaciones no vendibles (`es_vendible`: inactiva, control especial o
  cadena de frío), con la misma definición que `GET /disponibilidad`.
- La alerta se abre si disponible <= mínimo (decisión del responsable,
  2026-12-10) y se cierra si disponible > mínimo o si deja de haber umbral.
- Idempotente: reevaluar sin cambios no modifica nada. Las evaluaciones del
  mismo par se serializan con un bloqueo de aviso transaccional; el índice
  único de alerta abierta es la segunda barrera.
- No bloquea filas de inventario ni modifica existencias o reservas.
"""

from dataclasses import dataclass

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import Alerta, Existencia, Lote, Presentacion, StockMinimo
from app.models.soporte import ALERTA_STOCK_MINIMO
from app.services.catalogo import es_vendible
from app.services.reloj import Reloj, reloj_tras_bloqueo

ABIERTA = "ABIERTA"
CERRADA = "CERRADA"
SIN_CAMBIO = "SIN_CAMBIO"


@dataclass(frozen=True)
class EvaluacionStock:
    sede_id: int
    presentacion_id: int
    disponible: int
    minimo: int | None
    resultado: str  # ABIERTA | CERRADA | SIN_CAMBIO


def _bloquear_par(session: Session, sede_id: int, presentacion_id: int) -> None:
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:clave, 0))"),
        {"clave": f"stockalert:stock_minimo:{sede_id}:{presentacion_id}"},
    )


def disponible_vendible(session: Session, reloj: Reloj, sede_id: int, presentacion_id: int) -> int:
    presentacion = session.get(Presentacion, presentacion_id)
    if presentacion is None or not es_vendible(presentacion):
        return 0
    filas = session.execute(
        select(Existencia.cantidad_fisica, Existencia.cantidad_reservada, Lote.fecha_vencimiento)
        .join(Lote, Lote.id == Existencia.lote_id)
        .where(Existencia.sede_id == sede_id, Lote.presentacion_id == presentacion_id,
               Existencia.bloqueada.is_(False))
    ).all()
    return sum(f - r for f, r, vence in filas if not reloj.esta_vencido(vence))


def evaluar_stock_minimo(session: Session, reloj: Reloj, sede_id: int, presentacion_id: int) -> EvaluacionStock:
    """Debe ejecutarse dentro de una transacción (`session.begin()`)."""
    _bloquear_par(session, sede_id, presentacion_id)
    reloj = reloj_tras_bloqueo(session, reloj)
    minimo = session.scalar(select(StockMinimo.cantidad_minima).where(
        StockMinimo.sede_id == sede_id, StockMinimo.presentacion_id == presentacion_id))
    disponible = disponible_vendible(session, reloj, sede_id, presentacion_id)
    abierta = session.scalar(select(Alerta).where(
        Alerta.tipo == ALERTA_STOCK_MINIMO, Alerta.sede_id == sede_id, Alerta.presentacion_id == presentacion_id,
        Alerta.estado == "ABIERTA"))
    bajo_minimo = minimo is not None and disponible <= minimo
    resultado = SIN_CAMBIO
    if bajo_minimo and abierta is None:
        session.add(Alerta(tipo=ALERTA_STOCK_MINIMO, sede_id=sede_id, presentacion_id=presentacion_id,
                           detalle={"disponible": disponible, "minimo": minimo}))
        resultado = ABIERTA
    elif not bajo_minimo and abierta is not None:
        abierta.estado = "CERRADA"
        abierta.cerrada_en = func.clock_timestamp()
        abierta.detalle = {**abierta.detalle, "cierre": {"disponible": disponible, "minimo": minimo}}
        resultado = CERRADA
    session.flush()
    return EvaluacionStock(sede_id, presentacion_id, disponible, minimo, resultado)
