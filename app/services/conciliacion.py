"""Fase 4, F4-4: conciliación periódica de alertas (PN-03).

Recorre TODAS las combinaciones relevantes, sin depender de los eventos: cubre
eventos perdidos, cambios sin evento (catálogo, umbrales) y el paso del tiempo
(vencimientos).

- Stock mínimo: pares con umbral más los pares con alerta abierta (para cerrar
  las que perdieron su umbral).
- Vencimiento: existencias con unidades físicas dentro de la ventana más las
  alertas abiertas (para cerrar las que ya no aplican).
- Una transacción por objeto: un fallo se registra, se deshace solo ese objeto
  y el resto continúa. Las evaluaciones se serializan por objeto con bloqueos
  de aviso, así que dos conciliaciones simultáneas (o una conciliación y el
  consumidor) no duplican alertas.
- La frecuencia la fija quien la programe (Cloud Scheduler, PN-03.P2
  PENDIENTE); este módulo no asume ninguna.
"""

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select, union
from sqlalchemy.orm import Session, sessionmaker

from app.models import Alerta, Existencia, Lote, StockMinimo
from app.models.soporte import ALERTA_STOCK_MINIMO, ALERTA_VENCIMIENTO
from app.services.alertas import ABIERTA, CERRADA, evaluar_stock_minimo, evaluar_vencimiento, exigir_anticipacion
from app.services.reloj import reloj_bd

registro = logging.getLogger("stockalert.conciliacion")


@dataclass
class ResultadoConciliacion:
    evaluados: int = 0
    abiertas: int = 0
    cerradas: int = 0
    errores: list[str] = field(default_factory=list)

    def contar(self, resultado: str) -> None:
        self.evaluados += 1
        self.abiertas += resultado == ABIERTA
        self.cerradas += resultado == CERRADA


def _pares_stock(session: Session) -> list[tuple[int, int]]:
    consulta = union(
        select(StockMinimo.sede_id, StockMinimo.presentacion_id),
        select(Alerta.sede_id, Alerta.presentacion_id).where(
            Alerta.tipo == ALERTA_STOCK_MINIMO, Alerta.estado == "ABIERTA"),
    )
    return sorted((s, p) for s, p in session.execute(consulta).all())


def _pares_vencimiento(session: Session, zona: str, dias: int) -> list[tuple[int, int]]:
    limite = reloj_bd(session, zona).hoy + timedelta(days=dias)
    consulta = union(
        select(Existencia.sede_id, Existencia.lote_id).join(Lote, Lote.id == Existencia.lote_id)
        .where(Existencia.cantidad_fisica > 0, Lote.fecha_vencimiento <= limite),
        select(Alerta.sede_id, Alerta.lote_id).where(Alerta.tipo == ALERTA_VENCIMIENTO, Alerta.estado == "ABIERTA"),
    )
    return sorted((s, lote) for s, lote in session.execute(consulta).all())


def conciliar_stock_minimo(factory: sessionmaker[Session], zona: str) -> ResultadoConciliacion:
    resultado = ResultadoConciliacion()
    with factory() as session:
        pares = _pares_stock(session)
    for sede, presentacion in pares:
        try:
            with factory() as session, session.begin():
                resultado.contar(evaluar_stock_minimo(session, reloj_bd(session, zona), sede, presentacion).resultado)
        except Exception as error:  # noqa: BLE001 - se informa y se continúa
            resultado.errores.append(f"STOCK_MINIMO:{sede}:{presentacion}:{type(error).__name__}")
            registro.warning("Conciliación de stock mínimo fallida para %s/%s: %s", sede, presentacion,
                             type(error).__name__)
    return resultado


def conciliar_vencimientos(factory: sessionmaker[Session], zona: str, dias: int | None) -> ResultadoConciliacion:
    dias = exigir_anticipacion(dias)
    resultado = ResultadoConciliacion()
    with factory() as session:
        pares = _pares_vencimiento(session, zona, dias)
    for sede, lote in pares:
        try:
            with factory() as session, session.begin():
                resultado.contar(evaluar_vencimiento(session, reloj_bd(session, zona), dias, sede, lote).resultado)
        except Exception as error:  # noqa: BLE001
            resultado.errores.append(f"VENCIMIENTO:{sede}:{lote}:{type(error).__name__}")
            registro.warning("Conciliación de vencimiento fallida para %s/%s: %s", sede, lote, type(error).__name__)
    return resultado
