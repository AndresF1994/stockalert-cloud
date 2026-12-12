"""Precios de venta por presentación, únicos para toda la cadena.

Decisiones del equipo (2026-12-11):
- Un solo precio por presentación para las tres sedes (catálogo compartido).
- Pesos colombianos enteros, siempre positivos (restricción en la BD).
- Consulta: cualquier empleado autenticado, igual que el catálogo.
- Fijar o cambiar: solo el administrador global (como los umbrales de stock
  mínimo, PN-02.P1). Cada cambio queda en la auditoría con el valor anterior.
- No se eliminan precios: el rol de BD del servicio no tiene DELETE.
"""

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import PrecioVenta
from app.schemas.precios import PrecioLeer
from app.services.autorizacion import Actor, exigir_admin_global
from app.services.catalogo import obtener_presentacion
from app.services.registro import auditar


def listar_precios(session: Session) -> list[PrecioVenta]:
    return list(session.scalars(select(PrecioVenta).order_by(PrecioVenta.presentacion_id)))


def fijar_precio(session: Session, actor: Actor, presentacion_id: int, precio_cop: int) -> PrecioLeer:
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
    auditar(session, actor=actor, operacion="PRECIO_VENTA_FIJADO", entidad="precio_venta",
            entidad_id=presentacion_id, detalle={"anterior": anterior, "nuevo": precio_cop})
    return PrecioLeer(presentacion_id=presentacion_id, precio_cop=precio_cop, actualizado_en=fila.actualizado_en)
