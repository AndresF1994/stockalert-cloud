"""Fase 4, F4-5: consulta de alertas y administración de umbrales de stock mínimo.

- Lectura (alertas y umbrales de una sede): administrador global y operadores de
  ESA sede, con la misma regla que el resto de información administrativa por
  sede (`exigir_lectura_sede`, C1). No amplía permisos.
- Escritura de umbrales: solo el administrador global (PN-02.P1, APROBADO
  2026-12-10).
- Avisos solo dentro de la aplicación, sin correo (PN-10, APROBADO 2026-12-10).
- Al fijar un umbral, la alerta se reevalúa en la MISMA transacción (F4-1).
- No existe cierre manual de alertas: una alerta solo se cierra cuando su
  condición desaparece (no hay regla aprobada para cerrarla de otro modo).
- No se eliminan umbrales: el rol de BD del servicio no tiene DELETE.
"""

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Alerta, StockMinimo
from app.services.alertas import evaluar_stock_minimo
from app.services.autorizacion import Actor, exigir_admin_global, exigir_lectura_sede
from app.services.catalogo import obtener_presentacion, obtener_sede
from app.services.registro import auditar
from app.services.reloj import Reloj

ESTADOS = ("ABIERTA", "CERRADA")
TIPOS = ("STOCK_MINIMO", "VENCIMIENTO")


def listar_alertas(session: Session, actor: Actor, sede_id: int, *, estado: str | None, tipo: str | None,
                   limite: int) -> list[Alerta]:
    exigir_lectura_sede(actor, sede_id)
    obtener_sede(session, sede_id)
    consulta = select(Alerta).where(Alerta.sede_id == sede_id)
    if estado is not None:
        consulta = consulta.where(Alerta.estado == estado)
    if tipo is not None:
        consulta = consulta.where(Alerta.tipo == tipo)
    return list(session.scalars(consulta.order_by(Alerta.abierta_en.desc(), Alerta.id.desc()).limit(limite)))


def listar_umbrales(session: Session, actor: Actor, sede_id: int) -> list[StockMinimo]:
    exigir_lectura_sede(actor, sede_id)
    obtener_sede(session, sede_id)
    return list(session.scalars(select(StockMinimo).where(StockMinimo.sede_id == sede_id)
                                .order_by(StockMinimo.presentacion_id)))


def fijar_umbral(session: Session, actor: Actor, reloj: Reloj, sede_id: int, presentacion_id: int,
                 cantidad_minima: int) -> dict:
    exigir_admin_global(actor, "administrar umbrales de stock mínimo")
    obtener_sede(session, sede_id)
    obtener_presentacion(session, presentacion_id)
    anterior = session.scalar(select(StockMinimo.cantidad_minima).where(
        StockMinimo.sede_id == sede_id, StockMinimo.presentacion_id == presentacion_id))
    fila = session.execute(
        insert(StockMinimo)
        .values(sede_id=sede_id, presentacion_id=presentacion_id, cantidad_minima=cantidad_minima)
        .on_conflict_do_update(index_elements=["sede_id", "presentacion_id"],
                               set_={"cantidad_minima": cantidad_minima, "actualizado_en": func.clock_timestamp()})
        .returning(StockMinimo.actualizado_en)
    ).one()
    evaluacion = evaluar_stock_minimo(session, reloj, sede_id, presentacion_id)
    auditar(session, actor=actor, operacion="UMBRAL_STOCK_MINIMO_FIJADO", entidad="stock_minimo",
            entidad_id=f"{sede_id}:{presentacion_id}", sede_id=sede_id,
            detalle={"presentacion_id": presentacion_id, "anterior": anterior, "nuevo": cantidad_minima,
                     "alerta": evaluacion.resultado})
    return {"sede_id": sede_id, "presentacion_id": presentacion_id, "cantidad_minima": cantidad_minima,
            "actualizado_en": fila.actualizado_en, "disponible": evaluacion.disponible,
            "alerta": evaluacion.resultado}

