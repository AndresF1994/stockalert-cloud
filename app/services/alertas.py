"""Fase 4, F4-1 y F4-4: alertas de stock mínimo y de vencimiento (PN-03, APROBADO 2026-12-08).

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
from app.models.soporte import ALERTA_STOCK_MINIMO, ALERTA_VENCIMIENTO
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


# ---------------------------------------------------------------- F4-4: vencimiento

@dataclass(frozen=True)
class EvaluacionVencimiento:
    sede_id: int
    lote_id: int
    cantidad_fisica: int
    dias_restantes: int | None
    resultado: str  # ABIERTA | CERRADA | SIN_CAMBIO


class AnticipacionNoConfigurada(RuntimeError):
    """Se pasó explícitamente una anticipación nula (PN-03.P1 fija 30 días)."""


def exigir_anticipacion(dias: int | None) -> int:
    if dias is None:
        raise AnticipacionNoConfigurada(
            "Falta la anticipación de vencimientos (ALERTA_VENCIMIENTO_DIAS, PN-03.P1).")
    if isinstance(dias, bool) or not isinstance(dias, int) or dias < 0:
        raise ValueError("Los días de anticipación deben ser un entero no negativo.")
    return dias


def evaluar_vencimiento(session: Session, reloj: Reloj, dias: int | None, sede_id: int,
                        lote_id: int) -> EvaluacionVencimiento:
    """Regla APROBADA 2026-12-10 (PN-03.P1, 30 días): por (sede, lote), alerta
    abierta mientras haya unidades FÍSICAS (disponibles, bloqueadas y
    reservadas) y vencimiento - hoy <= `dias`, incluidos los ya vencidos; la
    fecha es la local de la zona aprobada (PN-06.P1) con el reloj de la BD. Se
    cierra cuando el lote no tiene unidades físicas en la sede. Aclaración
    PENDIENTE DE RATIFICACIÓN (docs/01-alcance.md §8.19): también se cierra si
    una corrección auditada de la fecha (PN-07) deja el lote fuera de la
    ventana; la alerta se conserva CERRADA. Debe ejecutarse en una transacción."""
    dias = exigir_anticipacion(dias)
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:clave, 0))"),
                    {"clave": f"stockalert:vencimiento:{sede_id}:{lote_id}"})
    reloj = reloj_tras_bloqueo(session, reloj)
    fila = session.execute(
        select(Existencia.cantidad_fisica, Lote.fecha_vencimiento, Lote.presentacion_id)
        .join(Lote, Lote.id == Existencia.lote_id)
        .where(Existencia.sede_id == sede_id, Existencia.lote_id == lote_id)
    ).one_or_none()
    fisica = fila.cantidad_fisica if fila else 0
    restantes = (fila.fecha_vencimiento - reloj.hoy).days if fila else None
    en_alerta = fila is not None and fisica > 0 and restantes is not None and restantes <= dias
    abierta = session.scalar(select(Alerta).where(
        Alerta.tipo == ALERTA_VENCIMIENTO, Alerta.sede_id == sede_id, Alerta.lote_id == lote_id,
        Alerta.estado == "ABIERTA"))
    resultado = SIN_CAMBIO
    if en_alerta and abierta is None:
        assert fila is not None
        session.add(Alerta(tipo=ALERTA_VENCIMIENTO, sede_id=sede_id, presentacion_id=fila.presentacion_id,
                           lote_id=lote_id, detalle={"fecha_vencimiento": fila.fecha_vencimiento.isoformat(),
                                                     "dias_restantes": restantes, "anticipacion_dias": dias,
                                                     "cantidad_fisica": fisica}))
        resultado = ABIERTA
    elif not en_alerta and abierta is not None:
        abierta.estado = "CERRADA"
        abierta.cerrada_en = func.clock_timestamp()
        abierta.detalle = {**abierta.detalle, "cierre": {"cantidad_fisica": fisica, "dias_restantes": restantes,
                                                         "anticipacion_dias": dias}}
        resultado = CERRADA
    session.flush()
    return EvaluacionVencimiento(sede_id, lote_id, fisica, restantes, resultado)
