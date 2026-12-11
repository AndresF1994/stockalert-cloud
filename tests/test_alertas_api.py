"""Fase 4, F4-5: API de alertas y umbrales (autorización por rol y sede)."""

import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import create_app
from app.models import Alerta, OperacionAuditoria, StockMinimo
from tests.conftest import Datos, crear_existencia, dias
from tests.sesiones_ayuda import URL_BASE, abrir_sesion, identidad
from tests.test_autenticacion_bearer import _entorno_limpio, settings_ip  # noqa: F401
from tests.verificador_simulado import VerificadorSimulado


def h(actor) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return {"X-Usuario-Uid": actor.uid}


def fijar(client, actor, sede, pres, minimo):  # type: ignore[no-untyped-def]
    return client.put(f"/sedes/{sede}/umbrales/{pres}", json={"cantidad_minima": minimo}, headers=h(actor))


def test_admin_fija_umbral_y_reevalua_en_la_misma_transaccion(client, factory, reloj, datos: Datos):
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="A1", vence=dias(reloj, 90), fisica=8)
    r = fijar(client, datos.admin, datos.norte, datos.acetaminofen, 8)
    assert r.status_code == 200, r.text
    assert (r.json()["cantidad_minima"], r.json()["disponible"], r.json()["alerta"]) == (8, 8, "ABIERTA")
    r = fijar(client, datos.admin, datos.norte, datos.acetaminofen, 7)
    assert (r.json()["alerta"], r.json()["cantidad_minima"]) == ("CERRADA", 7)
    assert fijar(client, datos.admin, datos.norte, datos.acetaminofen, 7).json()["alerta"] == "SIN_CAMBIO"
    with factory() as s:
        assert s.scalar(select(StockMinimo.cantidad_minima)) == 7
        eventos = list(s.scalars(select(OperacionAuditoria).where(
            OperacionAuditoria.operacion == "UMBRAL_STOCK_MINIMO_FIJADO").order_by(OperacionAuditoria.id)))
    assert [(e.detalle["anterior"], e.detalle["nuevo"]) for e in eventos] == [(None, 8), (8, 7), (7, 7)]
    umbrales = client.get(f"/sedes/{datos.norte}/umbrales", headers=h(datos.op_norte)).json()
    assert [(u["presentacion_id"], u["cantidad_minima"]) for u in umbrales] == [(datos.acetaminofen, 7)]


def test_consulta_de_alertas_por_sede_estado_y_tipo(client, factory, reloj, datos: Datos):
    fijar(client, datos.admin, datos.norte, datos.acetaminofen, 1)
    fijar(client, datos.admin, datos.norte, datos.ibuprofeno, 1)
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.ibuprofeno, fabricante_id=datos.fab_alfa,
                     numero="I1", vence=dias(reloj, 90), fisica=5)
    fijar(client, datos.admin, datos.norte, datos.ibuprofeno, 2)  # cierra la de ibuprofeno
    fijar(client, datos.admin, datos.sur, datos.acetaminofen, 1)
    todas = client.get(f"/sedes/{datos.norte}/alertas", headers=h(datos.op_norte)).json()
    assert len(todas) == 2 and {a["sede_id"] for a in todas} == {datos.norte}
    abiertas = client.get(f"/sedes/{datos.norte}/alertas?estado=ABIERTA", headers=h(datos.op_norte)).json()
    assert [a["presentacion_id"] for a in abiertas] == [datos.acetaminofen]
    cerradas = client.get(f"/sedes/{datos.norte}/alertas?estado=CERRADA&tipo=STOCK_MINIMO", headers=h(datos.admin))
    assert [a["presentacion_id"] for a in cerradas.json()] == [datos.ibuprofeno]
    assert client.get(f"/sedes/{datos.norte}/alertas?tipo=VENCIMIENTO", headers=h(datos.admin)).json() == []
    assert client.get(f"/sedes/{datos.norte}/alertas?estado=OTRO", headers=h(datos.admin)).status_code == 422
    assert client.get(f"/sedes/{datos.norte}/alertas?limite=0", headers=h(datos.admin)).status_code == 422


@pytest.mark.parametrize("ruta", ["alertas", "umbrales"])
def test_operador_de_otra_sede_no_consulta(client, datos: Datos, ruta):
    r = client.get(f"/sedes/{datos.norte}/{ruta}", headers=h(datos.op_sur))
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO"
    r = client.get(f"/sedes/999999/{ruta}", headers=h(datos.op_sur))  # no revela sedes inexistentes
    assert r.status_code == 403
    assert client.get(f"/sedes/999999/{ruta}", headers=h(datos.admin)).status_code == 404


def test_operadores_no_modifican_umbrales_ni_de_su_sede(client, factory, datos: Datos):
    for actor in (datos.op_norte, datos.op_sur):
        r = fijar(client, actor, datos.norte, datos.acetaminofen, 3)
        assert r.status_code == 403 and "administrador global" in r.json()["mensaje"]
    with factory() as s:
        assert s.scalar(select(StockMinimo)) is None


@pytest.mark.parametrize("cuerpo", [{"cantidad_minima": -1}, {"cantidad_minima": "3"}, {}, {"cantidad_minima": 1.5},
                                    {"cantidad_minima": 3, "extra": 1}])
def test_validacion_del_umbral(client, datos: Datos, cuerpo):
    r = client.put(f"/sedes/{datos.norte}/umbrales/{datos.acetaminofen}", json=cuerpo, headers=h(datos.admin))
    assert r.status_code == 422


def test_sede_o_presentacion_inexistente(client, datos: Datos):
    assert fijar(client, datos.admin, 999999, datos.acetaminofen, 1).status_code == 404
    assert fijar(client, datos.admin, datos.norte, 999999, 1).status_code == 404


def test_sin_cierre_manual_ni_borrado(client, datos: Datos):
    fijar(client, datos.admin, datos.norte, datos.acetaminofen, 1)
    rutas = client.get("/openapi.json").json()["paths"]
    for ruta, operaciones in rutas.items():
        if "alerta" in ruta or "umbral" in ruta:
            assert set(operaciones) <= {"get", "put"}, ruta
    assert client.delete(f"/sedes/{datos.norte}/umbrales/{datos.acetaminofen}", headers=h(datos.admin)).status_code == 405


def test_umbrales_concurrentes_dejan_estado_coherente(client, factory, reloj, datos: Datos):
    crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="CC", vence=dias(reloj, 90), fisica=5)
    valores = [2, 9, 4, 7, 5, 3, 8, 6]
    barrera = threading.Barrier(len(valores))
    estados: list[int] = []

    def tarea(v: int) -> None:
        barrera.wait()
        estados.append(fijar(client, datos.admin, datos.centro, datos.acetaminofen, v).status_code)

    hilos = [threading.Thread(target=tarea, args=(v,)) for v in valores]
    for t in hilos:
        t.start()
    for t in hilos:
        t.join(60)
    assert estados == [200] * len(valores)
    with factory() as s:
        final = s.scalar(select(StockMinimo.cantidad_minima))
        abiertas = list(s.scalars(select(Alerta).where(Alerta.estado == "ABIERTA")))
    assert len(abiertas) == (1 if 5 <= final else 0)  # la alerta corresponde al último umbral confirmado


def test_identity_platform_exige_sesion_y_csrf(settings, engine, datos: Datos):
    verificador = VerificadorSimulado({"t.admin": identidad(datos.admin.uid), "t.sur": identidad(datos.op_sur.uid)})
    app = create_app(settings_ip(settings), verificador=verificador)
    with TestClient(app, base_url=URL_BASE) as c:
        ruta = f"/sedes/{datos.norte}/umbrales/{datos.acetaminofen}"
        assert c.get(f"/sedes/{datos.norte}/alertas").status_code == 401
        assert c.put(ruta, json={"cantidad_minima": 1}).status_code == 401
        assert c.put(ruta, json={"cantidad_minima": 1}, headers={"X-Usuario-Uid": datos.admin.uid}).status_code == 401
        admin = abrir_sesion(c, "t.admin")
        sin_csrf = {"Cookie": admin["Cookie"]}
        r = c.put(ruta, json={"cantidad_minima": 1}, headers=sin_csrf)
        assert r.status_code == 403 and r.json()["codigo"] == "CSRF_INVALIDO"
        assert c.put(ruta, json={"cantidad_minima": 1}, headers=admin).status_code == 200
        sur = abrir_sesion(c, "t.sur")
        assert c.get(f"/sedes/{datos.norte}/alertas", headers=sur).status_code == 403
        assert c.put(ruta, json={"cantidad_minima": 2}, headers=sur).status_code == 403
    app.state.engine.dispose()
