"""Consultas de inventario por sede, disponibilidad multi-sede y sugerencia FEFO."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Existencia, Lote, Medicamento, Presentacion, Sede
from app.schemas.inventario import (
    DisponibilidadLeer,
    DisponibilidadSede,
    ExistenciaLeer,
    SugerenciaFefoLeer,
    SugerenciaLote,
)
from app.services.autorizacion import Actor, exigir_lectura_sede
from app.services.catalogo import es_vendible, obtener_presentacion, obtener_sede
from app.services.reloj import Reloj


# Misma condición que exigen salidas y reservas (app/services/catalogo.py).
_presentacion_vendible = es_vendible


def _estado(existencia: Existencia, lote: Lote, reloj: Reloj) -> str:
    if existencia.bloqueada:
        return "BLOQUEADO"
    if reloj.esta_vencido(lote.fecha_vencimiento):
        return "VENCIDO"
    return "VIGENTE"


def inventario_sede(
    session: Session,
    actor: Actor,
    reloj: Reloj,
    sede_id: int,
    *,
    presentacion_id: int | None = None,
    incluir_agotados: bool = True,
) -> list[ExistenciaLeer]:
    """Consulta administrativa: incluye por defecto las existencias agotadas
    (física 0) y las de presentaciones inactivas, con sus cantidades reales.
    Solo el administrador o un operador de la propia sede (C1)."""
    exigir_lectura_sede(actor, sede_id)  # antes de comprobar que la sede exista
    obtener_sede(session, sede_id)
    consulta = (
        select(Existencia, Lote, Presentacion, Medicamento)
        .join(Lote, Lote.id == Existencia.lote_id)
        .join(Presentacion, Presentacion.id == Lote.presentacion_id)
        .join(Medicamento, Medicamento.id == Presentacion.medicamento_id)
        .where(Existencia.sede_id == sede_id)
        .order_by(Medicamento.nombre, Presentacion.id, Lote.fecha_vencimiento, Lote.id)
    )
    if presentacion_id is not None:
        consulta = consulta.where(Presentacion.id == presentacion_id)
    if not incluir_agotados:
        consulta = consulta.where(Existencia.cantidad_fisica > 0)

    resultado = []
    for existencia, lote, presentacion, medicamento in session.execute(consulta).all():
        estado = _estado(existencia, lote, reloj)
        disponible = existencia.cantidad_fisica - existencia.cantidad_reservada
        vendible = disponible if estado == "VIGENTE" and _presentacion_vendible(presentacion) else 0
        resultado.append(
            ExistenciaLeer(
                existencia_id=existencia.id,
                sede_id=existencia.sede_id,
                lote_id=lote.id,
                numero_lote=lote.numero,
                fabricante_id=lote.fabricante_id,
                presentacion_id=presentacion.id,
                presentacion=presentacion.descripcion,
                medicamento=medicamento.nombre,
                fecha_vencimiento=lote.fecha_vencimiento,
                cantidad_fisica=existencia.cantidad_fisica,
                cantidad_reservada=existencia.cantidad_reservada,
                cantidad_disponible=disponible,
                disponible_para_venta=vendible,
                estado=estado,
                control_especial=presentacion.control_especial,
                presentacion_activa=presentacion.activa,
            )
        )
    return resultado


def disponibilidad(session: Session, reloj: Reloj, presentacion_id: int) -> DisponibilidadLeer:
    """RF5: disponibilidad de una presentación en todas las sedes.
    'disponible_para_venta' excluye vencidos, bloqueados y reservados (PN-03)."""
    presentacion = obtener_presentacion(session, presentacion_id)
    medicamento = session.get_one(Medicamento, presentacion.medicamento_id)
    sedes = session.execute(select(Sede).where(Sede.activa.is_(True)).order_by(Sede.id)).scalars().all()
    por_sede = {
        s.id: DisponibilidadSede(sede_id=s.id, sede=s.nombre, cantidad_fisica=0, cantidad_reservada=0,
                                 disponible_para_venta=0, unidades_vencidas=0, unidades_bloqueadas=0)
        for s in sedes
    }
    filas = session.execute(
        select(Existencia, Lote)
        .join(Lote, Lote.id == Existencia.lote_id)
        .where(Lote.presentacion_id == presentacion_id)
    ).all()
    for existencia, lote in filas:
        fila = por_sede.get(existencia.sede_id)
        if fila is None:
            continue
        fila.cantidad_fisica += existencia.cantidad_fisica
        fila.cantidad_reservada += existencia.cantidad_reservada
        estado = _estado(existencia, lote, reloj)
        if estado == "BLOQUEADO":
            fila.unidades_bloqueadas += existencia.cantidad_fisica
        elif estado == "VENCIDO":
            fila.unidades_vencidas += existencia.cantidad_fisica
        elif _presentacion_vendible(presentacion):
            fila.disponible_para_venta += existencia.cantidad_fisica - existencia.cantidad_reservada

    operable = _presentacion_vendible(presentacion)
    notas = []
    if not presentacion.activa:
        notas.append("Presentación inactiva: sin unidades vendibles ni reservables.")
    if presentacion.control_especial:
        notas.append("Control especial: excluido de las operaciones del MVP (PN-09).")
    if presentacion.cadena_frio:
        notas.append("Cadena de frío: excluida de ventas y nuevas reservas en el MVP.")
    if presentacion.requiere_formula:
        notas.append("Venta bajo fórmula: indicador informativo; su tratamiento está pendiente (PN-09.P1).")
    return DisponibilidadLeer(
        presentacion_id=presentacion.id,
        presentacion=presentacion.descripcion,
        medicamento=medicamento.nombre,
        operable=operable,
        nota=" ".join(notas) or None,
        sedes=list(por_sede.values()),
    )


def sugerencia_fefo(
    session: Session, actor: Actor, reloj: Reloj, sede_id: int, presentacion_id: int, cantidad: int
) -> SugerenciaFefoLeer:
    """PN-04: sugerencia FEFO para salidas manuales (no reserva ni bloquea nada).
    Solo el administrador o un operador de la propia sede (C1)."""
    exigir_lectura_sede(actor, sede_id)  # antes de comprobar que la sede exista
    obtener_sede(session, sede_id)
    presentacion = obtener_presentacion(session, presentacion_id)
    filas = session.execute(
        select(Existencia, Lote)
        .join(Lote, Lote.id == Existencia.lote_id)
        .where(
            Existencia.sede_id == sede_id,
            Lote.presentacion_id == presentacion_id,
            Existencia.bloqueada.is_(False),
            Lote.fecha_vencimiento > reloj.hoy,
            Existencia.cantidad_fisica > Existencia.cantidad_reservada,
        )
        .order_by(Lote.fecha_vencimiento, Lote.id)
    ).all()
    vendible = _presentacion_vendible(presentacion)
    pendiente = cantidad if vendible else 0
    lotes = []
    for existencia, lote in filas if vendible else []:
        disponible = existencia.cantidad_fisica - existencia.cantidad_reservada
        tomar = min(pendiente, disponible)
        lotes.append(SugerenciaLote(lote_id=lote.id, numero_lote=lote.numero,
                                    fecha_vencimiento=lote.fecha_vencimiento,
                                    disponible=disponible, cantidad_sugerida=tomar))
        pendiente -= tomar
        if pendiente == 0:
            break
    return SugerenciaFefoLeer(sede_id=sede_id, presentacion_id=presentacion_id, cantidad_solicitada=cantidad,
                              cantidad_cubierta=sum(l.cantidad_sugerida for l in lotes), lotes=lotes)
