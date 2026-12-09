"""Reglas aprobadas el 2026-12-08 para el cierre de la fase 1:
presentaciones inactivas, ajustes sobre existencias no vendibles y cadena de frío."""

import uuid
from collections import Counter

import pytest
from sqlalchemy import func, select, text, update

from app.models import (
    Medicamento,
    Movimiento,
    OperacionAuditoria,
    Presentacion,
    Reserva,
    ReservaHistorial,
)
from app.schemas.inventario import LineaSalida, SalidaCrear
from app.services import catalogo, inventario, reservas
from app.services.errores import Conflicto, PermisoDenegado, ReglaNegocio
from app.services.transaccion import ejecutar_transaccion
from scripts.cargar_datos_simulados import cargar
from tests.ayudas_reservas import ejecutar, reservar, verificar_conciliacion
from tests.conftest import Datos, cabeceras, crear_existencia, dias, leer_existencia
from tests.test_concurrencia import clasificar, en_paralelo


def _contar(factory, modelo, *where) -> int:
    with factory() as s:
        return s.execute(select(func.count()).select_from(modelo).where(*where)).scalar_one()


def _desactivar_en_bd(factory, presentacion_id):
    """Desactivación directa (simula un estado al que el servicio no permite llegar)."""
    with factory() as s, s.begin():
        s.execute(update(Presentacion).where(Presentacion.id == presentacion_id).values(activa=False))


def _desactivar(factory, settings, actor, presentacion_id):
    return ejecutar(factory, settings,
                    lambda s, _r: catalogo.desactivar_presentacion(s, actor, presentacion_id, "Descontinuada"))


def _inventario(client, actor, sede_id):
    return {f["numero_lote"]: f for f in client.get(f"/sedes/{sede_id}/inventario", headers=cabeceras(actor)).json()}


def _ajuste(client, actor, sede_id, lote_id, cantidad, motivo="VENCIMIENTO_DESTRUCCION", clave=None, **extra):
    return client.post(f"/sedes/{sede_id}/ajustes", headers=cabeceras(actor, clave or uuid.uuid4().hex),
                       json={"lote_id": lote_id, "cantidad": cantidad, "motivo_codigo": motivo, **extra})


@pytest.fixture
def insulina(factory) -> int:
    """Presentación con cadena de frío (activa, sin control especial)."""
    with factory() as s, s.begin():
        medicamento = Medicamento(nombre="Insulina prueba", principio_activo="Insulina")
        s.add(medicamento)
        s.flush()
        presentacion = Presentacion(medicamento_id=medicamento.id, descripcion="Pluma x 3 mL",
                                    forma_farmaceutica="Solución inyectable", concentracion="100 UI/mL",
                                    unidad="pluma", cadena_frio=True, requiere_formula=True)
        s.add(presentacion)
        s.flush()
        return presentacion.id


# ============================================================ 1. presentaciones inactivas


def test_no_se_entrega_una_reserva_si_la_presentacion_esta_inactiva(factory, settings, datos: Datos, reloj):
    _, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                        fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=5)
    reserva = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 2)
    _desactivar_en_bd(factory, datos.acetaminofen)

    with pytest.raises(ReglaNegocio, match="inactiva"):
        ejecutar(factory, settings, lambda s, r: reservas.entregar_reserva(s, datos.op_norte, r, reserva.id))
    existencia = leer_existencia(factory, existencia_id)
    assert (existencia.cantidad_fisica, existencia.cantidad_reservada) == (5, 2)  # nada cambió
    assert _contar(factory, Movimiento) == 0
    # La reserva se resuelve cancelándola.
    cancelada = ejecutar(factory, settings, lambda s, r: reservas.cancelar_reserva(s, datos.op_centro, r, reserva.id))
    assert cancelada.estado == "CANCELADA"
    verificar_conciliacion(factory)


def test_no_se_desactiva_con_reservas_activas_y_luego_si(client, factory, settings, datos: Datos, reloj):
    lote_id, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                              fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90),
                                              fisica=10)
    assert _ajuste(client, datos.op_norte, datos.norte, lote_id, -1, motivo="DANO_ROTURA").status_code == 201
    reserva = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 3)

    with pytest.raises(PermisoDenegado):  # PN-02.P1 pendiente: solo administrador
        _desactivar(factory, settings, datos.op_norte, datos.acetaminofen)
    with pytest.raises(Conflicto) as error:
        _desactivar(factory, settings, datos.admin, datos.acetaminofen)
    assert error.value.detalle["reservas_activas"] == [reserva.id]
    with factory() as s:
        assert s.get_one(Presentacion, datos.acetaminofen).activa  # rechazo sin efectos

    ejecutar(factory, settings, lambda s, r: reservas.cancelar_reserva(s, datos.op_centro, r, reserva.id))
    desactivada = _desactivar(factory, settings, datos.admin, datos.acetaminofen)
    assert desactivada.activa is False
    assert _desactivar(factory, settings, datos.admin, datos.acetaminofen).activa is False  # idempotente
    assert _contar(factory, OperacionAuditoria, OperacionAuditoria.operacion == "DESACTIVAR_PRESENTACION") == 1

    # No se elimina nada: existencias, movimientos e historial siguen ahí.
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 9
    assert _contar(factory, Movimiento) == 1
    assert _contar(factory, ReservaHistorial, ReservaHistorial.reserva_id == reserva.id) == 2
    fila = _inventario(client, datos.op_norte, datos.norte)["L1"]
    assert (fila["cantidad_fisica"], fila["disponible_para_venta"], fila["presentacion_activa"]) == (9, 0, False)


@pytest.mark.concurrencia
def test_desactivacion_y_reserva_simultaneas_nunca_dejan_reserva_activa_sobre_inactiva(factory, settings,
                                                                                         datos: Datos, reloj):
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="L1", vence=dias(reloj, 90), fisica=100)
    for _ in range(6):
        with factory() as s, s.begin():
            s.execute(update(Presentacion).where(Presentacion.id == datos.acetaminofen).values(activa=True))
            s.execute(text("UPDATE existencia SET cantidad_reservada = 0"))
            s.execute(text("UPDATE reserva SET estado = 'CANCELADA', cerrada_en = clock_timestamp(), "
                           "cierre_por_sistema = true, motivo_cierre = 'CANCELACION_OPERADOR' "
                           "WHERE estado = 'ACTIVA'"))
        operaciones = [
            lambda: reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 1),
            lambda: _desactivar(factory, settings, datos.admin, datos.acetaminofen),
        ]
        resultados = en_paralelo(2, lambda i: operaciones[i]())
        clases = clasificar(resultados)
        assert clases in (Counter({"OK": 1, "Conflicto": 1}), Counter({"OK": 1, "ReglaNegocio": 1})), resultados
        with factory() as s:
            inactiva = not s.get_one(Presentacion, datos.acetaminofen).activa
            activas = s.execute(select(func.count()).select_from(Reserva)
                                .where(Reserva.estado == "ACTIVA")).scalar_one()
        assert not (inactiva and activas), "reserva ACTIVA sobre presentación inactiva"


def test_presentacion_inactiva_no_se_vende_ni_reserva(factory, settings, datos: Datos, reloj):
    lote_id, _ = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                  fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=5)
    _desactivar(factory, settings, datos.admin, datos.acetaminofen)
    salida = SalidaCrear(lineas=[LineaSalida(lote_id=lote_id, cantidad=1)])
    with pytest.raises(ReglaNegocio, match="no está activa"):
        ejecutar(factory, settings, lambda s, r: inventario.registrar_salida(s, datos.op_norte, r, datos.norte, salida))
    with pytest.raises(ReglaNegocio, match="no está activa"):
        reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 1)


# ============================================================ 2. ajustes sobre existencias no vendibles


@pytest.mark.parametrize("caso", ["vencido", "bloqueado", "inactiva"])
def test_ajuste_negativo_auditado_sobre_existencia_no_vendible(caso, client, factory, settings, datos: Datos, reloj):
    lote_id, existencia_id = crear_existencia(
        factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
        numero="NV", vence=dias(reloj, -5 if caso == "vencido" else 90), fisica=6, bloqueada=caso == "bloqueado")
    if caso == "inactiva":
        _desactivar(factory, settings, datos.admin, datos.acetaminofen)

    # Sin motivo válido no se aplica.
    assert _ajuste(client, datos.op_centro, datos.centro, lote_id, -2, motivo="INVENTADO").status_code == 422
    assert _ajuste(client, datos.op_centro, datos.centro, lote_id, -2, motivo="OTRO").status_code == 422
    r = _ajuste(client, datos.op_centro, datos.centro, lote_id, -4, observacion=f"Destrucción ({caso})")
    assert r.status_code == 201, r.text
    cuerpo = r.json()
    assert (cuerpo["tipo"], cuerpo["motivo_ajuste"], cuerpo["usuario_id"]) == (
        "AJUSTE_NEGATIVO", "VENCIMIENTO_DESTRUCCION", datos.op_centro.usuario_id)
    assert cuerpo["detalles"][0]["fisica_resultante"] == 2
    with factory() as s:
        auditoria = s.execute(select(OperacionAuditoria).where(
            OperacionAuditoria.operacion == "MOVIMIENTO_AJUSTE_NEGATIVO")).scalar_one()
    assert auditoria.entidad_id == str(cuerpo["id"]) and auditoria.detalle["motivo_codigo"] == "VENCIMIENTO_DESTRUCCION"

    # Positivos rechazados; tras el ajuste sigue sin ser vendible.
    assert _ajuste(client, datos.op_centro, datos.centro, lote_id, 3, motivo="CONTEO_FISICO").status_code == 422
    fila = _inventario(client, datos.op_centro, datos.centro)["NV"]
    assert (fila["cantidad_fisica"], fila["disponible_para_venta"]) == (2, 0)
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 2


def test_ajuste_no_vendible_no_genera_negativos(client, factory, datos: Datos, reloj):
    lote_id, existencia_id = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                              fabricante_id=datos.fab_alfa, numero="V1", vence=dias(reloj, -1),
                                              fisica=3)
    r = _ajuste(client, datos.op_centro, datos.centro, lote_id, -4)
    assert r.status_code == 422
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 3
    assert _ajuste(client, datos.op_centro, datos.centro, lote_id, -3).status_code == 201
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 0


def test_ajuste_sobre_lote_vencido_con_reservas_exige_liberacion(client, factory, settings, datos: Datos, reloj):
    """Un lote reservado que pasa a vencido (p. ej. fecha corregida por el
    administrador) solo se ajusta liberando las reservas afectadas (PN-08)."""
    lote_id, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                              fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90),
                                              fisica=5)
    reserva = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 4)
    with factory() as s, s.begin():
        s.execute(text("UPDATE lote SET fecha_vencimiento = :f WHERE id = :id"),
                  {"f": dias(reloj, -1), "id": lote_id})

    sin_liberar = _ajuste(client, datos.op_norte, datos.norte, lote_id, -5)
    assert sin_liberar.status_code == 422 and "PN-08" in sin_liberar.json()["mensaje"]
    assert leer_existencia(factory, existencia_id).cantidad_reservada == 4

    con_liberar = _ajuste(client, datos.op_norte, datos.norte, lote_id, -5, reservas_a_cancelar=[reserva.id])
    assert con_liberar.status_code == 201
    assert con_liberar.json()["reservas_canceladas"] == [reserva.id]
    existencia = leer_existencia(factory, existencia_id)
    assert (existencia.cantidad_fisica, existencia.cantidad_reservada) == (0, 0)
    with factory() as s:
        assert s.get_one(Reserva, reserva.id).motivo_cierre == "PERDIDA_INVENTARIO"
    verificar_conciliacion(factory)


def test_ajuste_no_vendible_es_idempotente(client, factory, datos: Datos, reloj):
    lote_id, existencia_id = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                              fabricante_id=datos.fab_alfa, numero="B1", vence=dias(reloj, 90),
                                              fisica=6, bloqueada=True)
    clave = uuid.uuid4().hex
    primera = _ajuste(client, datos.op_centro, datos.centro, lote_id, -2, clave=clave)
    segunda = _ajuste(client, datos.op_centro, datos.centro, lote_id, -2, clave=clave)
    assert primera.status_code == segunda.status_code == 201
    assert segunda.headers["Idempotent-Replayed"] == "true"
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 4


def test_control_especial_sigue_excluido_de_ajustes(client, factory, datos: Datos, reloj):
    lote_id, _ = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.clonazepam,
                                  fabricante_id=datos.fab_alfa, numero="C1", vence=dias(reloj, -1), fisica=3)
    r = _ajuste(client, datos.op_centro, datos.centro, lote_id, -1)
    assert r.status_code == 422 and "control especial" in r.json()["mensaje"]


# ============================================================ 3. cadena de frío


def test_cadena_de_frio_no_es_vendible_ni_reservable_pero_sigue_visible(client, factory, settings, datos: Datos,
                                                                          reloj, insulina):
    r = client.post(f"/sedes/{datos.norte}/entradas", headers=cabeceras(datos.op_norte, uuid.uuid4().hex),
                    json={"lineas": [{"presentacion_id": insulina, "fabricante_id": datos.fab_alfa,
                                      "numero_lote": "INS-1", "fecha_vencimiento": dias(reloj, 120).isoformat(),
                                      "cantidad": 8}]})
    assert r.status_code == 201
    lote_id = r.json()["detalles"][0]["lote_id"]

    fila = _inventario(client, datos.op_norte, datos.norte)["INS-1"]
    assert (fila["cantidad_fisica"], fila["cantidad_disponible"], fila["disponible_para_venta"]) == (8, 8, 0)

    disp = client.get("/disponibilidad", headers=cabeceras(datos.op_centro), params={"presentacion_id": insulina}).json()
    norte = next(s for s in disp["sedes"] if s["sede_id"] == datos.norte)
    assert (norte["cantidad_fisica"], norte["disponible_para_venta"]) == (8, 0)
    assert disp["operable"] is False and "Cadena de frío" in disp["nota"]

    fefo = client.get(f"/sedes/{datos.norte}/sugerencia-fefo", headers=cabeceras(datos.op_norte),
                      params={"presentacion_id": insulina, "cantidad": 1}).json()
    assert fefo["lotes"] == [] and fefo["cantidad_cubierta"] == 0

    salida = client.post(f"/sedes/{datos.norte}/salidas", headers=cabeceras(datos.op_norte, uuid.uuid4().hex),
                         json={"lineas": [{"lote_id": lote_id, "cantidad": 1}]})
    assert salida.status_code == 422 and "cadena de frío" in salida.json()["mensaje"]
    with pytest.raises(ReglaNegocio, match="cadena de frío"):
        reservar(factory, settings, datos.op_centro, datos.norte, insulina, 1)
    assert leer_existencia(factory, fila["existencia_id"]).cantidad_fisica == 8


def test_insulina_glargina_simulada_no_es_vendible(client, factory, settings):
    ejecutar_transaccion(factory, lambda s: cargar(s, settings.chain_timezone))
    h = {"X-Usuario-Uid": "dev-admin"}
    with factory() as s:
        insulina = s.execute(select(Presentacion).join(Medicamento).where(
            Medicamento.nombre == "Insulina glargina")).scalar_one()
    assert insulina.cadena_frio is True and insulina.activa is True

    disp = client.get("/disponibilidad", headers=h, params={"presentacion_id": insulina.id}).json()
    assert disp["operable"] is False
    assert all(s["disponible_para_venta"] == 0 for s in disp["sedes"])
    assert sum(s["cantidad_fisica"] for s in disp["sedes"]) > 0  # existencias conservadas

    visibles = []
    for sede in client.get("/sedes", headers=h).json():
        for fila in client.get(f"/sedes/{sede['id']}/inventario", headers=h).json():
            if fila["presentacion_id"] == insulina.id:
                visibles.append(fila)
                assert fila["disponible_para_venta"] == 0
    assert visibles  # siguen en la consulta administrativa
