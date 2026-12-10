"""Fase 3, C1: lecturas administrativas restringidas por sede.

Inventario detallado, movimientos y sugerencia FEFO: el administrador consulta
todas las sedes; el operador solo la suya. La autorización se evalúa ANTES de
comprobar que la sede exista. La disponibilidad comercial (RF5) sigue visible
entre las tres sedes.
"""

import pytest

from app.services import consultas, inventario
from app.services.errores import PermisoDenegado
from tests.conftest import Datos, cabeceras, crear_existencia, dias

SEDE_INEXISTENTE = 999_999


def _rutas(sede_id: int, datos: Datos) -> list[tuple[str, dict]]:
    return [
        (f"/sedes/{sede_id}/inventario", {}),
        (f"/sedes/{sede_id}/movimientos", {}),
        (f"/sedes/{sede_id}/sugerencia-fefo", {"presentacion_id": datos.acetaminofen, "cantidad": 1}),
    ]


def _sedes(datos: Datos) -> list[int]:
    return [datos.centro, datos.norte, datos.sur]


def _operadores(datos: Datos):
    return [(datos.op_centro, datos.centro), (datos.op_norte, datos.norte), (datos.op_sur, datos.sur)]


def test_operador_consulta_su_propia_sede(client, datos: Datos, factory, reloj):
    crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                     fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=5)
    for operador, sede_id in _operadores(datos):
        for ruta, params in _rutas(sede_id, datos):
            r = client.get(ruta, headers=cabeceras(operador), params=params)
            assert r.status_code == 200, (operador.uid, ruta, r.text)
    filas = client.get(f"/sedes/{datos.centro}/inventario", headers=cabeceras(datos.op_centro)).json()
    assert [f["numero_lote"] for f in filas] == ["L1"]


def test_operador_no_consulta_otra_sede(client, datos: Datos, factory, reloj):
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                     fabricante_id=datos.fab_alfa, numero="SECRETO-N", vence=dias(reloj, 90), fisica=5)
    for operador, propia in _operadores(datos):
        for sede_id in _sedes(datos):
            if sede_id == propia:
                continue
            for ruta, params in _rutas(sede_id, datos):
                r = client.get(ruta, headers=cabeceras(operador), params=params)
                assert r.status_code == 403, (operador.uid, ruta, r.text)
                cuerpo = r.json()
                assert cuerpo["codigo"] == "PERMISO_DENEGADO"
                # La respuesta no revela datos de la otra sede.
                assert cuerpo["detalle"] == {}
                assert "SECRETO-N" not in r.text


def test_administrador_consulta_las_tres_sedes(client, datos: Datos, factory, reloj):
    for sede_id in _sedes(datos):
        crear_existencia(factory, sede_id=sede_id, presentacion_id=datos.acetaminofen,
                         fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=5)
    for sede_id in _sedes(datos):
        for ruta, params in _rutas(sede_id, datos):
            r = client.get(ruta, headers=cabeceras(datos.admin), params=params)
            assert r.status_code == 200, (ruta, r.text)
        filas = client.get(f"/sedes/{sede_id}/inventario", headers=cabeceras(datos.admin)).json()
        assert {f["sede_id"] for f in filas} == {sede_id}


def test_operador_y_sede_inexistente_responde_403_no_404(client, datos: Datos):
    """La autorización precede a la comprobación de existencia: el operador no
    distingue sedes ajenas existentes de inexistentes."""
    for ruta, params in _rutas(SEDE_INEXISTENTE, datos):
        r = client.get(ruta, headers=cabeceras(datos.op_centro), params=params)
        assert r.status_code == 403, (ruta, r.text)
        assert r.json()["codigo"] == "PERMISO_DENEGADO"


def test_administrador_y_sede_inexistente_responde_404(client, datos: Datos):
    for ruta, params in _rutas(SEDE_INEXISTENTE, datos):
        r = client.get(ruta, headers=cabeceras(datos.admin), params=params)
        assert r.status_code == 404, (ruta, r.text)


def test_sin_identidad_responde_401(client, datos: Datos):
    for ruta, params in _rutas(datos.centro, datos):
        assert client.get(ruta, params=params).status_code == 401


def test_disponibilidad_comercial_sigue_visible_entre_sedes(client, datos: Datos, factory, reloj):
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                     fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=7)
    for actor in (datos.op_centro, datos.op_norte, datos.op_sur, datos.admin):
        r = client.get("/disponibilidad", headers=cabeceras(actor), params={"presentacion_id": datos.acetaminofen})
        assert r.status_code == 200, (actor.uid, r.text)
        por_sede = {s["sede_id"]: s["disponible_para_venta"] for s in r.json()["sedes"]}
        assert por_sede == {datos.centro: 0, datos.norte: 7, datos.sur: 0}


def test_regla_aplicada_en_los_servicios(factory, datos: Datos, reloj):
    """La restricción también vale fuera de la capa HTTP."""
    with factory() as session:
        with pytest.raises(PermisoDenegado):
            consultas.inventario_sede(session, datos.op_centro, reloj, datos.norte)
        with pytest.raises(PermisoDenegado):
            consultas.sugerencia_fefo(session, datos.op_centro, reloj, datos.norte, datos.acetaminofen, 1)
        with pytest.raises(PermisoDenegado):
            inventario.listar_movimientos(session, datos.op_centro, datos.norte)
        assert consultas.inventario_sede(session, datos.op_centro, reloj, datos.centro) == []
        assert inventario.listar_movimientos(session, datos.admin, datos.norte) == []
