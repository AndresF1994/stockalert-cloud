"""Precios de venta por presentación, únicos para la cadena (decisión 2026-12-11).

- Consulta: cualquier empleado autenticado.
- Fijar o cambiar: solo el administrador global, con auditoría del valor anterior.
- Pesos enteros y positivos, validados en la API y en la base de datos.
"""

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.models import OperacionAuditoria, PrecioVenta
from tests.conftest import Datos


def h(actor) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return {"X-Usuario-Uid": actor.uid}


def fijar(client, actor, pres, precio):  # type: ignore[no-untyped-def]
    return client.put(f"/precios/{pres}", json={"precio_cop": precio}, headers=h(actor))


def test_admin_fija_y_cambia_el_precio_con_auditoria(client, factory, datos: Datos):
    r = fijar(client, datos.admin, datos.acetaminofen, 12500)
    assert r.status_code == 200, r.text
    assert (r.json()["presentacion_id"], r.json()["precio_cop"]) == (datos.acetaminofen, 12500)
    r = fijar(client, datos.admin, datos.acetaminofen, 13900)
    assert r.status_code == 200 and r.json()["precio_cop"] == 13900
    with factory() as s:
        assert s.scalar(select(PrecioVenta.precio_cop)) == 13900
        eventos = list(s.scalars(select(OperacionAuditoria).where(
            OperacionAuditoria.operacion == "PRECIO_VENTA_FIJADO").order_by(OperacionAuditoria.id)))
    assert [(e.detalle["anterior"], e.detalle["nuevo"]) for e in eventos] == [(None, 12500), (12500, 13900)]


def test_todos_los_empleados_consultan_los_precios(client, datos: Datos):
    fijar(client, datos.admin, datos.ibuprofeno, 8000)
    fijar(client, datos.admin, datos.acetaminofen, 12500)
    for actor in (datos.admin, datos.op_norte, datos.op_sur):
        r = client.get("/precios", headers=h(actor))
        assert r.status_code == 200, r.text
        assert {(p["presentacion_id"], p["precio_cop"]) for p in r.json()} == {
            (datos.acetaminofen, 12500), (datos.ibuprofeno, 8000)}


def test_sin_autenticacion_no_se_consultan(client):
    assert client.get("/precios").status_code == 401


def test_operadores_no_fijan_precios(client, factory, datos: Datos):
    for actor in (datos.op_norte, datos.op_sur):
        r = fijar(client, actor, datos.acetaminofen, 9000)
        assert r.status_code == 403 and "administrador global" in r.json()["mensaje"]
    with factory() as s:
        assert s.scalar(select(PrecioVenta)) is None


def test_presentacion_inexistente(client, datos: Datos):
    assert fijar(client, datos.admin, 999999, 1000).status_code == 404


@pytest.mark.parametrize("cuerpo", [{"precio_cop": 0}, {"precio_cop": -5}, {"precio_cop": "1000"}, {},
                                    {"precio_cop": 10.5}, {"precio_cop": 100_000_001},
                                    {"precio_cop": 1000, "extra": 1}])
def test_validacion_del_precio(client, datos: Datos, cuerpo):
    r = client.put(f"/precios/{datos.acetaminofen}", json=cuerpo, headers=h(datos.admin))
    assert r.status_code == 422, cuerpo


def test_la_base_rechaza_precios_no_positivos(factory, datos: Datos):
    with factory() as s, pytest.raises(IntegrityError):
        s.execute(text("INSERT INTO precio_venta (presentacion_id, precio_cop) VALUES (:p, 0)"),
                  {"p": datos.acetaminofen})
        s.commit()


# --- Alerta de precio frente a la competencia (precios extraídos por el Job de IA) ---

def competidor(factory, pres, nombre, precio, confianza="alta"):  # type: ignore[no-untyped-def]
    with factory() as s:
        s.execute(text("INSERT INTO precio_competidor (presentacion_id, competidor, nombre_en_pagina, precio_cop, "
                       "confianza) VALUES (:p, :c, :n, :v, :k)"),
                  {"p": pres, "c": nombre, "n": f"Producto en {nombre}", "v": precio, "k": confianza})
        s.commit()


def test_alerta_al_fijar_un_precio_por_encima_de_la_competencia(client, factory, datos: Datos):
    competidor(factory, datos.acetaminofen, "farmademo-express", 4200)
    competidor(factory, datos.acetaminofen, "botica-simulada", 3500)
    competidor(factory, datos.acetaminofen, "tienda-dudosa", 1000, confianza="baja")  # se ignora
    r = fijar(client, datos.admin, datos.acetaminofen, 5000)
    assert r.status_code == 200, r.text
    c = r.json()["competencia"]
    assert (c["competidor"], c["precio_cop"], c["alerta"]) == ("botica-simulada", 3500, True)
    assert c["diferencia_pct"] == pytest.approx(42.9)
    with factory() as s:
        evento = s.scalar(select(OperacionAuditoria).where(OperacionAuditoria.operacion == "PRECIO_VENTA_FIJADO"))
    assert evento is not None and evento.detalle["alerta_competencia"] is True


def test_sin_alerta_dentro_del_umbral(client, factory, datos: Datos):
    competidor(factory, datos.acetaminofen, "botica-simulada", 3500)
    for precio, alerta in ((3500, False), (3850, False), (3851, True), (3000, False)):
        c = fijar(client, datos.admin, datos.acetaminofen, precio).json()["competencia"]
        assert c["alerta"] is alerta, precio


def test_sin_datos_de_competencia_no_hay_comparacion(client, factory, datos: Datos):
    competidor(factory, datos.acetaminofen, "tienda-dudosa", 100, confianza="baja")
    r = fijar(client, datos.admin, datos.acetaminofen, 5000)
    assert r.status_code == 200 and r.json()["competencia"] is None


def test_los_empleados_ven_la_alerta_en_la_consulta(client, factory, datos: Datos):
    competidor(factory, datos.ibuprofeno, "farmademo-express", 5400)
    fijar(client, datos.admin, datos.ibuprofeno, 8000)
    fijar(client, datos.admin, datos.acetaminofen, 12500)
    for actor in (datos.admin, datos.op_norte):
        por_id = {p["presentacion_id"]: p for p in client.get("/precios", headers=h(actor)).json()}
        assert por_id[datos.ibuprofeno]["competencia"]["alerta"] is True
        assert por_id[datos.acetaminofen]["competencia"] is None


def test_la_base_valida_los_precios_de_competidores(factory, datos: Datos):
    for precio, confianza in ((0, "alta"), (100, "segura")):
        with factory() as s, pytest.raises(IntegrityError):
            s.execute(text("INSERT INTO precio_competidor (presentacion_id, competidor, nombre_en_pagina, "
                           "precio_cop, confianza) VALUES (:p, 'x', 'x', :v, :k)"),
                      {"p": datos.acetaminofen, "v": precio, "k": confianza})
            s.commit()
