"""Movimientos de inventario: entradas, salidas, ajustes, bloqueos.

Todas las operaciones:
- verifican rol y sede (PN-02);
- validan TODO antes de modificar nada;
- bloquean existencias por id ascendente y después reservas (PT-02);
- registran movimiento inmutable, auditoría y evento outbox en la misma
  transacción.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import BloqueoExistencia, Existencia, MotivoAjuste, Movimiento, MovimientoDetalle
from app.models.inventario import (
    ACCION_BLOQUEO,
    ACCION_DESBLOQUEO,
    TIPO_AJUSTE_NEGATIVO,
    TIPO_AJUSTE_POSITIVO,
    TIPO_ENTRADA,
    TIPO_SALIDA,
)
from app.models.reservas import (
    ESTADO_ACTIVA,
    ESTADO_CANCELADA,
    ESTADO_EXPIRADA,
    MOTIVO_EXPIRACION,
    MOTIVO_LOTE_BLOQUEADO,
    MOTIVO_PERDIDA_INVENTARIO,
)
from app.repositories.existencias import (
    asegurar_existencias,
    bloquear_existencias,
    ids_existencias_de_lotes,
    lotes_y_presentaciones,
)
from app.repositories.reservas import asignaciones_de, bloquear_reservas, ids_reservas_activas_en
from app.schemas.inventario import (
    AjusteCrear,
    EntradaCrear,
    MovimientoDetalleLeer,
    MovimientoLeer,
    SalidaCrear,
)
from app.services.autorizacion import (
    Actor,
    exigir_admin_provisional,
    exigir_lectura_sede,
    exigir_operacion_en_sede,
)
from app.services.catalogo import (
    buscar_lote,
    exigir_presentacion_ajustable,
    exigir_presentacion_operable,
    exigir_presentacion_vendible,
    obtener_o_crear_lote,
    obtener_sede,
    rechazar_lote_inconsistente,
    validar_identidad_lote,
)
from app.services.errores import (
    EstadoReservaInvalido,
    NoEncontrado,
    RecursoOcupado,
    ReglaNegocio,
    ReservaExpirada,
)
from app.services.registro import auditar, registrar_evento
from app.services.reloj import Reloj, reloj_tras_bloqueo
from app.services.reservas import liberar_reserva

# ------------------------------------------------------------------ lectura


def movimiento_leer(session: Session, movimiento_id: int, reservas_canceladas: list[int] | None = None) -> MovimientoLeer:
    movimiento = session.get_one(Movimiento, movimiento_id)
    filas = session.execute(
        select(MovimientoDetalle, Existencia.lote_id)
        .join(Existencia, Existencia.id == MovimientoDetalle.existencia_id)
        .where(MovimientoDetalle.movimiento_id == movimiento_id)
        .order_by(MovimientoDetalle.id)
    ).all()
    lotes = lotes_y_presentaciones(session, [lote_id for _, lote_id in filas])
    return MovimientoLeer(
        id=movimiento.id,
        tipo=movimiento.tipo_codigo,
        sede_id=movimiento.sede_id,
        usuario_id=movimiento.usuario_id,
        motivo_ajuste=movimiento.motivo_ajuste_codigo,
        observacion=movimiento.observacion,
        reserva_id=movimiento.reserva_id,
        registrado_en=movimiento.registrado_en,
        detalles=[
            MovimientoDetalleLeer(
                existencia_id=detalle.existencia_id,
                lote_id=lote_id,
                numero_lote=lotes[lote_id][0].numero,
                cantidad=detalle.cantidad,
                fisica_resultante=detalle.fisica_resultante,
            )
            for detalle, lote_id in filas
        ],
        reservas_canceladas=reservas_canceladas or [],
    )


def listar_movimientos(session: Session, actor: Actor, sede_id: int, limite: int = 50) -> list[MovimientoLeer]:
    exigir_lectura_sede(actor, sede_id)  # antes de comprobar que la sede exista
    obtener_sede(session, sede_id)
    ids = session.execute(
        select(Movimiento.id)
        .where(Movimiento.sede_id == sede_id)
        .order_by(Movimiento.registrado_en.desc(), Movimiento.id.desc())
        .limit(limite)
    ).scalars().all()
    return [movimiento_leer(session, i) for i in ids]


def _registrar_movimiento(
    session: Session,
    actor: Actor,
    *,
    tipo: str,
    sede_id: int,
    observacion: str | None,
    motivo: str | None = None,
) -> Movimiento:
    movimiento = Movimiento(
        tipo_codigo=tipo, sede_id=sede_id, usuario_id=actor.usuario_id,
        motivo_ajuste_codigo=motivo, observacion=observacion,
    )
    session.add(movimiento)
    session.flush()
    return movimiento


def _cerrar_movimiento(
    session: Session, actor: Actor, movimiento: Movimiento, presentaciones: set[int], detalle: dict
) -> None:
    session.flush()
    auditar(session, actor=actor, operacion=f"MOVIMIENTO_{movimiento.tipo_codigo}",
            entidad="movimiento", entidad_id=movimiento.id, sede_id=movimiento.sede_id, detalle=detalle)
    # PN-03: el stock mínimo se reevalúa por eventos (consumidor de la fase 4).
    registrar_evento(
        session, tipo_evento="INVENTARIO_ACTUALIZADO", agregado="sede", agregado_id=movimiento.sede_id,
        payload={"movimiento_id": movimiento.id, "tipo": movimiento.tipo_codigo,
                 "presentaciones": sorted(presentaciones)},
    )


# ------------------------------------------------------------------ entradas


def registrar_entrada(session: Session, actor: Actor, reloj: Reloj, sede_id: int, datos: EntradaCrear) -> MovimientoLeer:
    obtener_sede(session, sede_id, exigir_activa=True)
    exigir_operacion_en_sede(actor, sede_id)

    # 1) Validación completa, sin efectos.
    for linea in datos.lineas:
        presentacion = validar_identidad_lote(session, linea.presentacion_id, linea.fabricante_id)
        exigir_presentacion_operable(presentacion)
        if reloj.esta_vencido(linea.fecha_vencimiento):
            raise ReglaNegocio(
                "No se admite la entrada de un lote vencido.",
                detalle={"numero_lote": linea.numero_lote, "fecha_vencimiento": linea.fecha_vencimiento.isoformat()},
            )
        existente = buscar_lote(session, linea.presentacion_id, linea.fabricante_id, linea.numero_lote)
        if existente is not None and existente.fecha_vencimiento != linea.fecha_vencimiento:
            # PN-07: se rechaza y queda registrado (se confirma solo la auditoría).
            rechazar_lote_inconsistente(session, actor, existente, linea.fecha_vencimiento, sede_id)

    # 2) Lotes y existencias. Se crean en un orden determinista (identidad del
    # lote) para que dos entradas con los mismos lotes nuevos en distinto orden
    # no se interbloqueen en el índice único (PT-02).
    def _identidad(linea):
        return (linea.presentacion_id, linea.fabricante_id, linea.numero_lote)

    creados = {
        _identidad(l): obtener_o_crear_lote(
            session, presentacion_id=l.presentacion_id, fabricante_id=l.fabricante_id,
            numero=l.numero_lote, fecha_vencimiento=l.fecha_vencimiento,
        )[0]
        for l in sorted(datos.lineas, key=_identidad)
    }
    lotes = [creados[_identidad(l)] for l in datos.lineas]
    mapa = asegurar_existencias(session, sede_id, [l.id for l in lotes])
    existencias = bloquear_existencias(session, mapa.values())
    for lote in lotes:
        if existencias[mapa[lote.id]].bloqueada:
            raise ReglaNegocio("El lote está bloqueado en la sede.", detalle={"lote_id": lote.id})

    # 3) Aplicación.
    movimiento = _registrar_movimiento(session, actor, tipo=TIPO_ENTRADA, sede_id=sede_id,
                                       observacion=datos.observacion)
    for linea, lote in zip(datos.lineas, lotes, strict=True):
        existencia = existencias[mapa[lote.id]]
        existencia.cantidad_fisica += linea.cantidad
        session.add(MovimientoDetalle(movimiento_id=movimiento.id, existencia_id=existencia.id,
                                      cantidad=linea.cantidad, fisica_resultante=existencia.cantidad_fisica))
    _cerrar_movimiento(session, actor, movimiento, {l.presentacion_id for l in lotes},
                       datos.model_dump(mode="json"))
    return movimiento_leer(session, movimiento.id)


# ------------------------------------------------------------------ salidas


def registrar_salida(session: Session, actor: Actor, reloj: Reloj, sede_id: int, datos: SalidaCrear) -> MovimientoLeer:
    obtener_sede(session, sede_id, exigir_activa=True)
    exigir_operacion_en_sede(actor, sede_id)

    lote_ids = [l.lote_id for l in datos.lineas]
    info = lotes_y_presentaciones(session, lote_ids)
    for lote_id in lote_ids:
        if lote_id not in info:
            raise NoEncontrado("Lote no encontrado.", detalle={"lote_id": lote_id})
        exigir_presentacion_vendible(info[lote_id][1])
    mapa = ids_existencias_de_lotes(session, sede_id, lote_ids)
    sin_existencia = [i for i in lote_ids if i not in mapa]
    if sin_existencia:
        raise ReglaNegocio("El lote no tiene existencias en la sede.", detalle={"lotes": sin_existencia})

    existencias = bloquear_existencias(session, mapa.values())
    for linea in datos.lineas:
        existencia = existencias[mapa[linea.lote_id]]
        lote = info[linea.lote_id][0]
        if reloj.esta_vencido(lote.fecha_vencimiento):
            raise ReglaNegocio("No se puede dar salida a un lote vencido.", detalle={"lote_id": lote.id})
        if existencia.bloqueada:
            raise ReglaNegocio("No se puede dar salida a un lote bloqueado.", detalle={"lote_id": lote.id})
        disponible = existencia.cantidad_fisica - existencia.cantidad_reservada
        if linea.cantidad > disponible:
            raise ReglaNegocio(
                "Cantidad insuficiente: las unidades reservadas no están disponibles.",
                detalle={"lote_id": lote.id, "solicitada": linea.cantidad, "disponible": disponible,
                         "reservada": existencia.cantidad_reservada},
            )

    movimiento = _registrar_movimiento(session, actor, tipo=TIPO_SALIDA, sede_id=sede_id,
                                       observacion=datos.observacion)
    for linea in datos.lineas:
        existencia = existencias[mapa[linea.lote_id]]
        existencia.cantidad_fisica -= linea.cantidad
        session.add(MovimientoDetalle(movimiento_id=movimiento.id, existencia_id=existencia.id,
                                      cantidad=linea.cantidad, fisica_resultante=existencia.cantidad_fisica))
    _cerrar_movimiento(session, actor, movimiento, {info[i][1].id for i in lote_ids},
                       datos.model_dump(mode="json"))
    return movimiento_leer(session, movimiento.id)


# ------------------------------------------------------------------ ajustes


def registrar_ajuste(session: Session, actor: Actor, reloj: Reloj, sede_id: int, datos: AjusteCrear) -> MovimientoLeer:
    """PN-08 y PN-08.P1 (APROBADOS). Sobre existencias no vendibles (lote vencido o
    bloqueado, presentación inactiva) solo se admiten ajustes NEGATIVOS, con motivo
    y auditoría (p. ej. destrucción). Un ajuste negativo nunca toca unidades
    reservadas salvo que el operador indique qué reservas cancelar (ajuste con
    liberación, atómico). Ningún ajuste cambia el estado vendible del lote."""
    obtener_sede(session, sede_id, exigir_activa=True)
    exigir_operacion_en_sede(actor, sede_id)

    motivo = session.get(MotivoAjuste, datos.motivo_codigo)
    if motivo is None:
        raise ReglaNegocio("Motivo de ajuste no válido.", detalle={"motivo": datos.motivo_codigo})
    if motivo.requiere_observacion and not datos.observacion:
        raise ReglaNegocio("El motivo seleccionado exige una observación.")
    info = lotes_y_presentaciones(session, [datos.lote_id])
    if datos.lote_id not in info:
        raise NoEncontrado("Lote no encontrado.", detalle={"lote_id": datos.lote_id})
    exigir_presentacion_ajustable(info[datos.lote_id][1], datos.cantidad)

    mapa = ids_existencias_de_lotes(session, sede_id, [datos.lote_id])
    if datos.lote_id not in mapa:
        if datos.cantidad < 0:
            raise ReglaNegocio("El lote no tiene existencias en la sede.", detalle={"lote_id": datos.lote_id})
        mapa = asegurar_existencias(session, sede_id, [datos.lote_id])
    existencia_id = mapa[datos.lote_id]

    asignaciones = asignaciones_de(session, datos.reservas_a_cancelar)
    for reserva_id in datos.reservas_a_cancelar:
        if reserva_id not in asignaciones:
            raise NoEncontrado("Reserva no encontrada.", detalle={"reserva_id": reserva_id})
        if existencia_id not in {a.existencia_id for a in asignaciones[reserva_id]}:
            raise ReglaNegocio("La reserva no tiene unidades apartadas en este lote.",
                               detalle={"reserva_id": reserva_id})

    # PT-02: existencias (todas las afectadas) y después reservas.
    ids_afectadas = {existencia_id} | {a.existencia_id for lista in asignaciones.values() for a in lista}
    existencias = bloquear_existencias(session, ids_afectadas)
    reservas = bloquear_reservas(session, datos.reservas_a_cancelar)
    reloj = reloj_tras_bloqueo(session, reloj)
    existencia = existencias[existencia_id]

    vencidas = []
    for reserva in reservas.values():
        if reserva.estado != ESTADO_ACTIVA:
            raise EstadoReservaInvalido("La reserva no está activa.",
                                        detalle={"reserva_id": reserva.id, "estado": reserva.estado})
        if reserva.sede_recogida_id != sede_id:
            raise ReglaNegocio("Solo se liberan reservas cuya sede de recogida es la del ajuste.",
                               detalle={"reserva_id": reserva.id})
        if reloj.ahora >= reserva.expira_en:
            vencidas.append(reserva)
    if vencidas:
        # PN-01.C: se expiran y se rechaza el ajuste; la expiración se confirma.
        for reserva in vencidas:
            liberar_reserva(session, reloj, reserva, asignaciones[reserva.id], existencias,
                            nuevo_estado=ESTADO_EXPIRADA, motivo=MOTIVO_EXPIRACION, actor=None)
        session.flush()
        raise ReservaExpirada(
            "Alguna reserva indicada ya había expirado; se registró su expiración. Reintente el ajuste.",
            detalle={"reservas_expiradas": [r.id for r in vencidas]},
        )

    if datos.cantidad > 0:
        lote = info[datos.lote_id][0]
        if existencia.bloqueada or reloj.esta_vencido(lote.fecha_vencimiento):
            raise ReglaNegocio(
                "Sobre un lote vencido o bloqueado solo se admiten ajustes negativos.",
                detalle={"lote_id": lote.id, "bloqueada": existencia.bloqueada},
            )

    if datos.cantidad < 0:
        perdida = -datos.cantidad
        liberado = sum(
            a.cantidad for lista in asignaciones.values() for a in lista if a.existencia_id == existencia_id
        )
        reservada_final = existencia.cantidad_reservada - liberado
        if existencia.cantidad_fisica - perdida < reservada_final:
            raise ReglaNegocio(
                "El ajuste afectaría unidades reservadas. Indique qué reservas cancelar (PN-08).",
                detalle={"fisica": existencia.cantidad_fisica, "reservada": existencia.cantidad_reservada,
                         "disponible": existencia.cantidad_fisica - existencia.cantidad_reservada,
                         "liberado_por_reservas_indicadas": liberado},
            )

    tipo = TIPO_AJUSTE_POSITIVO if datos.cantidad > 0 else TIPO_AJUSTE_NEGATIVO
    movimiento = _registrar_movimiento(session, actor, tipo=tipo, sede_id=sede_id,
                                       observacion=datos.observacion, motivo=motivo.codigo)
    for reserva in reservas.values():
        liberar_reserva(session, reloj, reserva, asignaciones[reserva.id], existencias,
                        nuevo_estado=ESTADO_CANCELADA, motivo=MOTIVO_PERDIDA_INVENTARIO, actor=actor,
                        movimiento_cierre_id=movimiento.id)
    existencia.cantidad_fisica += datos.cantidad
    session.add(MovimientoDetalle(movimiento_id=movimiento.id, existencia_id=existencia.id,
                                  cantidad=abs(datos.cantidad), fisica_resultante=existencia.cantidad_fisica))
    _cerrar_movimiento(session, actor, movimiento, {info[datos.lote_id][1].id}, datos.model_dump(mode="json"))
    return movimiento_leer(session, movimiento.id, reservas_canceladas=sorted(reservas))


# ------------------------------------------------------------------ bloqueos


def bloquear_lote_en_sede(
    session: Session, actor: Actor, reloj: Reloj, sede_id: int, lote_id: int, motivo: str
) -> dict:
    """PN-01.A (APROBADO): el bloqueo siempre se permite y cancela, en la misma
    transacción, las reservas ACTIVAS con unidades en esa (sede, lote).
    PN-02.P1 pendiente: restringido provisionalmente al administrador."""
    exigir_admin_provisional(actor, "bloquear lotes")
    obtener_sede(session, sede_id)
    mapa = ids_existencias_de_lotes(session, sede_id, [lote_id])
    if lote_id not in mapa:
        raise NoEncontrado("El lote no tiene existencias en la sede.", detalle={"lote_id": lote_id})
    existencia_id = mapa[lote_id]

    reserva_ids: list[int] = []
    for _ in range(3):
        reserva_ids = ids_reservas_activas_en(session, existencia_id)
        asignaciones = asignaciones_de(session, reserva_ids)
        ids_afectadas = {existencia_id} | {a.existencia_id for l in asignaciones.values() for a in l}
        existencias = bloquear_existencias(session, ids_afectadas)
        reservas = bloquear_reservas(session, reserva_ids)
        # Con la existencia ya bloqueada no pueden aparecer reservas nuevas; se
        # comprueba por si alguna se creó entre la lectura y el bloqueo.
        if set(ids_reservas_activas_en(session, existencia_id)) <= set(reserva_ids):
            break
    else:
        raise RecursoOcupado("No fue posible bloquear el lote por actividad concurrente; reintente.")

    reloj = reloj_tras_bloqueo(session, reloj)
    existencia = existencias[existencia_id]
    if existencia.bloqueada:
        return {"existencia_id": existencia_id, "bloqueada": True, "cambio_aplicado": False,
                "reservas_canceladas": [], "reservas_expiradas": []}

    existencia.bloqueada = True
    registro = BloqueoExistencia(existencia_id=existencia_id, accion=ACCION_BLOQUEO, motivo=motivo,
                                 usuario_id=actor.usuario_id)
    session.add(registro)
    session.flush()
    canceladas, expiradas = [], []
    for reserva in reservas.values():
        if reserva.estado != ESTADO_ACTIVA:
            continue
        if reloj.ahora >= reserva.expira_en:
            liberar_reserva(session, reloj, reserva, asignaciones[reserva.id], existencias,
                            nuevo_estado=ESTADO_EXPIRADA, motivo=MOTIVO_EXPIRACION, actor=None)
            expiradas.append(reserva.id)
        else:
            liberar_reserva(session, reloj, reserva, asignaciones[reserva.id], existencias,
                            nuevo_estado=ESTADO_CANCELADA, motivo=MOTIVO_LOTE_BLOQUEADO, actor=actor,
                            bloqueo_cierre_id=registro.id)
            canceladas.append(reserva.id)
    auditar(session, actor=actor, operacion="BLOQUEAR_LOTE", entidad="existencia", entidad_id=existencia_id,
            sede_id=sede_id, detalle={"lote_id": lote_id, "motivo": motivo,
                                      "reservas_canceladas": canceladas, "reservas_expiradas": expiradas})
    registrar_evento(session, tipo_evento="LOTE_BLOQUEADO", agregado="existencia", agregado_id=existencia_id,
                     payload={"sede_id": sede_id, "lote_id": lote_id, "reservas_canceladas": canceladas})
    session.flush()
    return {"existencia_id": existencia_id, "bloqueada": True, "cambio_aplicado": True,
            "reservas_canceladas": canceladas, "reservas_expiradas": expiradas}


def desbloquear_lote_en_sede(session: Session, actor: Actor, sede_id: int, lote_id: int, motivo: str) -> dict:
    exigir_admin_provisional(actor, "desbloquear lotes")
    obtener_sede(session, sede_id)
    mapa = ids_existencias_de_lotes(session, sede_id, [lote_id])
    if lote_id not in mapa:
        raise NoEncontrado("El lote no tiene existencias en la sede.", detalle={"lote_id": lote_id})
    existencia = bloquear_existencias(session, [mapa[lote_id]])[mapa[lote_id]]
    if not existencia.bloqueada:
        return {"existencia_id": existencia.id, "bloqueada": False, "cambio_aplicado": False,
                "reservas_canceladas": [], "reservas_expiradas": []}
    existencia.bloqueada = False
    session.add(BloqueoExistencia(existencia_id=existencia.id, accion=ACCION_DESBLOQUEO, motivo=motivo,
                                  usuario_id=actor.usuario_id))
    auditar(session, actor=actor, operacion="DESBLOQUEAR_LOTE", entidad="existencia", entidad_id=existencia.id,
            sede_id=sede_id, detalle={"lote_id": lote_id, "motivo": motivo})
    # PN-03: todo cambio de inventario deja un evento (el desbloqueo aumenta lo disponible).
    registrar_evento(session, tipo_evento="LOTE_DESBLOQUEADO", agregado="existencia", agregado_id=existencia.id,
                     payload={"sede_id": sede_id, "lote_id": lote_id})
    session.flush()
    return {"existencia_id": existencia.id, "bloqueada": False, "cambio_aplicado": True,
            "reservas_canceladas": [], "reservas_expiradas": []}
