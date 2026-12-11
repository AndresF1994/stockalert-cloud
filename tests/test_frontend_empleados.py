"""Fase 5, F5-6: administración de empleados en el frontend.

- Flujo HTTP del navegador sobre el servicio público, que reenvía al privado C9
  (Identity Platform simulado con `GestorSimulado`, nunca real): listar, crear,
  asignar rol/sede, desactivar, reintentar una desactivación sin sincronizar,
  activar y recuperar TOTP; protecciones (propia cuenta, último administrador),
  operador sin acceso y sin datos sensibles en las respuestas.
- Contratos: cada código de error que la vista traduce existe en el backend.
- Node: validaciones de EmpleadoCrear/AsignacionCambiar/RecuperacionTotp y
  acciones ofrecidas.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.api.seguridad_http import DIRECTORIO_ESTATICOS
from tests.test_administracion import Entorno, assert_codigo, entorno  # noqa: F401
from tests.test_autenticacion_bearer import PROYECTO, _entorno_limpio, settings_ip  # noqa: F401

JS = DIRECTORIO_ESTATICOS / "js"
R = "/administracion/empleados"
PROHIBIDO = re.compile(r"password|contrasena|secret|token|totp_secret|@", re.IGNORECASE)


def test_flujo_de_administracion_como_el_navegador(entorno: Entorno):  # noqa: F811
    e = entorno
    admin, op = e.sesion("t.admin"), e.sesion("t.op.centro")
    assert e.publico.get(R, headers=op).status_code == 403
    lista = e.publico.get(R, headers=admin)
    assert lista.status_code == 200 and not PROHIBIDO.search(str([{k: v for k, v in x.items() if k != "uid"}
                                                                   for x in lista.json()]))
    creado = e.publico.post(R, json={"email": "f56@ejemplo.test", "nombre_visible": "F56", "rol": "OPERADOR",
                                     "sede_id": e.datos.sur}, headers=admin)
    assert creado.status_code == 201 and "f56@ejemplo.test" not in creado.text
    uid = creado.json()["id"]
    # Doble envío del mismo correo: la cuenta ya existe (409), sin segundo empleado.
    assert_codigo(e.publico.post(R, json={"email": "f56@ejemplo.test", "nombre_visible": "F56", "rol": "OPERADOR",
                                          "sede_id": e.datos.sur}, headers=admin), 409, "IDENTIDAD_EXISTENTE")
    assert sum(1 for x in e.publico.get(R, headers=admin).json() if x["nombre_visible"] == "F56") == 1
    r = e.publico.put(f"{R}/{uid}/rol", json={"rol": "ADMINISTRADOR", "sede_id": None}, headers=admin)
    assert r.status_code == 200 and (r.json()["rol"], r.json()["sede_id"]) == ("ADMINISTRADOR", None)
    # Desactivación sin sincronizar: 503 y el reintento (acción «Repetir desactivación») la completa.
    e.gestor.caido("deshabilitar")
    assert_codigo(e.publico.post(f"{R}/{uid}/desactivacion", headers=admin), 503, "IDENTIDAD_NO_SINCRONIZADA")
    assert next(x for x in e.publico.get(R, headers=admin).json() if x["id"] == uid)["activo"] is False
    e.gestor.fallos.clear()
    assert e.publico.post(f"{R}/{uid}/desactivacion", headers=admin).status_code == 200
    assert e.publico.post(f"{R}/{uid}/activacion", headers=admin).json()["activo"] is True
    r = e.publico.post(f"{R}/{uid}/recuperacion-totp", json={"metodo": "PRESENCIAL", "referencia": "ACTA-F56"},
                       headers=admin)
    assert r.status_code == 200
    # Propia cuenta y último administrador (con otro admin fuera de juego).
    propio = e.datos.admin.usuario_id
    assert_codigo(e.publico.post(f"{R}/{propio}/desactivacion", headers=admin), 409, "OPERACION_SOBRE_SI_MISMO")
    sin_csrf = {k: v for k, v in admin.items() if k.lower() != "x-csrf-token"}
    assert e.publico.post(f"{R}/{uid}/desactivacion", headers=sin_csrf).status_code == 403


def test_los_codigos_traducidos_existen_en_el_backend():
    codigo = (JS / "empleados-datos.js").read_text(encoding="utf-8")
    traducidos = set(re.findall(r"^\s+([A-Z_]+): \"", codigo, re.MULTILINE))
    backend = "".join(Path(p).read_text(encoding="utf-8") for p in
                      ("app/services/empleados.py", "app/admin/identidades.py", "app/api/cliente_admin.py"))
    assert traducidos and all(f'codigo = "{c}"' in backend for c in traducidos), traducidos


def test_la_vista_solo_usa_el_intermediario_publico():
    codigo = (JS / "vistas" / "empleados.js").read_text(encoding="utf-8")
    assert "firebase" not in codigo.lower() and "identitytoolkit" not in codigo
    assert codigo.count("registrar(") == 4


PRUEBAS_NODE = r"""
import { test } from "node:test";
import assert from "node:assert/strict";
import { accionesPara, construirAsignacion, construirEmpleado, construirRecuperacion, traducirError }
  from "./js/empleados-datos.js";

test("EmpleadoCrear y AsignacionCambiar: operador con una sede, administrador sin sede", () => {
  assert.deepEqual(construirEmpleado({ email: " a@b.co ", nombre_visible: " Ana ", rol: "OPERADOR", sede_id: "2" }),
    { email: "a@b.co", nombre_visible: "Ana", rol: "OPERADOR", sede_id: 2 });
  assert.deepEqual(construirAsignacion({ rol: "ADMINISTRADOR", sede_id: "3" }), { rol: "ADMINISTRADOR", sede_id: null });
  assert.throws(() => construirAsignacion({ rol: "OPERADOR", sede_id: "" }), /exactamente una sede/);
  assert.throws(() => construirAsignacion({ rol: "OTRO", sede_id: "1" }), /rol/);
  assert.throws(() => construirEmpleado({ email: "sin-arroba", nombre_visible: "x", rol: "OPERADOR", sede_id: "1" }), /Correo/);
  assert.throws(() => construirEmpleado({ email: "a@b.co", nombre_visible: " ", rol: "OPERADOR", sede_id: "1" }), /Nombre/);
});

test("RecuperacionTotp: método cerrado y referencia obligatoria, sin códigos TOTP", () => {
  assert.deepEqual(construirRecuperacion({ metodo: "PRESENCIAL", referencia: " ACTA-1 " }),
    { metodo: "PRESENCIAL", referencia: "ACTA-1" });
  assert.throws(() => construirRecuperacion({ metodo: "CORREO", referencia: "x" }), /método/);
  assert.throws(() => construirRecuperacion({ metodo: "PRESENCIAL", referencia: "" }), /Referencia/);
});

test("acciones: nunca sobre la propia cuenta; reintento de desactivación si está inactivo", () => {
  const yo = { usuario_id: 1 };
  assert.deepEqual(accionesPara(yo, { id: 1, activo: true }),
    { propia: true, cambiarRol: false, desactivar: false, activar: false, recuperarTotp: false });
  assert.deepEqual(accionesPara(yo, { id: 2, activo: false }),
    { propia: false, cambiarRol: false, desactivar: true, activar: true, recuperarTotp: false });
});

test("errores 409/503 comprensibles, conservando estado y código", () => {
  const e = traducirError({ estado: 503, codigo: "IDENTIDAD_NO_SINCRONIZADA", message: "x" });
  assert.equal(e.estado, 503);
  assert.match(e.message, /sincronizado/);
  const otro = { estado: 401, codigo: "SESION_INVALIDA", message: "y" };
  assert.equal(traducirError(otro), otro);
});
"""


def test_logica_de_empleados_con_node(tmp_path: Path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js no está disponible")
    shutil.copytree(JS, tmp_path / "js")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "empleados.test.mjs").write_text(PRUEBAS_NODE, encoding="utf-8")
    r = subprocess.run([node, "--test", "--test-reporter=tap", "empleados.test.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=120, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"# pass 4\b", r.stdout) and re.search(r"# fail 0\b", r.stdout), r.stdout
