"""Precios de venta en el frontend (precio único por presentación para la cadena).

- API real de pruebas como la usa el navegador: solo el administrador fija
  precios (con CSRF), todos los empleados los consultan, validación estricta.
- Node: validación de PrecioFijar y formato en pesos.
- La vista solo consulta y fija precios: sin borrado ni otras acciones.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.api.seguridad_http import DIRECTORIO_ESTATICOS
from tests.conftest import Datos
from tests.sesiones_ayuda import abrir_sesion
from tests.test_autenticacion_bearer import PROYECTO, _entorno_limpio, settings_ip  # noqa: F401
from tests.test_frontend_reservas import cliente  # noqa: F401

JS = DIRECTORIO_ESTATICOS / "js"


def test_precios_como_el_navegador(cliente, datos: Datos):  # noqa: F811
    admin, centro = abrir_sesion(cliente, "t.admin"), abrir_sesion(cliente, "t.op.centro")
    ruta = f"/precios/{datos.acetaminofen}"
    # Solo el administrador fija precios; sin CSRF, rechazado; validación estricta.
    assert cliente.put(ruta, json={"precio_cop": 12500}, headers=centro).status_code == 403
    sin_csrf = {k: v for k, v in admin.items() if k.lower() != "x-csrf-token"}
    assert cliente.put(ruta, json={"precio_cop": 12500}, headers=sin_csrf).status_code == 403
    assert cliente.put(ruta, json={"precio_cop": "12500"}, headers=admin).status_code == 422
    r = cliente.put(ruta, json={"precio_cop": 12500}, headers=admin)
    assert r.status_code == 200 and r.json()["precio_cop"] == 12500
    # El operador consulta el mismo precio (único para la cadena).
    precios = cliente.get("/precios", headers=centro).json()
    assert [(p["presentacion_id"], p["precio_cop"]) for p in precios] == [(datos.acetaminofen, 12500)]


def test_la_vista_solo_consulta_y_fija_precios():
    codigo = (JS / "vistas" / "precios.js").read_text(encoding="utf-8")
    llamadas = re.findall(r"api\.(get|post|put|patch|delete)\(", codigo)
    assert sorted(set(llamadas)) == ["get", "put"] and codigo.count("api.put(") == 1


PRUEBAS_NODE = r"""
import { test } from "node:test";
import assert from "node:assert/strict";
import { construirPrecio, formatearDiferencia, formatearPrecio, mensajePrecioGuardado, textoCompetencia }
  from "./js/precios-datos.js";

test("PrecioFijar: entero de 1 a 100.000.000", () => {
  assert.deepEqual(construirPrecio(" 12500 "), { precio_cop: 12500 });
  assert.deepEqual(construirPrecio("1"), { precio_cop: 1 });
  for (const malo of ["0", "-1", "12.500", "1,5", "", "100000001", "abc"]) {
    assert.throws(() => construirPrecio(malo), /entero/);
  }
});

test("formato en pesos sin decimales", () => {
  assert.match(formatearPrecio(12500), /12\.500/);
  assert.equal(formatearPrecio(undefined), "—");
  assert.equal(formatearPrecio(1.5), "—");
});

test("comparación con la competencia y mensaje de alerta", () => {
  const c = { competidor: "botica-simulada", precio_cop: 3500, diferencia_pct: 42.9, alerta: true };
  assert.equal(formatearDiferencia(c), "+42,9 %");
  assert.equal(formatearDiferencia({ ...c, diferencia_pct: -3 }), "−3 %");
  assert.equal(formatearDiferencia(null), "—");
  assert.match(textoCompetencia(c), /3\.500 \(botica-simulada\)/);
  assert.equal(textoCompetencia(null), "Sin datos");
  assert.match(mensajePrecioGuardado({ precio_cop: 5000, competencia: c }), /ALERTA.*\+42,9 %.*botica-simulada/);
  assert.match(mensajePrecioGuardado({ precio_cop: 3500, competencia: { ...c, diferencia_pct: 0, alerta: false } }),
    /Sin alerta/);
  assert.match(mensajePrecioGuardado({ precio_cop: 3500, competencia: null }), /Aún no hay precios/);
});
"""


def test_logica_de_precios_con_node(tmp_path: Path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js no está disponible")
    shutil.copytree(JS, tmp_path / "js")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "precios.test.mjs").write_text(PRUEBAS_NODE, encoding="utf-8")
    r = subprocess.run([node, "--test", "--test-reporter=tap", "precios.test.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=120, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"# pass 3\b", r.stdout) and re.search(r"# fail 0\b", r.stdout), r.stdout
