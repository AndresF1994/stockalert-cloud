"""Fase 5, F5-5: alertas y umbrales en el frontend.

- API real de pruebas como la usa el navegador: umbral solo del administrador
  (PN-02.P1 aprobado para umbrales), alerta de stock mínimo abierta y cerrada por
  el backend, filtros, lectura por sede (C1) y CSRF.
- Node: resumen del detalle registrado y validación de UmbralFijar.
- Sin acciones inventadas: la vista no ofrece cierre manual ni otros canales (PN-10).
"""

import re
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest

from app.api.seguridad_http import DIRECTORIO_ESTATICOS
from tests.conftest import Datos, crear_existencia
from tests.sesiones_ayuda import abrir_sesion
from tests.test_autenticacion_bearer import PROYECTO, _entorno_limpio, settings_ip  # noqa: F401
from tests.test_frontend_reservas import cliente  # noqa: F401

JS = DIRECTORIO_ESTATICOS / "js"


def test_umbral_y_alertas_como_el_navegador(cliente, datos: Datos, factory):  # noqa: F811
    crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="F55-A", vence=date(2031, 12, 31), fisica=5)
    admin, centro = abrir_sesion(cliente, "t.admin"), abrir_sesion(cliente, "t.op.centro")
    ruta = f"/sedes/{datos.centro}/umbrales/{datos.acetaminofen}"
    # Solo el administrador fija umbrales; sin CSRF, rechazado.
    r = cliente.put(ruta, json={"cantidad_minima": 10}, headers=centro)
    assert r.status_code == 403
    sin_csrf = {k: v for k, v in admin.items() if k.lower() != "x-csrf-token"}
    assert cliente.put(ruta, json={"cantidad_minima": 10}, headers=sin_csrf).status_code == 403
    assert cliente.put(ruta, json={"cantidad_minima": "10"}, headers=admin).status_code == 422   # estricto
    r = cliente.put(ruta, json={"cantidad_minima": 10}, headers=admin)
    assert r.status_code == 200 and (r.json()["disponible"], r.json()["alerta"]) == (5, "ABIERTA")
    # El operador de la sede lee alertas y umbrales; filtros del servidor.
    alertas = cliente.get(f"/sedes/{datos.centro}/alertas?estado=ABIERTA&tipo=STOCK_MINIMO", headers=centro).json()
    assert len(alertas) == 1 and alertas[0]["detalle"] == {"disponible": 5, "minimo": 10}
    assert cliente.get(f"/sedes/{datos.centro}/alertas?tipo=VENCIMIENTO", headers=centro).json() == []
    assert [u["cantidad_minima"] for u in cliente.get(f"/sedes/{datos.centro}/umbrales", headers=centro).json()] == [10]
    # Otra sede: 403 (C1).
    assert cliente.get(f"/sedes/{datos.norte}/alertas", headers=centro).status_code == 403
    assert cliente.get(f"/sedes/{datos.norte}/umbrales", headers=centro).status_code == 403
    # Bajar el umbral cierra la alerta en la misma transacción; repetirlo no cambia nada.
    assert cliente.put(ruta, json={"cantidad_minima": 2}, headers=admin).json()["alerta"] == "CERRADA"
    assert cliente.put(ruta, json={"cantidad_minima": 2}, headers=admin).json()["alerta"] == "SIN_CAMBIO"
    cerradas = cliente.get(f"/sedes/{datos.centro}/alertas?estado=CERRADA", headers=centro).json()
    assert len(cerradas) == 1 and cerradas[0]["cerrada_en"] is not None


def test_la_vista_no_inventa_acciones_sobre_alertas():
    codigo = (JS / "vistas" / "alertas.js").read_text(encoding="utf-8")
    llamadas = re.findall(r"api\.(get|post|put|patch|delete)\(", codigo)
    assert sorted(set(llamadas)) == ["get", "put"] and codigo.count("api.put(") == 1
    assert "correo" not in codigo.lower() and "notification" not in codigo.lower()


PRUEBAS_NODE = r"""
import { test } from "node:test";
import assert from "node:assert/strict";
import { construirUmbral, resumenAlerta } from "./js/alertas-datos.js";

test("resumen del detalle registrado por el backend", () => {
  assert.equal(resumenAlerta({ tipo: "STOCK_MINIMO", detalle: { disponible: 5, minimo: 10 } }),
    "Disponible para venta 5 ≤ mínimo 10");
  assert.match(resumenAlerta({ tipo: "VENCIMIENTO", detalle: { fecha_vencimiento: "2030-01-31", dias_restantes: 12,
    cantidad_fisica: 4 } }), /2030-01-31 \(12 días restantes\); 4 unidades/);
  assert.match(resumenAlerta({ tipo: "VENCIMIENTO", detalle: { dias_restantes: -1 } }), /vencido/);
  assert.match(resumenAlerta({ tipo: "STOCK_MINIMO", detalle: {} }), /\?/);
});

test("UmbralFijar: entero de 0 a 1.000.000", () => {
  assert.deepEqual(construirUmbral(" 0 "), { cantidad_minima: 0 });
  assert.deepEqual(construirUmbral("25"), { cantidad_minima: 25 });
  for (const malo of ["-1", "1.5", "", "1000001", "abc"]) assert.throws(() => construirUmbral(malo), /entero/);
});
"""


def test_logica_de_alertas_con_node(tmp_path: Path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js no está disponible")
    shutil.copytree(JS, tmp_path / "js")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "alertas.test.mjs").write_text(PRUEBAS_NODE, encoding="utf-8")
    r = subprocess.run([node, "--test", "--test-reporter=tap", "alertas.test.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=120, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"# pass 2\b", r.stdout) and re.search(r"# fail 0\b", r.stdout), r.stdout
