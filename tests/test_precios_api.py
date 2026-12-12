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
