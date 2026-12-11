"""Reservas entre sedes (PN-01, PN-01.A-E, PN-04, PT-02, D1-D5; todo APROBADO).

Servicios de la fase 1, expuestos por la API HTTP de la fase 2
(app/api/routers/reservas.py).

Patrón de transición (PN-01.C):
1. Leer las asignaciones (no cambian) SIN bloqueo.
2. Bloquear las existencias en orden de id y DESPUÉS la reserva (PT-02).
3. Exigir estado ACTIVA. Si la hora límite ya pasó (reloj de la BD), expirar la
   reserva en esta misma transacción y lanzar ReservaExpirada, que pide
   CONFIRMAR los cambios antes de responder: la expiración no se revierte.
"""

import logging
import secrets
from collections.abc import Sequence
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import (
    Existencia,
    Lote,
    Movimiento,
    MovimientoDetalle,
    Presentacion,
    Reserva,
    ReservaAsignacion,
    ReservaHistorial,
)
from app.models.inventario import TIPO_SALIDA_RESERVA
from app.models.reservas import (
    ESTADO_ACTIVA,
    ESTADO_CANCELADA,
    ESTADO_COMPLETADA,
    ESTADO_EXPIRADA,
    MOTIVO_CANCELACION_OPERADOR,
    MOTIVO_ENTREGA,
    MOTIVO_EXPIRACION,
)
from app.repositories.existencias import bloquear_existencias, lotes_y_presentaciones
from app.repositories.reservas import asignaciones_de, bloquear_reservas
from app.schemas.reservas import AsignacionLeer, ReservaConsultaLeer, ReservaCrear, ReservaLeer
from app.services.autorizacion import (
    Actor,
    exigir_lectura_reserva,
    exigir_operador_de_sede,
    exigir_operador_solicitante,
)
from app.services.catalogo import exigir_presentacion_vendible, obtener_presentacion, obtener_sede
from app.services.errores import (
    ErrorDominio,
    EstadoReservaInvalido,
    NoEncontrado,
    PermisoDenegado,
    ReglaNegocio,
    ReservaExpirada,
)
from app.services.registro import auditar, registrar_evento
from app.services.reloj import Reloj, reloj_bd, reloj_tras_bloqueo
from app.services.transaccion import ejecutar_transaccion

log = logging.getLogger(__name__)


def _codigo_reserva() -> str:
    return "R-" + secrets.token_hex(5).upper()


def reserva_leer(session: Session, reserva: Reserva) -> ReservaLeer:
    asignaciones = asignaciones_de(session, [reserva.id]).get(reserva.id, [])
    lotes = dict(
        session.execute(
            select(Existencia.id, Existencia.lote_id).where(
                Existencia.id.in_([a.existencia_id for a in asignaciones])
            )
        ).all()
    )
    return ReservaLeer(
        id=reserva.id,
        codigo=reserva.codigo,
        sede_solicitante_id=reserva.sede_solicitante_id,
        sede_recogida_id=reserva.sede_recogida_id,
        presentacion_id=reserva.presentacion_id,
        cantidad=reserva.cantidad,
        estado=reserva.estado,
        creada_en=reserva.creada_en,
        expira_en=reserva.expira_en,
        cerrada_en=reserva.cerrada_en,
        motivo_cierre=reserva.motivo_cierre,
        asignaciones=[
            AsignacionLeer(existencia_id=a.existencia_id, lote_id=lotes[a.existencia_id], cantidad=a.cantidad)
            for a in asignaciones
        ],
    )


def liberar_reserva(
    session: Session,
    reloj: Reloj,
    reserva: Reserva,
    asignaciones: Sequence[ReservaAsignacion],
    existencias: dict[int, Existencia],
    *,
    nuevo_estado: str,
    motivo: str,
    actor: Actor | None,
    movimiento_cierre_id: int | None = None,
    bloqueo_cierre_id: int | None = None,
) -> None:
    """Cierra una reserva ACTIVA y libera sus unidades reservadas (R -= q).
    Requiere que las existencias y la reserva ya estén bloqueadas."""
    if reserva.estado != ESTADO_ACTIVA:
        raise EstadoReservaInvalido(
            "La reserva no está activa.", detalle={"reserva_id": reserva.id, "estado": reserva.estado}
        )
    for asignacion in asignaciones:
        existencias[asignacion.existencia_id].cantidad_reservada -= asignacion.cantidad
    anterior = reserva.estado
    reserva.estado = nuevo_estado
    reserva.cerrada_en = reloj.ahora
    reserva.cerrada_por = actor.usuario_id if actor else None
    reserva.cierre_por_sistema = actor is None
    reserva.motivo_cierre = motivo
    reserva.movimiento_cierre_id = movimiento_cierre_id
    reserva.bloqueo_cierre_id = bloqueo_cierre_id
    session.add(
        ReservaHistorial(
            reserva_id=reserva.id,
            estado_anterior=anterior,
            estado_nuevo=nuevo_estado,
            usuario_id=actor.usuario_id if actor else None,
            por_sistema=actor is None,
            motivo=motivo,
        )
    )
    registrar_evento(
        session,
        tipo_evento=f"RESERVA_{nuevo_estado}",
        agregado="reserva",
        agregado_id=reserva.id,
        payload={
            "reserva_id": reserva.id,
            "codigo": reserva.codigo,
            "sede_solicitante_id": reserva.sede_solicitante_id,
            "sede_recogida_id": reserva.sede_recogida_id,
            "presentacion_id": reserva.presentacion_id,
            "cantidad": reserva.cantidad,
            "motivo": motivo,
        },
    )
    auditar(
        session,
        actor=actor,
        operacion=f"RESERVA_{nuevo_estado}",
        entidad="reserva",
        entidad_id=reserva.id,
        sede_id=reserva.sede_recogida_id,
        detalle={"motivo": motivo, "por_sistema": actor is None},
    )


# ------------------------------------------------------------------ consultar


def _consulta(session: Session, actor: Actor, reloj: Reloj, reserva: Reserva) -> ReservaConsultaLeer:
    exigir_lectura_reserva(actor, reserva.sede_solicitante_id, reserva.sede_recogida_id)
    base = reserva_leer(session, reserva)
    # D4: indicador calculado con el reloj de la BD; no cambia el estado persistido.
    return ReservaConsultaLeer(**base.model_dump(), vencida=reloj.ahora >= reserva.expira_en)


def consultar_reserva(session: Session, actor: Actor, reloj: Reloj, reserva_id: int) -> ReservaConsultaLeer:
    """D1/D4: solo lectura, sin bloqueos; nunca expira ni libera existencias."""
    reserva = session.get(Reserva, reserva_id)
    if reserva is None:
        raise NoEncontrado("Reserva no encontrada.", detalle={"reserva_id": reserva_id})
    return _consulta(session, actor, reloj, reserva)


def consultar_reserva_por_codigo(session: Session, actor: Actor, reloj: Reloj, codigo: str) -> ReservaConsultaLeer:
    """D5: localiza la reserva por el código que presenta el cliente, con los
    permisos de D1. Sin distinguir mayúsculas (los códigos se generan en mayúsculas)."""
    normalizado = codigo.strip().upper()
    reserva = session.execute(select(Reserva).where(Reserva.codigo == normalizado)).scalar_one_or_none()
    if reserva is None:
        raise NoEncontrado("Reserva no encontrada.", detalle={"codigo": normalizado})
    return _consulta(session, actor, reloj, reserva)


def listar_reservas(
    session: Session, actor: Actor, reloj: Reloj, *, sede_id: int | None, estado: str | None, limite: int
) -> list[ReservaConsultaLeer]:
    """F5-4: listado de SOLO LECTURA con los permisos de D1.

    - Operador: solo reservas en las que su sede es solicitante o de recogida;
      `sede_id`, si se indica, debe ser la suya (403 en otro caso, sin revelar nada).
    - Administrador: todas, o las de `sede_id` (como solicitante o recogida).
    Sin bloqueos; nunca expira ni libera existencias (D4: `vencida` calculado)."""
    if not actor.es_admin:
        if not actor.es_operador or actor.sede_id is None or (sede_id is not None and sede_id != actor.sede_id):
            raise PermisoDenegado("El usuario no está autorizado para consultar las reservas de esta sede.")
        sede_id = actor.sede_id
    consulta = select(Reserva)
    if sede_id is not None:
        consulta = consulta.where((Reserva.sede_solicitante_id == sede_id) | (Reserva.sede_recogida_id == sede_id))
    if estado is not None:
        consulta = consulta.where(Reserva.estado == estado)
    filas = session.execute(consulta.order_by(Reserva.creada_en.desc(), Reserva.id.desc()).limit(limite)).scalars()
    return [_consulta(session, actor, reloj, r) for r in filas]


# ------------------------------------------------------------------ crear


def crear_reserva(
    session: Session, actor: Actor, reloj: Reloj, vigencia_horas: int, datos: ReservaCrear
) -> ReservaLeer:
    # D2 (APROBADO 2026-12-09): solo un operador, desde su propia sede.
    solicitante_id = exigir_operador_solicitante(actor)
    if datos.sede_solicitante_id not in (None, solicitante_id):
        raise PermisoDenegado("El operador solo puede reservar desde su propia sede.")
    obtener_sede(session, solicitante_id, exigir_activa=True)
    obtener_sede(session, datos.sede_recogida_id, exigir_activa=True)
    if solicitante_id == datos.sede_recogida_id:
        raise ReglaNegocio("La reserva debe ser entre sedes distintas (PN-01.E).")
    # FOR SHARE antes de las existencias: impide desactivarla mientras se crea.
    presentacion = obtener_presentacion(session, datos.presentacion_id, bloqueo_compartido=True)
    exigir_presentacion_vendible(presentacion)

    expira_en = reloj.ahora + timedelta(hours=vigencia_horas)
    # PN-01.B: el lote debe seguir vigente cuando expire la reserva.
    fecha_limite = reloj.fecha_local(expira_en)
    candidatos = session.execute(
        select(Existencia.id)
        .join(Lote, Lote.id == Existencia.lote_id)
        .where(
            Existencia.sede_id == datos.sede_recogida_id,
            Lote.presentacion_id == presentacion.id,
            Existencia.bloqueada.is_(False),
            Lote.fecha_vencimiento > fecha_limite,
            Existencia.cantidad_fisica > Existencia.cantidad_reservada,
        )
    ).scalars().all()
    existencias = bloquear_existencias(session, candidatos)
    lotes = lotes_y_presentaciones(session, [e.lote_id for e in existencias.values()])

    # Se reevalúa bajo bloqueo y se ordena FEFO (PN-04): vencimiento y luego id de lote.
    validas = sorted(
        (
            e
            for e in existencias.values()
            if not e.bloqueada and e.cantidad_fisica - e.cantidad_reservada > 0
        ),
        key=lambda e: (lotes[e.lote_id][0].fecha_vencimiento, e.lote_id),
    )
    total_disponible = sum(e.cantidad_fisica - e.cantidad_reservada for e in validas)
    if total_disponible < datos.cantidad:
        # Todo o nada: no se modifica ninguna existencia.
        raise ReglaNegocio(
            "Cantidad insuficiente en la sede de recogida; no se aceptan reservas parciales.",
            detalle={"solicitada": datos.cantidad, "disponible": total_disponible},
        )

    reserva = Reserva(
        codigo=_codigo_reserva(),
        sede_solicitante_id=solicitante_id,
        sede_recogida_id=datos.sede_recogida_id,
        presentacion_id=presentacion.id,
        cantidad=datos.cantidad,
        estado=ESTADO_ACTIVA,
        creada_por=actor.usuario_id,
        creada_en=reloj.ahora,
        expira_en=expira_en,
    )
    session.add(reserva)
    session.flush()

    pendiente = datos.cantidad
    for existencia in validas:
        if pendiente == 0:
            break
        tomar = min(pendiente, existencia.cantidad_fisica - existencia.cantidad_reservada)
        existencia.cantidad_reservada += tomar
        session.add(ReservaAsignacion(reserva_id=reserva.id, existencia_id=existencia.id, cantidad=tomar))
        pendiente -= tomar

    session.add(
        ReservaHistorial(
            reserva_id=reserva.id, estado_anterior=None, estado_nuevo=ESTADO_ACTIVA,
            usuario_id=actor.usuario_id, por_sistema=False, motivo=None,
        )
    )
    registrar_evento(
        session, tipo_evento="RESERVA_ACTIVA", agregado="reserva", agregado_id=reserva.id,
        payload={"reserva_id": reserva.id, "codigo": reserva.codigo,
                 "sede_recogida_id": reserva.sede_recogida_id, "presentacion_id": presentacion.id,
                 "cantidad": reserva.cantidad},
    )
    auditar(session, actor=actor, operacion="RESERVA_CREADA", entidad="reserva", entidad_id=reserva.id,
            sede_id=reserva.sede_recogida_id, detalle=datos.model_dump())
    session.flush()
    return reserva_leer(session, reserva)


# ------------------------------------------------------------------ transiciones


def _preparar_transicion(
    session: Session, reserva_id: int
) -> tuple[Reserva, list[ReservaAsignacion], dict[int, Existencia]]:
    if session.get(Reserva, reserva_id) is None:
        raise NoEncontrado("Reserva no encontrada.", detalle={"reserva_id": reserva_id})
    asignaciones = asignaciones_de(session, [reserva_id]).get(reserva_id, [])
    existencias = bloquear_existencias(session, [a.existencia_id for a in asignaciones])
    reserva = bloquear_reservas(session, [reserva_id])[reserva_id]
    return reserva, asignaciones, existencias


def _exigir_activa_y_vigente(
    session: Session,
    reloj: Reloj,
    reserva: Reserva,
    asignaciones: list[ReservaAsignacion],
    existencias: dict[int, Existencia],
) -> None:
    if reserva.estado != ESTADO_ACTIVA:
        raise EstadoReservaInvalido(
            "La reserva ya está cerrada; no admite transiciones.",
            detalle={"reserva_id": reserva.id, "estado": reserva.estado},
        )
    if reloj.ahora >= reserva.expira_en:
        liberar_reserva(session, reloj, reserva, asignaciones, existencias,
                        nuevo_estado=ESTADO_EXPIRADA, motivo=MOTIVO_EXPIRACION, actor=None)
        session.flush()
        raise ReservaExpirada(
            "La reserva superó su vigencia: se registró su expiración y se rechazó la operación.",
            detalle={"reserva_id": reserva.id},
        )


def entregar_reserva(session: Session, actor: Actor, reloj: Reloj, reserva_id: int) -> tuple[ReservaLeer, int]:
    """Entrega total (sin entregas parciales). Devuelve (reserva, id de la salida)."""
    reserva, asignaciones, existencias = _preparar_transicion(session, reserva_id)
    reloj = reloj_tras_bloqueo(session, reloj)
    exigir_operador_de_sede(actor, {reserva.sede_recogida_id}, "confirmar la entrega")
    _exigir_activa_y_vigente(session, reloj, reserva, asignaciones, existencias)
    if not session.get_one(Presentacion, reserva.presentacion_id).activa:
        raise ReglaNegocio("La presentación está inactiva; la reserva no se puede entregar.",
                           detalle={"presentacion_id": reserva.presentacion_id})

    lotes = lotes_y_presentaciones(session, [e.lote_id for e in existencias.values()])
    for asignacion in asignaciones:
        existencia = existencias[asignacion.existencia_id]
        lote = lotes[existencia.lote_id][0]
        if existencia.bloqueada:
            raise ReglaNegocio("Un lote asignado está bloqueado; no se puede entregar.",
                               detalle={"lote_id": lote.id})
        if reloj.esta_vencido(lote.fecha_vencimiento):
            raise ReglaNegocio("Un lote asignado está vencido; no se puede entregar (PN-01.B).",
                               detalle={"lote_id": lote.id})

    movimiento = Movimiento(
        tipo_codigo=TIPO_SALIDA_RESERVA, sede_id=reserva.sede_recogida_id,
        usuario_id=actor.usuario_id, reserva_id=reserva.id,
        observacion=f"Entrega de la reserva {reserva.codigo}",
    )
    session.add(movimiento)
    session.flush()
    liberar_reserva(session, reloj, reserva, asignaciones, existencias,
                    nuevo_estado=ESTADO_COMPLETADA, motivo=MOTIVO_ENTREGA, actor=actor,
                    movimiento_cierre_id=movimiento.id)
    for asignacion in asignaciones:
        existencia = existencias[asignacion.existencia_id]
        existencia.cantidad_fisica -= asignacion.cantidad
        session.add(MovimientoDetalle(movimiento_id=movimiento.id, existencia_id=existencia.id,
                                      cantidad=asignacion.cantidad,
                                      fisica_resultante=existencia.cantidad_fisica))
    registrar_evento(
        session, tipo_evento="INVENTARIO_ACTUALIZADO", agregado="sede", agregado_id=reserva.sede_recogida_id,
        payload={"movimiento_id": movimiento.id, "tipo": TIPO_SALIDA_RESERVA,
                 "presentaciones": [reserva.presentacion_id]},
    )
    session.flush()
    return reserva_leer(session, reserva), movimiento.id


def cancelar_reserva(session: Session, actor: Actor, reloj: Reloj, reserva_id: int) -> ReservaLeer:
    reserva, asignaciones, existencias = _preparar_transicion(session, reserva_id)
    reloj = reloj_tras_bloqueo(session, reloj)
    exigir_operador_de_sede(
        actor, {reserva.sede_solicitante_id, reserva.sede_recogida_id}, "cancelar la reserva"
    )
    _exigir_activa_y_vigente(session, reloj, reserva, asignaciones, existencias)
    liberar_reserva(session, reloj, reserva, asignaciones, existencias,
                    nuevo_estado=ESTADO_CANCELADA, motivo=MOTIVO_CANCELACION_OPERADOR, actor=actor)
    session.flush()
    return reserva_leer(session, reserva)


def expirar_reservas_vencidas(
    session_factory: sessionmaker[Session], zona: str, *, limite: int = 100, reintentos: int = 1
) -> int:
    """Tarea periódica (PN-01.C): una transacción por reserva. Idempotente."""
    with session_factory() as session:
        ids = session.execute(
            select(Reserva.id)
            .where(Reserva.estado == ESTADO_ACTIVA, Reserva.expira_en <= func.now())
            .order_by(Reserva.id)
            .limit(limite)
        ).scalars().all()

    expiradas = 0
    for reserva_id in ids:

        def _expirar(session: Session, reserva_id: int = reserva_id) -> bool:
            reserva, asignaciones, existencias = _preparar_transicion(session, reserva_id)
            reloj = reloj_tras_bloqueo(session, reloj_bd(session, zona))
            if reserva.estado != ESTADO_ACTIVA or reloj.ahora < reserva.expira_en:
                return False
            liberar_reserva(session, reloj, reserva, asignaciones, existencias,
                            nuevo_estado=ESTADO_EXPIRADA, motivo=MOTIVO_EXPIRACION, actor=None)
            return True

        try:
            if ejecutar_transaccion(session_factory, _expirar, reintentos_interbloqueo=reintentos):
                expiradas += 1
        except ErrorDominio as error:
            # p. ej. RecursoOcupado: la reserva sigue ACTIVA y se reintenta en la
            # siguiente ejecución; las transiciones también la expiran (PN-01.C).
            log.warning("No se pudo expirar la reserva %s: %s", reserva_id, error.codigo)
    return expiradas
