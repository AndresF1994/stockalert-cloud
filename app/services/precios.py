"""Precios de venta por presentación, únicos para toda la cadena.

Decisiones del equipo (2026-12-11):
- Un solo precio por presentación para las tres sedes (catálogo compartido).
- Pesos colombianos enteros, siempre positivos (restricción en la BD).
- Consulta: cualquier empleado autenticado, igual que el catálogo.
- Fijar o cambiar: solo el administrador global (como los umbrales de stock
  mínimo, PN-02.P1). Cada cambio queda en la auditoría con el valor anterior.
- No se eliminan precios: el rol de BD del servicio no tiene DELETE.
- Alerta de precio: se compara con el MENOR precio de la competencia guardado
  por el Job de IA (`precio_competidor`, confianza alta o media). Hay alerta
  si el precio propio lo supera en más del umbral configurado. Se calcula al
  consultar y al fijar el precio, y queda en la auditoría del cambio.
"""

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import PrecioCompetidor, PrecioVenta
from app.schemas.precios import CompetenciaLeer, PrecioLeer
from app.services.autorizacion import Actor, exigir_admin_global
from app.services.catalogo import obtener_presentacion
from app.services.registro import auditar


CONFIANZAS_PARA_ALERTA = ("alta", "media")


def diferencia_pct(propio: int, competencia: int) -> float:
    return round((propio - competencia) * 100 / competencia, 1)


def _mejor_competencia(session: Session, presentaciones: list[int]) -> dict[int, PrecioCompetidor]:
    """Por presentación, el menor precio de la competencia con confianza suficiente."""
    mejores: dict[int, PrecioCompetidor] = {}
    if not presentaciones:
        return mejores
    filas = session.scalars(select(PrecioCompetidor).where(
        PrecioCompetidor.presentacion_id.in_(presentaciones),
        PrecioCompetidor.confianza.in_(CONFIANZAS_PARA_ALERTA)))
    for fila in filas:
        actual = mejores.get(fila.presentacion_id)
        if actual is None or (fila.precio_cop, fila.competidor) < (actual.precio_cop, actual.competidor):
            mejores[fila.presentacion_id] = fila
    return mejores


def comparar(precio_propio: int, competencia: PrecioCompetidor | None, umbral_pct: float) -> CompetenciaLeer | None:
    if competencia is None:
        return None
    dif = diferencia_pct(precio_propio, competencia.precio_cop)
    return CompetenciaLeer(competidor=competencia.competidor, nombre_en_pagina=competencia.nombre_en_pagina,
                           precio_cop=competencia.precio_cop, extraido_en=competencia.extraido_en,
                           diferencia_pct=dif,
                           # Sin redondeo: el porcentaje mostrado se redondea, la decisión no.
                           alerta=precio_propio * 100 > competencia.precio_cop * (100 + umbral_pct))


def listar_precios(session: Session, umbral_pct: float) -> list[PrecioLeer]:
    propios = list(session.scalars(select(PrecioVenta).order_by(PrecioVenta.presentacion_id)))
    mejores = _mejor_competencia(session, [p.presentacion_id for p in propios])
    return [PrecioLeer(presentacion_id=p.presentacion_id, precio_cop=p.precio_cop, actualizado_en=p.actualizado_en,
                       competencia=comparar(p.precio_cop, mejores.get(p.presentacion_id), umbral_pct))
            for p in propios]


def fijar_precio(session: Session, actor: Actor, presentacion_id: int, precio_cop: int,
                 umbral_pct: float = 10) -> PrecioLeer:
    exigir_admin_global(actor, "fijar precios de venta")
    obtener_presentacion(session, presentacion_id)
    anterior = session.scalar(select(PrecioVenta.precio_cop).where(PrecioVenta.presentacion_id == presentacion_id))
    fila = session.execute(
        insert(PrecioVenta)
        .values(presentacion_id=presentacion_id, precio_cop=precio_cop)
        .on_conflict_do_update(index_elements=["presentacion_id"],
                               set_={"precio_cop": precio_cop, "actualizado_en": func.clock_timestamp()})
        .returning(PrecioVenta.actualizado_en)
    ).one()
    competencia = comparar(precio_cop, _mejor_competencia(session, [presentacion_id]).get(presentacion_id), umbral_pct)
    auditar(session, actor=actor, operacion="PRECIO_VENTA_FIJADO", entidad="precio_venta",
            entidad_id=presentacion_id,
            detalle={"anterior": anterior, "nuevo": precio_cop,
                     "alerta_competencia": competencia.alerta if competencia else None})
    return PrecioLeer(presentacion_id=presentacion_id, precio_cop=precio_cop, actualizado_en=fila.actualizado_en,
                      competencia=competencia)
