"""Consulta administrativa de inventario y disponibilidad comercial (regresión)."""

import uuid

import pytest
from sqlalchemy import update

from app.models import Presentacion
from app.schemas.inventario import LineaSalida, SalidaCrear
from app.services import inventario
from app.services.errores import ReglaNegocio
from tests.ayudas_reservas import ejecutar, reservar
from tests.conftest import Datos, cabeceras, crear_existencia, dias


def _inventario(client, actor, sede_id, **params):
    r = client.get(f"/sedes/{sede_id}/inventario", headers=cabeceras(actor), params=params)
    assert r.status_code == 200, r.text
    return {f["numero_lote"]: f for f in r.json()}


def _desactivar(factory, presentacion_id):
    with factory() as s, s.begin():
        s.execute(update(Presentacion).where(Presentacion.id == presentacion_id).values(activa=False))


# ------------------------------------------------- corrección 1: agotados por defecto


def test_inventario_incluye_agotados_por_defecto_y_permite_ocultarlos(client, factory, datos: Datos, reloj):
    crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="CON", vence=dias(reloj, 90), fisica=4)
    crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="AGOTADO", vence=dias(reloj, 90), fisica=0)
    por_defecto = _inventario(client, datos.op_centro, datos.centro)
    assert set(por_defecto) == {"CON", "AGOTADO"}
    assert por_defecto["AGOTADO"]["cantidad_fisica"] == 0
    assert por_defecto["AGOTADO"]["disponible_para_venta"] == 0
    assert set(_inventario(client, datos.op_centro, datos.centro, incluir_agotados=True)) == {"CON", "AGOTADO"}
    assert set(_inventario(client, datos.op_centro, datos.centro, incluir_agotados=False)) == {"CON"}


def test_agotado_tras_salida_total_sigue_visible(client, factory, datos: Datos, reloj):
    lote_id, _ = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                  fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=3)
    r = client.post(f"/sedes/{datos.centro}/salidas", headers=cabeceras(datos.op_centro, uuid.uuid4().hex),
                    json={"lineas": [{"lote_id": lote_id, "cantidad": 3}]})
    assert r.status_code == 201
    assert _inventario(client, datos.op_centro, datos.centro)["L1"]["cantidad_fisica"] == 0


def test_openapi_documenta_incluir_agotados(client):
    operacion = client.get("/openapi.json").json()["paths"]["/sedes/{sede_id}/inventario"]["get"]
    parametro = next(p for p in operacion["parameters"] if p["name"] == "incluir_agotados")
    assert parametro["schema"]["default"] is True
    assert "agotadas" in parametro["description"]


# ------------------------------------------------- corrección 2: presentaciones inactivas


def test_presentacion_inactiva_conserva_cantidades_y_no_es_vendible(client, factory, settings, datos: Datos, reloj):
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="L1", vence=dias(reloj, 90), fisica=10)
    reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 3)
    antes = _inventario(client, datos.op_norte, datos.norte)["L1"]
    assert antes["disponible_para_venta"] == 7 and antes["presentacion_activa"] is True

    _desactivar(factory, datos.acetaminofen)

    fila = _inventario(client, datos.op_norte, datos.norte)["L1"]  # no se oculta
    assert (fila["cantidad_fisica"], fila["cantidad_reservada"], fila["cantidad_disponible"]) == (10, 3, 7)
    assert fila["disponible_para_venta"] == 0
    assert fila["presentacion_activa"] is False and fila["estado"] == "VIGENTE"

    disp = client.get("/disponibilidad", headers=cabeceras(datos.op_sur),
                      params={"presentacion_id": datos.acetaminofen}).json()
    norte = next(s for s in disp["sedes"] if s["sede_id"] == datos.norte)
    assert (norte["cantidad_fisica"], norte["cantidad_reservada"], norte["disponible_para_venta"]) == (10, 3, 0)
    assert disp["operable"] is False and "inactiva" in disp["nota"]

    fefo = client.get(f"/sedes/{datos.norte}/sugerencia-fefo", headers=cabeceras(datos.op_norte),
                      params={"presentacion_id": datos.acetaminofen, "cantidad": 2}).json()
    assert fefo["lotes"] == [] and fefo["cantidad_cubierta"] == 0


def test_presentacion_inactiva_bloquea_salidas_reservas_y_entradas(client, factory, settings, datos: Datos, reloj):
    lote_id, _ = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                  fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=10)
    _desactivar(factory, datos.acetaminofen)
    salida = SalidaCrear(lineas=[LineaSalida(lote_id=lote_id, cantidad=1)])
    with pytest.raises(ReglaNegocio, match="no está activa"):
        ejecutar(factory, settings, lambda s, r: inventario.registrar_salida(s, datos.op_norte, r, datos.norte, salida))
    with pytest.raises(ReglaNegocio, match="no está activa"):
        reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 1)
    r = client.post(f"/sedes/{datos.norte}/entradas", headers=cabeceras(datos.op_norte, uuid.uuid4().hex),
                    json={"lineas": [{"presentacion_id": datos.acetaminofen, "fabricante_id": datos.fab_alfa,
                                      "numero_lote": "L2", "fecha_vencimiento": dias(reloj, 90).isoformat(),
                                      "cantidad": 1}]})
    assert r.status_code == 422


# ------------------------------------------------- reglas previas sin cambios


def test_vendible_sigue_excluyendo_vencidos_bloqueados_reservados_y_control_especial(client, factory, settings,
                                                                                     datos: Datos, reloj):
    comun = dict(sede_id=datos.norte, fabricante_id=datos.fab_alfa)
    crear_existencia(factory, presentacion_id=datos.acetaminofen, numero="VIG", vence=dias(reloj, 90), fisica=10, **comun)
    crear_existencia(factory, presentacion_id=datos.acetaminofen, numero="VEN", vence=dias(reloj, -1), fisica=4, **comun)
    crear_existencia(factory, presentacion_id=datos.acetaminofen, numero="BLO", vence=dias(reloj, 120), fisica=5,
                     bloqueada=True, **comun)
    crear_existencia(factory, presentacion_id=datos.clonazepam, numero="CLZ", vence=dias(reloj, 90), fisica=6, **comun)
    reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 2)

    filas = _inventario(client, datos.op_norte, datos.norte)
    assert {k: v["disponible_para_venta"] for k, v in filas.items()} == {"VIG": 8, "VEN": 0, "BLO": 0, "CLZ": 0}
    assert {k: v["estado"] for k, v in filas.items()} == {"VIG": "VIGENTE", "VEN": "VENCIDO", "BLO": "BLOQUEADO",
                                                          "CLZ": "VIGENTE"}
    disp = client.get("/disponibilidad", headers=cabeceras(datos.op_norte),
                      params={"presentacion_id": datos.acetaminofen}).json()
    norte = next(s for s in disp["sedes"] if s["sede_id"] == datos.norte)
    assert (norte["cantidad_fisica"], norte["cantidad_reservada"], norte["disponible_para_venta"],
            norte["unidades_vencidas"], norte["unidades_bloqueadas"]) == (19, 2, 8, 4, 5)
    assert disp["operable"] is True and disp["nota"] is None
