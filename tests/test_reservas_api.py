"""API HTTP de reservas (fase 2): R1-R10, D1-D5, PT-02 e idempotencia.

Todas las pruebas usan PostgreSQL real (tests/conftest.py) y la aplicación
completa mediante TestClient.
"""

import json
import re
import threading
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.models import Movimiento, OperacionAuditoria, OutboxEvento, Reserva, ReservaHistorial
from tests.ayudas_reservas import forzar_vencimiento, verificar_conciliacion
from tests.conftest import Datos, crear_existencia, dias, leer_existencia


def clave() -> str:
    return uuid.uuid4().hex


def h(actor, idem: str | None = None) -> dict[str, str]:
    cabeceras = {"X-Usuario-Uid": actor.uid}
    if idem:
        cabeceras["Idempotency-Key"] = idem
    return cabeceras


def crear(client, actor, recogida, presentacion, cantidad, idem=None, **extra):
    cuerpo = {"sede_recogida_id": recogida, "presentacion_id": presentacion, "cantidad": cantidad, **extra}
    return client.post("/reservas", headers=h(actor, idem or clave()), json=cuerpo)


def entregar(client, actor, reserva_id, idem=None):
    return client.post(f"/reservas/{reserva_id}/entrega", headers=h(actor, idem or clave()))


def cancelar(client, actor, reserva_id, idem=None):
    return client.post(f"/reservas/{reserva_id}/cancelacion", headers=h(actor, idem or clave()))


def contar(factory, modelo, *condiciones) -> int:
    with factory() as session:
        return session.execute(select(func.count()).select_from(modelo).where(*condiciones)).scalar_one()


def estado(factory, reserva_id) -> str:
    with factory() as session:
        return session.get_one(Reserva, reserva_id).estado


def norte_con_dos_lotes(factory, datos: Datos, reloj):
    """Norte: PRONTO (vence en 30 días, 3 u.) y TARDE (300 días, 10 u.)."""
    comunes = dict(sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa)
    pronto = crear_existencia(factory, numero="PRONTO", vence=dias(reloj, 30), fisica=3, **comunes)
    tarde = crear_existencia(factory, numero="TARDE", vence=dias(reloj, 300), fisica=10, **comunes)
    return pronto, tarde


def reserva_en_norte(client, factory, datos: Datos, reloj, cantidad=3, fisica=5) -> dict:
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="L1", vence=dias(reloj, 90), fisica=fisica)
    r = crear(client, datos.op_centro, datos.norte, datos.acetaminofen, cantidad)
    assert r.status_code == 201, r.json()
    return r.json()


def en_paralelo(app, n: int, tarea) -> list:
    """n peticiones HTTP simultáneas, cada una con su propio TestClient."""
    barrera = threading.Barrier(n)

    def envolver(i):
        cliente = TestClient(app)
        barrera.wait()
        return tarea(cliente, i)

    with ThreadPoolExecutor(max_workers=n) as pool:
        return list(pool.map(envolver, range(n)))


# ================================================================== creación


def test_crear_reserva_aparta_unidades_por_fefo_con_vigencia_de_24_horas(client, factory, datos: Datos, reloj):
    """R1, R4, PN-04: varios lotes por FEFO, F sin cambios, R + q, código y 24 h."""
    (lote_pronto, ex_pronto), (lote_tarde, ex_tarde) = norte_con_dos_lotes(factory, datos, reloj)
    r = crear(client, datos.op_centro, datos.norte, datos.acetaminofen, 5)

    assert r.status_code == 201
    cuerpo = r.json()
    assert cuerpo["estado"] == "ACTIVA" and cuerpo["cerrada_en"] is None
    assert re.fullmatch(r"R-[0-9A-F]{10}", cuerpo["codigo"])
    assert (cuerpo["sede_solicitante_id"], cuerpo["sede_recogida_id"]) == (datos.centro, datos.norte)
    creada, expira = datetime.fromisoformat(cuerpo["creada_en"]), datetime.fromisoformat(cuerpo["expira_en"])
    assert expira - creada == timedelta(hours=24)
    assert [(a["lote_id"], a["cantidad"]) for a in cuerpo["asignaciones"]] == [(lote_pronto, 3), (lote_tarde, 2)]
    assert sum(a["cantidad"] for a in cuerpo["asignaciones"]) == 5
    pronto, tarde = leer_existencia(factory, ex_pronto), leer_existencia(factory, ex_tarde)
    assert (pronto.cantidad_fisica, pronto.cantidad_reservada) == (3, 3)
    assert (tarde.cantidad_fisica, tarde.cantidad_reservada) == (10, 2)
    assert contar(factory, OutboxEvento, OutboxEvento.tipo_evento == "RESERVA_ACTIVA") == 1
    assert contar(factory, OperacionAuditoria, OperacionAuditoria.operacion == "RESERVA_CREADA") == 1
    verificar_conciliacion(factory)


def test_crear_reserva_rechaza_cantidad_insuficiente_sin_reservas_parciales(client, factory, datos: Datos, reloj):
    """R2: D < q => 422 sin modificar R en ningún lote."""
    (_, ex_pronto), (_, ex_tarde) = norte_con_dos_lotes(factory, datos, reloj)
    r = crear(client, datos.op_centro, datos.norte, datos.acetaminofen, 14)
    assert r.status_code == 422
    assert r.json()["codigo"] == "REGLA_NEGOCIO"
    assert r.json()["detalle"] == {"solicitada": 14, "disponible": 13}
    assert leer_existencia(factory, ex_pronto).cantidad_reservada == 0
    assert leer_existencia(factory, ex_tarde).cantidad_reservada == 0
    assert contar(factory, Reserva) == 0


def test_crear_reserva_rechaza_lotes_vencidos_bloqueados_y_presentaciones_no_vendibles(client, factory, datos: Datos,
                                                                                       reloj):
    """R5 y criterio 2: solo lotes vencidos, bloqueados o que vencen durante la vigencia => 422."""
    comunes = dict(sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa)
    ex_ids = [
        crear_existencia(factory, numero="VENCIDO", vence=dias(reloj, -1), fisica=50, **comunes)[1],
        crear_existencia(factory, numero="BLOQ", vence=dias(reloj, 100), fisica=50, bloqueada=True, **comunes)[1],
        crear_existencia(factory, numero="MANANA", vence=dias(reloj, 1), fisica=50, **comunes)[1],  # PN-01.B
    ]
    r = crear(client, datos.op_centro, datos.norte, datos.acetaminofen, 1)
    assert r.status_code == 422 and r.json()["codigo"] == "REGLA_NEGOCIO"
    assert all(leer_existencia(factory, e).cantidad_reservada == 0 for e in ex_ids)

    # Presentaciones no vendibles: control especial (PN-09), cadena de frío y
    # presentación inactiva (PN-09.P1, PN-13), aunque tengan lotes válidos.
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.ibuprofeno, fabricante_id=datos.fab_beta,
                     numero="I1", vence=dias(reloj, 100), fisica=50)
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.clonazepam, fabricante_id=datos.fab_beta,
                     numero="C1", vence=dias(reloj, 100), fisica=50)
    r = crear(client, datos.op_centro, datos.norte, datos.clonazepam, 1)
    assert r.status_code == 422 and "control especial" in r.json()["mensaje"]
    for columna, valor, texto in [("cadena_frio", True, "cadena de frío"), ("activa", False, "no está activa")]:
        with factory() as session, session.begin():
            session.execute(text(f"UPDATE presentacion SET {columna} = :v WHERE id = :id"),
                            {"v": valor, "id": datos.ibuprofeno})
        r = crear(client, datos.op_centro, datos.norte, datos.ibuprofeno, 1)
        assert r.status_code == 422 and texto in r.json()["mensaje"], r.json()
        with factory() as session, session.begin():
            session.execute(text("UPDATE presentacion SET cadena_frio = false, activa = true WHERE id = :id"),
                            {"id": datos.ibuprofeno})
    assert contar(factory, Reserva) == 0
    # Con la presentación de nuevo vendible, la reserva procede.
    assert crear(client, datos.op_centro, datos.norte, datos.ibuprofeno, 1).status_code == 201


def test_permisos_y_validaciones_de_creacion(client, factory, datos: Datos, reloj):
    """D2, PN-01.D/E: solo un operador, desde su sede, sobre otra sede."""
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="L1", vence=dias(reloj, 90), fisica=10)
    # El administrador no crea reservas, indique o no la sede solicitante.
    for extra in ({}, {"sede_solicitante_id": datos.centro}):
        r = crear(client, datos.admin, datos.norte, datos.acetaminofen, 1, **extra)
        assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO"
    # Un operador no reserva en nombre de otra sede.
    assert crear(client, datos.op_centro, datos.norte, datos.acetaminofen, 1,
                 sede_solicitante_id=datos.sur).status_code == 403
    # Sedes distintas.
    r = crear(client, datos.op_norte, datos.norte, datos.acetaminofen, 1)
    assert r.status_code == 422 and "sedes distintas" in r.json()["mensaje"]
    # Recursos inexistentes.
    assert crear(client, datos.op_centro, 999_999, datos.acetaminofen, 1).status_code == 404
    assert crear(client, datos.op_centro, datos.norte, 999_999, 1).status_code == 404
    # Autenticación, idempotencia y validación.
    cuerpo = {"sede_recogida_id": datos.norte, "presentacion_id": datos.acetaminofen, "cantidad": 1}
    assert client.post("/reservas", headers={"Idempotency-Key": clave()}, json=cuerpo).status_code == 401
    assert client.post("/reservas", headers={"X-Usuario-Uid": "desconocido", "Idempotency-Key": clave()},
                       json=cuerpo).status_code == 401
    sin_clave = client.post("/reservas", headers=h(datos.op_centro), json=cuerpo)
    assert sin_clave.status_code == 422 and sin_clave.json()["codigo"] == "IDEMPOTENCIA_INVALIDA"
    assert client.post("/reservas", headers=h(datos.op_centro, "corta"), json=cuerpo).status_code == 422
    for invalida in (0, -1, 1.5, "dos"):
        assert crear(client, datos.op_centro, datos.norte, datos.acetaminofen, invalida).status_code == 422
    assert contar(factory, Reserva) == 0
    # El operador puede indicar explícitamente su propia sede.
    r = crear(client, datos.op_centro, datos.norte, datos.acetaminofen, 1, sede_solicitante_id=datos.centro)
    assert r.status_code == 201 and r.json()["sede_solicitante_id"] == datos.centro


# ================================================================== consulta (D1, D4, D5)


def test_consulta_por_id_y_por_codigo_segun_d1(client, factory, datos: Datos, reloj):
    reserva = reserva_en_norte(client, factory, datos, reloj)
    for actor in (datos.admin, datos.op_centro, datos.op_norte):  # global, solicitante, recogida
        por_id = client.get(f"/reservas/{reserva['id']}", headers=h(actor))
        por_codigo = client.get(f"/reservas/codigo/{reserva['codigo']}", headers=h(actor))
        assert por_id.status_code == por_codigo.status_code == 200
        assert por_id.json() == por_codigo.json()
        cuerpo = por_id.json()
        assert cuerpo["estado"] == "ACTIVA" and cuerpo["vencida"] is False
        assert {k: cuerpo[k] for k in reserva} == reserva
    # Búsqueda sin distinguir mayúsculas.
    assert client.get(f"/reservas/codigo/{reserva['codigo'].lower()}", headers=h(datos.op_norte)).status_code == 200


def test_tercera_sede_no_consulta_ni_obtiene_informacion_de_la_reserva(client, factory, datos: Datos, reloj):
    reserva = reserva_en_norte(client, factory, datos, reloj)
    for ruta in (f"/reservas/{reserva['id']}", f"/reservas/codigo/{reserva['codigo']}"):
        r = client.get(ruta, headers=h(datos.op_sur))
        assert r.status_code == 403
        assert r.json() == {"codigo": "PERMISO_DENEGADO",
                            "mensaje": "El usuario no está autorizado para consultar esta reserva.", "detalle": {}}
        assert client.get(ruta).status_code == 401
    assert client.get("/reservas/999999", headers=h(datos.admin)).status_code == 404
    assert client.get("/reservas/codigo/R-0000000000", headers=h(datos.admin)).status_code == 404
    # Las rutas no se confunden: un código no se interpreta como identificador.
    assert client.get(f"/reservas/{reserva['codigo']}", headers=h(datos.admin)).status_code == 422
    assert client.get("/reservas/0", headers=h(datos.admin)).status_code == 422
    assert client.get("/reservas/codigo/" + "X" * 21, headers=h(datos.admin)).status_code == 422


def test_get_de_reserva_vencida_muestra_vencida_sin_modificar_la_base(client, factory, datos: Datos, reloj):
    """D4: ACTIVA con vencida=true; el GET no expira ni libera existencias."""
    reserva = reserva_en_norte(client, factory, datos, reloj, cantidad=3)
    existencia_id = reserva["asignaciones"][0]["existencia_id"]
    forzar_vencimiento(factory, reserva["id"])

    def foto():
        e = leer_existencia(factory, existencia_id)
        return (estado(factory, reserva["id"]), e.cantidad_fisica, e.cantidad_reservada,
                contar(factory, ReservaHistorial), contar(factory, OutboxEvento), contar(factory, OperacionAuditoria),
                contar(factory, Movimiento))

    antes = foto()
    for ruta in (f"/reservas/{reserva['id']}", f"/reservas/codigo/{reserva['codigo']}"):
        for actor in (datos.admin, datos.op_norte):
            cuerpo = client.get(ruta, headers=h(actor)).json()
            assert (cuerpo["estado"], cuerpo["vencida"]) == ("ACTIVA", True)
    assert foto() == antes == ("ACTIVA", 5, 3, 1, 1, 1, 0)
    verificar_conciliacion(factory)


# ================================================================== entrega y cancelación


def test_entrega_por_operador_de_recogida_con_salida_vinculada(client, factory, datos: Datos, reloj):
    """R6, D3."""
    reserva = reserva_en_norte(client, factory, datos, reloj, cantidad=3, fisica=5)
    existencia_id = reserva["asignaciones"][0]["existencia_id"]
    for actor in (datos.op_centro, datos.op_sur, datos.admin):  # solicitante, tercera sede, administrador
        r = entregar(client, actor, reserva["id"])
        assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO"
        assert r.json()["detalle"] == {}  # no revela las sedes de la reserva
    assert estado(factory, reserva["id"]) == "ACTIVA"

    r = entregar(client, datos.op_norte, reserva["id"])
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["estado"] == "COMPLETADA" and cuerpo["motivo_cierre"] == "ENTREGA"
    with factory() as session:
        salida = session.get_one(Movimiento, cuerpo["movimiento_salida_id"])
        assert (salida.tipo_codigo, salida.reserva_id, salida.sede_id) == ("SALIDA_RESERVA", reserva["id"], datos.norte)
        assert session.get_one(Reserva, reserva["id"]).movimiento_cierre_id == salida.id
    existencia = leer_existencia(factory, existencia_id)
    assert (existencia.cantidad_fisica, existencia.cantidad_reservada) == (2, 0)  # F - q, R - q
    assert entregar(client, datos.op_norte, 999_999).status_code == 404
    verificar_conciliacion(factory)


def test_cancelacion_por_sede_solicitante_o_de_recogida_libera_existencias(client, factory, datos: Datos, reloj):
    """R7, D3: R - q y F sin cambios."""
    _, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                        fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=10)
    primera = crear(client, datos.op_centro, datos.norte, datos.acetaminofen, 3).json()
    segunda = crear(client, datos.op_centro, datos.norte, datos.acetaminofen, 4).json()
    assert leer_existencia(factory, existencia_id).cantidad_reservada == 7
    for actor in (datos.op_sur, datos.admin):
        assert cancelar(client, actor, primera["id"]).status_code == 403

    for reserva, actor, reservada in ((primera, datos.op_centro, 4), (segunda, datos.op_norte, 0)):
        r = cancelar(client, actor, reserva["id"])
        assert r.status_code == 200
        assert (r.json()["estado"], r.json()["motivo_cierre"]) == ("CANCELADA", "CANCELACION_OPERADOR")
        existencia = leer_existencia(factory, existencia_id)
        assert (existencia.cantidad_fisica, existencia.cantidad_reservada) == (10, reservada)
    assert contar(factory, Movimiento) == 0
    assert cancelar(client, datos.op_centro, 999_999).status_code == 404
    verificar_conciliacion(factory)


def test_estados_finales_no_admiten_transiciones(client, factory, datos: Datos, reloj):
    """R8: 409 sin efectos."""
    reserva = reserva_en_norte(client, factory, datos, reloj)
    assert cancelar(client, datos.op_centro, reserva["id"]).status_code == 200
    for r in (entregar(client, datos.op_norte, reserva["id"]), cancelar(client, datos.op_norte, reserva["id"])):
        assert r.status_code == 409 and r.json()["codigo"] == "ESTADO_RESERVA_INVALIDO"
    assert contar(factory, Movimiento) == 0
    assert contar(factory, ReservaHistorial) == 2
    verificar_conciliacion(factory)


# ================================================================== idempotencia (R9)


def test_creacion_idempotente(client, factory, datos: Datos, reloj):
    _, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                        fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=10)
    idem = clave()
    primera = crear(client, datos.op_centro, datos.norte, datos.acetaminofen, 2, idem=idem)
    # Omitir la sede solicitante o indicar la propia es la misma petición.
    segunda = crear(client, datos.op_centro, datos.norte, datos.acetaminofen, 2, idem=idem,
                    sede_solicitante_id=datos.centro)
    assert primera.status_code == segunda.status_code == 201
    assert "Idempotent-Replayed" not in primera.headers
    assert segunda.headers["Idempotent-Replayed"] == "true"
    assert json.dumps(primera.json(), sort_keys=True) == json.dumps(segunda.json(), sort_keys=True)
    assert contar(factory, Reserva) == 1
    assert leer_existencia(factory, existencia_id).cantidad_reservada == 2
    # Misma clave con otro contenido => 422 sin efectos.
    distinta = crear(client, datos.op_centro, datos.norte, datos.acetaminofen, 3, idem=idem)
    assert distinta.status_code == 422 and distinta.json()["codigo"] == "IDEMPOTENCIA_INVALIDA"
    # Un rechazo sin efectos no consume la clave.
    otra = clave()
    assert crear(client, datos.op_centro, datos.norte, datos.acetaminofen, 50, idem=otra).status_code == 422
    assert crear(client, datos.op_centro, datos.norte, datos.acetaminofen, 1, idem=otra).status_code == 201
    assert contar(factory, Reserva) == 2


def test_entrega_idempotente_no_genera_una_segunda_salida(client, factory, datos: Datos, reloj):
    reserva = reserva_en_norte(client, factory, datos, reloj, cantidad=3, fisica=5)
    idem = clave()
    primera = entregar(client, datos.op_norte, reserva["id"], idem)
    repetida = entregar(client, datos.op_norte, reserva["id"], idem)
    assert primera.status_code == repetida.status_code == 200
    assert repetida.headers["Idempotent-Replayed"] == "true"
    assert repetida.json()["movimiento_salida_id"] == primera.json()["movimiento_salida_id"]
    assert json.dumps(primera.json(), sort_keys=True) == json.dumps(repetida.json(), sort_keys=True)
    # Otra clave: la reserva ya está cerrada => 409, sin segunda salida.
    otra = entregar(client, datos.op_norte, reserva["id"])
    assert otra.status_code == 409 and otra.json()["codigo"] == "ESTADO_RESERVA_INVALIDO"
    # La misma clave para otra reserva es una petición distinta => 422.
    segunda = crear(client, datos.op_centro, datos.norte, datos.acetaminofen, 1).json()
    assert entregar(client, datos.op_norte, segunda["id"], idem).status_code == 422
    assert contar(factory, Movimiento) == 1
    assert leer_existencia(factory, reserva["asignaciones"][0]["existencia_id"]).cantidad_fisica == 2
    verificar_conciliacion(factory)


def test_cancelacion_idempotente_devuelve_el_resultado_registrado(client, factory, datos: Datos, reloj):
    reserva = reserva_en_norte(client, factory, datos, reloj)
    idem = clave()
    primera = cancelar(client, datos.op_centro, reserva["id"], idem)
    repetida = cancelar(client, datos.op_centro, reserva["id"], idem)
    assert primera.status_code == repetida.status_code == 200
    assert repetida.headers["Idempotent-Replayed"] == "true"
    assert json.dumps(primera.json(), sort_keys=True) == json.dumps(repetida.json(), sort_keys=True)
    assert contar(factory, ReservaHistorial, ReservaHistorial.estado_nuevo == "CANCELADA") == 1
    assert contar(factory, OutboxEvento, OutboxEvento.tipo_evento == "RESERVA_CANCELADA") == 1
    verificar_conciliacion(factory)


# ================================================================== expiración durante una transición (PN-01.C)


@pytest.mark.parametrize("transicion, actor", [("entrega", "op_norte"), ("cancelacion", "op_centro")])
def test_transicion_sobre_reserva_vencida_confirma_la_expiracion_y_responde_409(transicion, actor, client, factory,
                                                                               datos: Datos, reloj):
    reserva = reserva_en_norte(client, factory, datos, reloj, cantidad=3, fisica=5)
    existencia_id = reserva["asignaciones"][0]["existencia_id"]
    forzar_vencimiento(factory, reserva["id"])
    ruta = f"/reservas/{reserva['id']}/{transicion}"

    # Un usuario sin permiso no provoca la expiración.
    assert client.post(ruta, headers=h(datos.op_sur, clave())).status_code == 403
    assert estado(factory, reserva["id"]) == "ACTIVA"

    idem = clave()
    primera = client.post(ruta, headers=h(getattr(datos, actor), idem))
    assert primera.status_code == 409 and primera.json()["codigo"] == "RESERVA_EXPIRADA"
    with factory() as session:
        persistida = session.get_one(Reserva, reserva["id"])
        assert (persistida.estado, persistida.cierre_por_sistema, persistida.motivo_cierre) == \
            ("EXPIRADA", True, "EXPIRACION")
    existencia = leer_existencia(factory, existencia_id)
    assert (existencia.cantidad_fisica, existencia.cantidad_reservada) == (5, 0)
    assert contar(factory, Movimiento) == 0
    assert contar(factory, OutboxEvento, OutboxEvento.tipo_evento == "RESERVA_EXPIRADA") == 1
    assert contar(factory, OperacionAuditoria, OperacionAuditoria.operacion == "RESERVA_EXPIRADA") == 1

    # El reintento con la misma clave devuelve el mismo 409 registrado.
    repetida = client.post(ruta, headers=h(getattr(datos, actor), idem))
    assert repetida.status_code == 409 and repetida.json() == primera.json()
    assert repetida.headers["Idempotent-Replayed"] == "true"
    # Con otra clave: la reserva ya está cerrada.
    assert client.post(ruta, headers=h(getattr(datos, actor), clave())).json()["codigo"] == "ESTADO_RESERVA_INVALIDO"
    consulta = client.get(f"/reservas/{reserva['id']}", headers=h(datos.admin)).json()
    assert (consulta["estado"], consulta["vencida"]) == ("EXPIRADA", True)
    assert contar(factory, ReservaHistorial, ReservaHistorial.estado_nuevo == "EXPIRADA") == 1
    verificar_conciliacion(factory)


# ================================================================== concurrencia por HTTP (R3, PT-02)


@pytest.mark.concurrencia
def test_reservas_http_concurrentes_no_sobreasignan(client, factory, datos: Datos, reloj):
    """R3: con D = 5, dos reservas de 4 => una; con D = 10, veinte de 1 => diez."""
    _, ex_sur = crear_existencia(factory, sede_id=datos.sur, presentacion_id=datos.acetaminofen,
                                 fabricante_id=datos.fab_alfa, numero="S1", vence=dias(reloj, 90), fisica=5)
    resultados = en_paralelo(client.app, 2, lambda c, _i: crear(c, datos.op_centro, datos.sur,
                                                                datos.acetaminofen, 4).status_code)
    assert Counter(resultados) == Counter({201: 1, 422: 1})
    assert leer_existencia(factory, ex_sur).cantidad_reservada == 4

    _, ex_norte = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.ibuprofeno,
                                   fabricante_id=datos.fab_beta, numero="N1", vence=dias(reloj, 90), fisica=10)
    resultados = en_paralelo(client.app, 20, lambda c, _i: crear(c, datos.op_centro, datos.norte,
                                                                 datos.ibuprofeno, 1).status_code)
    assert Counter(resultados) == Counter({201: 10, 422: 10})
    existencia = leer_existencia(factory, ex_norte)
    assert (existencia.cantidad_fisica, existencia.cantidad_reservada) == (10, 10)
    verificar_conciliacion(factory)


@pytest.mark.concurrencia
def test_misma_clave_en_paralelo_crea_una_sola_reserva(client, factory, datos: Datos, reloj):
    _, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                        fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=10)
    idem = clave()
    respuestas = en_paralelo(client.app, 8, lambda c, _i: crear(c, datos.op_centro, datos.norte,
                                                                datos.acetaminofen, 2, idem=idem))
    exitosas = [r for r in respuestas if r.status_code == 201]
    # Las que esperaron a la primera devuelven su respuesta; ninguna repite el efecto.
    assert all(r.status_code in (201, 409) for r in respuestas), [r.status_code for r in respuestas]
    assert len({json.dumps(r.json(), sort_keys=True) for r in exitosas}) == 1
    assert sum(1 for r in exitosas if "Idempotent-Replayed" not in r.headers) == 1
    assert contar(factory, Reserva) == 1
    assert leer_existencia(factory, existencia_id).cantidad_reservada == 2
    verificar_conciliacion(factory)


@pytest.mark.concurrencia
def test_entrega_y_cancelacion_http_simultaneas_solo_una_gana(client, factory, datos: Datos, reloj):
    _, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                        fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=5)
    for _ in range(4):
        reserva = crear(client, datos.op_centro, datos.norte, datos.acetaminofen, 1).json()
        operaciones = [lambda c: entregar(c, datos.op_norte, reserva["id"]),
                       lambda c: cancelar(c, datos.op_centro, reserva["id"])]
        codigos = en_paralelo(client.app, 2, lambda c, i: operaciones[i](c).status_code)
        assert sorted(codigos) == [200, 409]
        verificar_conciliacion(factory)
    with factory() as session:
        finales = Counter(session.execute(select(Reserva.estado)).scalars())
    assert finales["COMPLETADA"] + finales["CANCELADA"] == 4
    assert contar(factory, Movimiento) == finales["COMPLETADA"]
    existencia = leer_existencia(factory, existencia_id)
    assert (existencia.cantidad_fisica, existencia.cantidad_reservada) == (5 - finales["COMPLETADA"], 0)


@pytest.mark.concurrencia
def test_entregas_repetidas_en_paralelo_con_la_misma_clave_generan_una_salida(client, factory, datos: Datos, reloj):
    reserva = reserva_en_norte(client, factory, datos, reloj, cantidad=2, fisica=5)
    idem = clave()
    respuestas = en_paralelo(client.app, 6, lambda c, _i: entregar(c, datos.op_norte, reserva["id"], idem))
    exitosas = [r for r in respuestas if r.status_code == 200]
    assert all(r.status_code in (200, 409) for r in respuestas)
    assert len({r.json()["movimiento_salida_id"] for r in exitosas}) == 1
    assert contar(factory, Movimiento) == 1
    assert leer_existencia(factory, reserva["asignaciones"][0]["existencia_id"]).cantidad_fisica == 3
    verificar_conciliacion(factory)
