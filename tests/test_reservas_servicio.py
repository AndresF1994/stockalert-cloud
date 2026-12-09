"""Reservas a nivel de servicio (PN-01, PN-01.A-E, PN-04, PN-08, PT-02)."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.models import Movimiento, OutboxEvento, Reserva, ReservaHistorial
from app.schemas.inventario import AjusteCrear, EntradaCrear, LineaEntrada, SalidaCrear, LineaSalida
from app.services import inventario, reservas
from app.services.errores import (
    EstadoReservaInvalido,
    PermisoDenegado,
    ReglaNegocio,
    ReservaExpirada,
)
from tests.ayudas_reservas import ejecutar, forzar_vencimiento, reservar, verificar_conciliacion
from tests.conftest import Datos, cabeceras, crear_existencia, dias, leer_existencia


def _reserva(factory, reserva_id) -> Reserva:
    with factory() as session:
        return session.get_one(Reserva, reserva_id)


def _norte_con_dos_lotes(factory, datos: Datos, reloj):
    """Norte: lote PRONTO (vence en 30 días, 3 u.) y TARDE (300 días, 10 u.)."""
    pronto = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                              fabricante_id=datos.fab_alfa, numero="PRONTO", vence=dias(reloj, 30), fisica=3)
    tarde = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                             fabricante_id=datos.fab_alfa, numero="TARDE", vence=dias(reloj, 300), fisica=10)
    return pronto, tarde


# ------------------------------------------------------------------ creación


def test_crear_reserva_aparta_unidades_con_fefo_en_varios_lotes(factory, settings, datos: Datos, reloj):
    (lote_pronto, ex_pronto), (lote_tarde, ex_tarde) = _norte_con_dos_lotes(factory, datos, reloj)
    reserva = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 5)

    assert reserva.estado == "ACTIVA"
    assert reserva.sede_solicitante_id == datos.centro and reserva.sede_recogida_id == datos.norte
    assert reserva.expira_en - reserva.creada_en == timedelta(hours=24)
    assert [(a.lote_id, a.cantidad) for a in reserva.asignaciones] == [(lote_pronto, 3), (lote_tarde, 2)]
    pronto, tarde = leer_existencia(factory, ex_pronto), leer_existencia(factory, ex_tarde)
    assert (pronto.cantidad_fisica, pronto.cantidad_reservada) == (3, 3)  # F no cambia
    assert (tarde.cantidad_fisica, tarde.cantidad_reservada) == (10, 2)
    with factory() as session:
        assert session.execute(select(func.count()).select_from(ReservaHistorial)).scalar_one() == 1
        assert session.execute(select(func.count()).select_from(OutboxEvento)
                               .where(OutboxEvento.tipo_evento == "RESERVA_ACTIVA")).scalar_one() == 1
    verificar_conciliacion(factory)


def test_reserva_todo_o_nada(factory, settings, datos: Datos, reloj):
    (_, ex_pronto), (_, ex_tarde) = _norte_con_dos_lotes(factory, datos, reloj)
    with pytest.raises(ReglaNegocio) as error:
        reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 14)
    assert error.value.detalle == {"solicitada": 14, "disponible": 13}
    assert leer_existencia(factory, ex_pronto).cantidad_reservada == 0
    assert leer_existencia(factory, ex_tarde).cantidad_reservada == 0
    with factory() as session:
        assert session.execute(select(func.count()).select_from(Reserva)).scalar_one() == 0


def test_reserva_excluye_vencidos_bloqueados_y_lotes_que_vencen_durante_la_vigencia(factory, settings, datos: Datos, reloj):
    comunes = dict(sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa)
    crear_existencia(factory, numero="VENCIDO", vence=dias(reloj, -1), fisica=50, **comunes)
    crear_existencia(factory, numero="BLOQ", vence=dias(reloj, 100), fisica=50, bloqueada=True, **comunes)
    # Vence mañana: estaría vencido cuando expire la reserva (PN-01.B).
    crear_existencia(factory, numero="MANANA", vence=dias(reloj, 1), fisica=50, **comunes)
    valido, _ = crear_existencia(factory, numero="VALIDO", vence=dias(reloj, 2), fisica=2, **comunes)

    reserva = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 2)
    assert [a.lote_id for a in reserva.asignaciones] == [valido]
    with pytest.raises(ReglaNegocio):
        reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 1)


def test_reserva_rechaza_misma_sede_control_especial_y_sede_ajena(factory, settings, datos: Datos, reloj):
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="L1", vence=dias(reloj, 90), fisica=10)
    with pytest.raises(ReglaNegocio, match="sedes distintas"):
        reservar(factory, settings, datos.op_norte, datos.norte, datos.acetaminofen, 1)
    with pytest.raises(ReglaNegocio, match="control especial"):
        reservar(factory, settings, datos.op_centro, datos.norte, datos.clonazepam, 1)
    with pytest.raises(PermisoDenegado):
        reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 1, solicitante=datos.sur)
    # D2 (APROBADO 2026-12-09): el administrador no crea reservas, con o sin sede solicitante.
    for solicitante in (None, datos.sur):
        with pytest.raises(PermisoDenegado, match="Solo un operador"):
            reservar(factory, settings, datos.admin, datos.norte, datos.acetaminofen, 1, solicitante=solicitante)
    with factory() as session:
        assert session.execute(select(func.count()).select_from(Reserva)).scalar_one() == 0
    # El operador puede indicar explícitamente su propia sede.
    assert reservar(factory, settings, datos.op_sur, datos.norte, datos.acetaminofen, 1,
                    solicitante=datos.sur).sede_solicitante_id == datos.sur


def test_salida_normal_no_consume_unidades_reservadas(factory, settings, datos: Datos, reloj):
    lote_id, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                              fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=5)
    reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 4)
    datos_salida = SalidaCrear(lineas=[LineaSalida(lote_id=lote_id, cantidad=2)])
    with pytest.raises(ReglaNegocio) as error:
        ejecutar(factory, settings, lambda s, r: inventario.registrar_salida(s, datos.op_norte, r, datos.norte, datos_salida))
    assert error.value.detalle["disponible"] == 1
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 5


# ------------------------------------------------------------------ transiciones


def test_entrega_descuenta_fisico_libera_reservado_y_registra_salida(factory, settings, datos: Datos, reloj):
    (_, ex_pronto), (_, ex_tarde) = _norte_con_dos_lotes(factory, datos, reloj)
    reserva = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 5)

    for actor in (datos.op_centro, datos.admin):  # solo un operador de la sede de recogida
        with pytest.raises(PermisoDenegado):
            ejecutar(factory, settings, lambda s, r, a=actor: reservas.entregar_reserva(s, a, r, reserva.id))

    entregada, movimiento_id = ejecutar(
        factory, settings, lambda s, r: reservas.entregar_reserva(s, datos.op_norte, r, reserva.id))
    assert entregada.estado == "COMPLETADA"
    pronto, tarde = leer_existencia(factory, ex_pronto), leer_existencia(factory, ex_tarde)
    assert (pronto.cantidad_fisica, pronto.cantidad_reservada) == (0, 0)
    assert (tarde.cantidad_fisica, tarde.cantidad_reservada) == (8, 0)
    with factory() as session:
        movimiento = session.get_one(Movimiento, movimiento_id)
        assert movimiento.tipo_codigo == "SALIDA_RESERVA" and movimiento.reserva_id == reserva.id
    assert _reserva(factory, reserva.id).movimiento_cierre_id == movimiento_id
    verificar_conciliacion(factory)


def test_cancelacion_por_sede_solicitante_o_de_recogida(factory, settings, datos: Datos, reloj):
    _, (_, ex_tarde) = _norte_con_dos_lotes(factory, datos, reloj)
    r1 = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 1)
    r2 = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 1)
    with pytest.raises(PermisoDenegado):
        ejecutar(factory, settings, lambda s, r: reservas.cancelar_reserva(s, datos.op_sur, r, r1.id))
    assert ejecutar(factory, settings, lambda s, r: reservas.cancelar_reserva(s, datos.op_centro, r, r1.id)).estado == "CANCELADA"
    assert ejecutar(factory, settings, lambda s, r: reservas.cancelar_reserva(s, datos.op_norte, r, r2.id)).estado == "CANCELADA"
    verificar_conciliacion(factory)
    assert leer_existencia(factory, ex_tarde).cantidad_reservada == 0


def test_estados_finales_no_admiten_transiciones(factory, settings, datos: Datos, reloj):
    _norte_con_dos_lotes(factory, datos, reloj)
    reserva = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 1)
    ejecutar(factory, settings, lambda s, r: reservas.cancelar_reserva(s, datos.op_centro, r, reserva.id))
    with pytest.raises(EstadoReservaInvalido):
        ejecutar(factory, settings, lambda s, r: reservas.entregar_reserva(s, datos.op_norte, r, reserva.id))
    with pytest.raises(EstadoReservaInvalido):
        ejecutar(factory, settings, lambda s, r: reservas.cancelar_reserva(s, datos.op_norte, r, reserva.id))


def test_operar_una_reserva_vencida_confirma_la_expiracion_antes_del_conflicto(factory, settings, datos: Datos, reloj):
    """La expiración detectada durante otra operación se CONFIRMA aunque la
    operación solicitada se rechace (no la revierte la excepción)."""
    _, (_, ex_tarde) = _norte_con_dos_lotes(factory, datos, reloj)
    reserva = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 5)
    forzar_vencimiento(factory, reserva.id)

    with pytest.raises(ReservaExpirada):
        ejecutar(factory, settings, lambda s, r: reservas.entregar_reserva(s, datos.op_norte, r, reserva.id))

    persistida = _reserva(factory, reserva.id)
    assert persistida.estado == "EXPIRADA" and persistida.cierre_por_sistema
    assert leer_existencia(factory, ex_tarde).cantidad_reservada == 0
    with factory() as session:
        historial = session.execute(select(ReservaHistorial.estado_nuevo, ReservaHistorial.por_sistema)
                                    .where(ReservaHistorial.reserva_id == reserva.id)
                                    .order_by(ReservaHistorial.id)).all()
        salidas = session.execute(select(func.count()).select_from(Movimiento)).scalar_one()
    assert historial == [("ACTIVA", False), ("EXPIRADA", True)]
    assert salidas == 0
    verificar_conciliacion(factory)


def test_tarea_de_expiracion_es_idempotente(factory, settings, datos: Datos, reloj):
    _norte_con_dos_lotes(factory, datos, reloj)
    vencida = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 2)
    vigente = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 2)
    forzar_vencimiento(factory, vencida.id)
    assert reservas.expirar_reservas_vencidas(factory, settings.chain_timezone) == 1
    assert reservas.expirar_reservas_vencidas(factory, settings.chain_timezone) == 0
    assert _reserva(factory, vencida.id).estado == "EXPIRADA"
    assert _reserva(factory, vigente.id).estado == "ACTIVA"
    verificar_conciliacion(factory)


# ------------------------------------------------------------------ PN-01.A y PN-08


def test_bloqueo_de_lote_cancela_reservas_activas_y_libera_todos_sus_lotes(factory, settings, datos: Datos, reloj):
    (lote_pronto, ex_pronto), (_, ex_tarde) = _norte_con_dos_lotes(factory, datos, reloj)
    multilote = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 5)  # PRONTO 3 + TARDE 2
    with pytest.raises(PermisoDenegado):  # PN-02.P1 pendiente: restricción provisional
        ejecutar(factory, settings, lambda s, r: inventario.bloquear_lote_en_sede(
            s, datos.op_norte, r, datos.norte, lote_pronto, "Daño"))

    resultado = ejecutar(factory, settings, lambda s, r: inventario.bloquear_lote_en_sede(
        s, datos.admin, r, datos.norte, lote_pronto, "Retiro sanitario simulado"))
    assert resultado["reservas_canceladas"] == [multilote.id]
    cancelada = _reserva(factory, multilote.id)
    assert cancelada.estado == "CANCELADA" and cancelada.motivo_cierre == "LOTE_BLOQUEADO"
    assert cancelada.bloqueo_cierre_id is not None
    assert leer_existencia(factory, ex_pronto).bloqueada
    assert leer_existencia(factory, ex_tarde).cantidad_reservada == 0
    verificar_conciliacion(factory)
    # Repetir el bloqueo no hace nada (idempotente).
    otra_vez = ejecutar(factory, settings, lambda s, r: inventario.bloquear_lote_en_sede(
        s, datos.admin, r, datos.norte, lote_pronto, "Retiro sanitario simulado"))
    assert otra_vez["cambio_aplicado"] is False


def test_ajuste_con_liberacion_de_reservas(factory, settings, datos: Datos, reloj):
    lote_id, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                              fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=5)
    reserva = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 4)

    sin_liberar = AjusteCrear(lote_id=lote_id, cantidad=-3, motivo_codigo="DANO_ROTURA")
    with pytest.raises(ReglaNegocio, match="PN-08"):
        ejecutar(factory, settings, lambda s, r: inventario.registrar_ajuste(s, datos.op_norte, r, datos.norte, sin_liberar))

    con_liberar = AjusteCrear(lote_id=lote_id, cantidad=-3, motivo_codigo="DANO_ROTURA",
                              reservas_a_cancelar=[reserva.id])
    movimiento = ejecutar(factory, settings,
                          lambda s, r: inventario.registrar_ajuste(s, datos.op_norte, r, datos.norte, con_liberar))
    assert movimiento.reservas_canceladas == [reserva.id]
    existencia = leer_existencia(factory, existencia_id)
    assert (existencia.cantidad_fisica, existencia.cantidad_reservada) == (2, 0)
    cancelada = _reserva(factory, reserva.id)
    assert cancelada.motivo_cierre == "PERDIDA_INVENTARIO" and cancelada.movimiento_cierre_id == movimiento.id
    verificar_conciliacion(factory)


def test_ajuste_sobre_reserva_vencida_la_expira_y_el_reintento_es_idempotente(client, factory, settings, datos: Datos, reloj):
    lote_id, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                              fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=5)
    reserva = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 4)
    forzar_vencimiento(factory, reserva.id)
    cuerpo = {"lote_id": lote_id, "cantidad": -3, "motivo_codigo": "DANO_ROTURA", "reservas_a_cancelar": [reserva.id]}
    idem = uuid.uuid4().hex
    primera = client.post(f"/sedes/{datos.norte}/ajustes", headers=cabeceras(datos.op_norte, idem), json=cuerpo)
    assert primera.status_code == 409 and primera.json()["codigo"] == "RESERVA_EXPIRADA"
    assert _reserva(factory, reserva.id).estado == "EXPIRADA"  # confirmada pese al 409
    repetida = client.post(f"/sedes/{datos.norte}/ajustes", headers=cabeceras(datos.op_norte, idem), json=cuerpo)
    assert repetida.status_code == 409 and repetida.json() == primera.json()
    assert repetida.headers["Idempotent-Replayed"] == "true"
    # El operador reintenta sin la reserva (ya liberada): ahora el ajuste se aplica.
    cuerpo["reservas_a_cancelar"] = []
    nueva = client.post(f"/sedes/{datos.norte}/ajustes", headers=cabeceras(datos.op_norte, uuid.uuid4().hex), json=cuerpo)
    assert nueva.status_code == 201
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 2


# ------------------------------------------------------------------ transacciones y outbox


def test_rollback_no_deja_movimientos_ni_eventos(factory, settings, datos: Datos, reloj):
    """El evento outbox existe si y solo si la transacción se confirma."""
    entrada = EntradaCrear(lineas=[LineaEntrada(presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                                                numero_lote="L1", fecha_vencimiento=dias(reloj, 90), cantidad=5)])

    def entrada_y_fallo(session, r):
        inventario.registrar_entrada(session, datos.op_centro, r, datos.centro, entrada)
        raise ReglaNegocio("Fallo simulado después de escribir")

    with pytest.raises(ReglaNegocio):
        ejecutar(factory, settings, entrada_y_fallo)
    with factory() as session:
        for modelo in (Movimiento, OutboxEvento):
            assert session.execute(select(func.count()).select_from(modelo)).scalar_one() == 0
