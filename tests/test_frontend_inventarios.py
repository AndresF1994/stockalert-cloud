"""Fase 5, F5-3: catálogo, inventario y movimientos en el frontend.

- Node (`node --test`, datos simulados): claves de idempotencia, validación de
  los cuerpos de EntradaCrear/SalidaCrear/AjusteCrear/BloqueoCrear y navegación.
- Contratos: cada llamada del frontend corresponde a una operación real del
  OpenAPI (sin endpoints inventados) y los motivos de ajuste coinciden con la
  tabla `motivo_ajuste`.
- API real de pruebas, como la usa el navegador (cookie de sesión, CSRF e
  Idempotency-Key): sin movimientos duplicados, cantidades coherentes, FEFO,
  roles y permisos sin cambios.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api.deps import CABECERA_CSRF
from app.api.seguridad_http import DIRECTORIO_ESTATICOS
from tests.conftest import Datos
from tests.sesiones_ayuda import URL_BASE, abrir_sesion
from tests.test_autenticacion_bearer import PROYECTO, _entorno_limpio, settings_ip  # noqa: F401
from tests.test_frontend_autenticacion import crear_cliente

JS = DIRECTORIO_ESTATICOS / "js"
VENCE = "2030-06-30"


@pytest.fixture
def cliente(settings, engine, datos: Datos):
    app = crear_cliente(settings, datos)
    with TestClient(app, base_url=URL_BASE) as c:
        yield c
    app.state.engine.dispose()


# ----------------------------------------------------------------- Node: lógica del navegador

PRUEBAS_NODE = r"""
import { test } from "node:test";
import assert from "node:assert/strict";
import { registrar } from "./js/escritura.js";
import { crearOperacionIdempotente } from "./js/idempotencia.js";
import { construirAjuste, construirBloqueo, construirEntrada, construirSalida, MOTIVOS_AJUSTE }
  from "./js/movimientos-datos.js";

function generador() {
  let n = 0;
  return () => `clave-prueba-${(n += 1)}`;
}

test("idempotencia: reintento idéntico reutiliza la clave; tras el éxito, clave nueva", async () => {
  const op = crearOperacionIdempotente(generador());
  const usadas = [];
  const falla = async (clave) => { usadas.push(clave); throw new Error("red"); };
  const ok = async (clave) => { usadas.push(clave); return { id: 1 }; };
  await assert.rejects(op.ejecutar("/sedes/1/entradas", { a: 1 }, falla));
  await assert.rejects(op.ejecutar("/sedes/1/entradas", { a: 1 }, falla));
  await op.ejecutar("/sedes/1/entradas", { a: 1 }, ok);
  await op.ejecutar("/sedes/1/entradas", { a: 1 }, ok);
  assert.deepEqual(usadas, ["clave-prueba-1", "clave-prueba-1", "clave-prueba-1", "clave-prueba-2"]);
});

test("idempotencia: si la petición cambia, es otra operación", async () => {
  const op = crearOperacionIdempotente(generador());
  const usadas = [];
  const falla = async (clave) => { usadas.push(clave); throw new Error("400"); };
  await assert.rejects(op.ejecutar("/sedes/1/salidas", { c: 1 }, falla));
  await assert.rejects(op.ejecutar("/sedes/1/salidas", { c: 2 }, falla));
  await assert.rejects(op.ejecutar("/sedes/2/salidas", { c: 2 }, falla));
  assert.deepEqual(usadas, ["clave-prueba-1", "clave-prueba-2", "clave-prueba-3"]);
});

test("idempotencia: no admite un segundo envío mientras hay uno en curso", async () => {
  const op = crearOperacionIdempotente(generador());
  let liberar;
  const lento = () => new Promise((r) => { liberar = r; });
  const primero = op.ejecutar("/x", {}, lento);
  assert.equal(op.enCurso, true);
  await assert.rejects(op.ejecutar("/x", {}, async () => 1), { codigo: "ENVIO_EN_CURSO" });
  liberar("ok");
  assert.equal(await primero, "ok");
  assert.equal(op.enCurso, false);
});

test("idempotencia: la clave por defecto cumple el rango de la API (8 a 100 caracteres)", async () => {
  const op = crearOperacionIdempotente();
  let clave;
  await op.ejecutar("/x", {}, async (c) => { clave = c; });
  assert.ok(clave.length >= 8 && clave.length <= 100, clave);
});

test("entrada: valida formato y lotes repetidos como EntradaCrear", () => {
  const linea = { presentacion_id: "3", fabricante_id: "2", numero_lote: " L-1 ", fecha_vencimiento: "2030-06-30", cantidad: "5" };
  assert.deepEqual(construirEntrada([linea], "  "), {
    lineas: [{ presentacion_id: 3, fabricante_id: 2, numero_lote: "L-1", fecha_vencimiento: "2030-06-30", cantidad: 5 }],
    observacion: null,
  });
  assert.throws(() => construirEntrada([linea, { ...linea }]), /repetirse/);
  assert.throws(() => construirEntrada([{ ...linea, cantidad: "0" }]), /cantidad/);
  assert.throws(() => construirEntrada([{ ...linea, cantidad: "2.5" }]), /entero/);
  assert.throws(() => construirEntrada([{ ...linea, fecha_vencimiento: "2030-06" }]), /fecha completa/);
  assert.throws(() => construirEntrada([]), /al menos una línea/);
});

test("salida: lote real, cantidades enteras positivas y sin lotes repetidos", () => {
  assert.deepEqual(construirSalida([{ lote_id: "7", cantidad: "2" }], "venta"),
    { lineas: [{ lote_id: 7, cantidad: 2 }], observacion: "venta" });
  assert.throws(() => construirSalida([{ lote_id: "7", cantidad: "1" }, { lote_id: "7", cantidad: "1" }]), /repetirse/);
  assert.throws(() => construirSalida([{ lote_id: "", cantidad: "1" }]), /lote/);
  assert.throws(() => construirSalida([{ lote_id: "7", cantidad: "-1" }]), /cantidad/);
});

test("ajuste: reglas de formato de AjusteCrear y PN-08", () => {
  const base = { lote_id: "4", cantidad: "-3", motivo_codigo: "DANO_ROTURA", observacion: "", reservas: "12, 15" };
  assert.deepEqual(construirAjuste(base), { lote_id: 4, cantidad: -3, motivo_codigo: "DANO_ROTURA",
    observacion: null, reservas_a_cancelar: [12, 15] });
  assert.throws(() => construirAjuste({ ...base, cantidad: "0" }), /cero/);
  assert.throws(() => construirAjuste({ ...base, cantidad: "3" }), /negativo/);
  assert.throws(() => construirAjuste({ ...base, reservas: "12,12" }), /repetidas/);
  assert.throws(() => construirAjuste({ ...base, motivo_codigo: "INVENTADO" }), /motivo/);
  assert.throws(() => construirAjuste({ ...base, motivo_codigo: "OTRO", reservas: "" }), /observación/);
  assert.equal(construirAjuste({ ...base, motivo_codigo: "OTRO", observacion: "x", reservas: "" }).observacion, "x");
  assert.equal(MOTIVOS_AJUSTE.filter((m) => m.requiereObservacion).map((m) => m.codigo).join(), "OTRO");
});

test("bloqueo: motivo obligatorio", () => {
  assert.deepEqual(construirBloqueo("  sospecha  "), { motivo: "sospecha" });
  assert.throws(() => construirBloqueo(" "), /Motivo/);
});

test("POST exitoso y recarga fallida: se confirma el registro sin repetir la escritura", async () => {
  const op = crearOperacionIdempotente(generador());
  const api = { posts: [], gets: 0, fallosGet: 2,
    async post(ruta, cuerpo, { cabeceras }) { this.posts.push(cabeceras["Idempotency-Key"]); return { id: 41, tipo: "ENTRADA" }; },
    async get() { this.gets += 1; if (this.fallosGet-- > 0) throw new Error("Servicio no disponible"); return []; } };
  const cuerpo = { lineas: [] };
  const resultado = await registrar(
    () => op.ejecutar("/sedes/1/entradas", cuerpo, (clave) => api.post("/sedes/1/entradas", cuerpo, { cabeceras: { "Idempotency-Key": clave } })),
    () => api.get("/sedes/1/movimientos"),
    (m) => `Movimiento #${m.id} registrado.`);
  assert.equal(typeof resultado, "object");
  assert.equal(resultado.mensaje, "Movimiento #41 registrado.");
  assert.match(resultado.errorActualizacion.message, /no disponible/);
  await assert.rejects(resultado.reintentar());   // la recarga vuelve a fallar
  await resultado.reintentar();                    // y luego se recupera
  assert.equal(api.gets, 3);
  assert.deepEqual(api.posts, ["clave-prueba-1"], "una sola escritura");
});

test("POST fallido: se propaga el error, no se recarga y el reintento idéntico reutiliza la clave", async () => {
  const op = crearOperacionIdempotente(generador());
  const claves = [];
  let recargas = 0;
  const escribir = () => op.ejecutar("/sedes/1/salidas", { a: 1 }, async (clave) => { claves.push(clave); throw new Error("red"); });
  await assert.rejects(registrar(escribir, async () => { recargas += 1; }, () => "ok"), /red/);
  await assert.rejects(registrar(escribir, async () => { recargas += 1; }, () => "ok"), /red/);
  assert.equal(recargas, 0);
  assert.deepEqual(claves, ["clave-prueba-1", "clave-prueba-1"]);
});

test("POST y recarga correctos: confirmación simple", async () => {
  assert.equal(await registrar(async () => ({ id: 3 }), async () => {}, (r) => `#${r.id}`), "#3");
});
"""


def test_logica_del_navegador_con_node(tmp_path: Path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js no está disponible: la lógica del navegador no se pudo ejecutar")
    shutil.copytree(JS, tmp_path / "js")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "inventario.test.mjs").write_text(PRUEBAS_NODE, encoding="utf-8")
    r = subprocess.run([node, "--test", "--test-reporter=tap", "inventario.test.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=120, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"# pass 11\b", r.stdout) and re.search(r"# fail 0\b", r.stdout), r.stdout


def test_todas_las_escrituras_separan_registro_y_recarga():
    """Movimientos, catálogo y bloqueo usan `registrar`: un fallo al recargar no
    se presenta como fallo de la escritura ni invita a repetirla."""
    for vista, escrituras in (("movimientos.js", 3), ("catalogo.js", 3), ("inventario.js", 1)):
        codigo = (JS / "vistas" / vista).read_text(encoding="utf-8")
        assert codigo.count("return registrar(") == escrituras, vista
        # Llamadas con ruta literal (no la definición de enviarMovimiento ni su api.post interno).
        llamadas = re.findall(r"api\.post\(\s*[`\"]|enviarMovimiento\(operacion,\s*`", codigo)
        assert len(llamadas) == escrituras, (vista, llamadas)
    assert "No la repitas" in (JS / "componentes.js").read_text(encoding="utf-8")


# ----------------------------------------------------------------- contratos con la API real

LLAMADA = re.compile(r"""api\.(get|post|put|patch|delete)\(\s*[`"]([^`"]+)[`"]""")
MOVIMIENTO = re.compile(r"""enviar(?:Movimiento|Idempotente)\((?:[^,()]|\([^)]*\))*,\s*[`"]([^`"]+)[`"]""")


def plantilla_a_regex(ruta: str) -> str:
    sin_consulta = re.sub(r"\?.*$", "", ruta)
    return re.sub(r"\\\$\\\{[^}]*\\\}", "[^/]+", re.escape(sin_consulta))


def test_el_frontend_solo_usa_endpoints_existentes(cliente):
    """Sin endpoints inventados: cada llamada (método y ruta) existe en el OpenAPI."""
    paths = cliente.get("/openapi.json").json()["paths"]
    operaciones = {(m.upper(), re.sub(r"\{[^}]+\}", "X", r)) for r, ops in paths.items() for m in ops}
    llamadas = []
    for archivo in JS.rglob("*.js"):
        codigo = archivo.read_text(encoding="utf-8")
        llamadas += [(m.upper(), r, archivo.name) for m, r in LLAMADA.findall(codigo)]
        llamadas += [("POST", r, archivo.name) for r in MOVIMIENTO.findall(codigo)]
    assert len(llamadas) >= 20
    for metodo, ruta, archivo in llamadas:
        patron = re.compile(plantilla_a_regex(ruta) + "$")
        assert any(m == metodo and patron.match(r) for m, r in operaciones), (archivo, metodo, ruta)


def test_motivos_de_ajuste_coinciden_con_la_base_de_datos(factory):
    codigo = (JS / "movimientos-datos.js").read_text(encoding="utf-8")
    js = {c: o == "true" for c, o in re.findall(r'codigo: "([A-Z_]+)".*?requiereObservacion: (true|false)', codigo)}
    with factory() as s:
        bd = {c: o for c, o in s.execute(text("SELECT codigo, requiere_observacion FROM motivo_ajuste"))}
    assert js == bd and bd


# ----------------------------------------------------------------- flujo HTTP del navegador


def entrada_cuerpo(datos: Datos, numero: str = "F53-A", cantidad: int = 10) -> dict:
    return {"lineas": [{"presentacion_id": datos.acetaminofen, "fabricante_id": datos.fab_alfa, "numero_lote": numero,
                        "fecha_vencimiento": VENCE, "cantidad": cantidad}], "observacion": None}


def existencia(cliente, sede: int, cab: dict, numero: str) -> dict:
    filas = cliente.get(f"/sedes/{sede}/inventario", headers=cab).json()
    return next(f for f in filas if f["numero_lote"] == numero)


def test_entrada_reintentada_no_duplica_el_movimiento(cliente, datos: Datos):
    op = abrir_sesion(cliente, "t.op.centro")
    ruta = f"/sedes/{datos.centro}/entradas"
    antes = len(cliente.get(f"/sedes/{datos.centro}/movimientos", headers=op).json())
    cab = {**op, "Idempotency-Key": "f5-entrada-0001"}
    r1 = cliente.post(ruta, json=entrada_cuerpo(datos), headers=cab)
    r2 = cliente.post(ruta, json=entrada_cuerpo(datos), headers=cab)
    assert r1.status_code == r2.status_code == 201
    assert r2.headers.get("Idempotent-Replayed") == "true" and r1.json()["id"] == r2.json()["id"]
    assert len(cliente.get(f"/sedes/{datos.centro}/movimientos", headers=op).json()) == antes + 1
    e = existencia(cliente, datos.centro, op, "F53-A")
    assert (e["cantidad_fisica"], e["cantidad_reservada"], e["cantidad_disponible"], e["disponible_para_venta"]) == \
        (10, 0, 10, 10)
    # La misma clave con otra petición se rechaza; sin clave, también.
    r = cliente.post(ruta, json=entrada_cuerpo(datos, cantidad=11), headers=cab)
    assert r.status_code == 422 and r.json()["codigo"] == "IDEMPOTENCIA_INVALIDA"
    assert cliente.post(ruta, json=entrada_cuerpo(datos), headers=op).status_code == 422
    assert existencia(cliente, datos.centro, op, "F53-A")["cantidad_fisica"] == 10


def test_salida_con_sugerencia_fefo_y_ajuste(cliente, datos: Datos):
    op = abrir_sesion(cliente, "t.op.centro")
    base = f"/sedes/{datos.centro}"
    for numero, vence, clave in (("F53-TARDE", "2031-01-31", "f5-e-tarde"), ("F53-PRONTO", "2030-01-31", "f5-e-pronto")):
        cuerpo = {"lineas": [{"presentacion_id": datos.acetaminofen, "fabricante_id": datos.fab_alfa,
                              "numero_lote": numero, "fecha_vencimiento": vence, "cantidad": 5}]}
        assert cliente.post(f"{base}/entradas", json=cuerpo, headers={**op, "Idempotency-Key": clave}).status_code == 201
    s = cliente.get(f"{base}/sugerencia-fefo?presentacion_id={datos.acetaminofen}&cantidad=7", headers=op).json()
    assert [(l["numero_lote"], l["cantidad_sugerida"]) for l in s["lotes"]] == [("F53-PRONTO", 5), ("F53-TARDE", 2)]
    salida = {"lineas": [{"lote_id": l["lote_id"], "cantidad": l["cantidad_sugerida"]} for l in s["lotes"]]}
    r = cliente.post(f"{base}/salidas", json=salida, headers={**op, "Idempotency-Key": "f5-salida-0001"})
    assert r.status_code == 201 and r.json()["tipo"] == "SALIDA"
    assert existencia(cliente, datos.centro, op, "F53-PRONTO")["cantidad_fisica"] == 0
    assert existencia(cliente, datos.centro, op, "F53-TARDE")["cantidad_disponible"] == 3
    # Ajuste con motivo OTRO sin observación: lo rechaza el backend (PN-08).
    lote = existencia(cliente, datos.centro, op, "F53-TARDE")["lote_id"]
    ajuste = {"lote_id": lote, "cantidad": -1, "motivo_codigo": "OTRO", "observacion": None, "reservas_a_cancelar": []}
    r = cliente.post(f"{base}/ajustes", json=ajuste, headers={**op, "Idempotency-Key": "f5-ajuste-0001"})
    assert r.status_code == 422 and "observación" in r.json()["mensaje"]
    ajuste["motivo_codigo"] = "DANO_ROTURA"
    r = cliente.post(f"{base}/ajustes", json=ajuste, headers={**op, "Idempotency-Key": "f5-ajuste-0002"})
    assert r.status_code == 201 and r.json()["tipo"] == "AJUSTE_NEGATIVO"
    assert existencia(cliente, datos.centro, op, "F53-TARDE")["cantidad_fisica"] == 2
    tipos = [m["tipo"] for m in cliente.get(f"{base}/movimientos", headers=op).json()]
    assert tipos.count("SALIDA") == 1 and tipos.count("AJUSTE_NEGATIVO") == 1 and tipos.count("ENTRADA") == 2


def test_roles_csrf_y_permisos_sin_cambios(cliente, datos: Datos):
    admin, op = abrir_sesion(cliente, "t.admin"), abrir_sesion(cliente, "t.op.centro")
    cuerpo = entrada_cuerpo(datos, "F53-R")
    # Operador: solo su sede (lectura y escritura).
    r = cliente.post(f"/sedes/{datos.norte}/entradas", json=cuerpo, headers={**op, "Idempotency-Key": "f5-rol-0001"})
    assert r.status_code == 403
    assert cliente.get(f"/sedes/{datos.norte}/movimientos", headers=op).status_code == 403
    # Sin CSRF no hay escritura.
    sin_csrf = {k: v for k, v in op.items() if k != CABECERA_CSRF}
    r = cliente.post(f"/sedes/{datos.centro}/entradas", json=cuerpo, headers={**sin_csrf, "Idempotency-Key": "f5-rol-0002"})
    assert r.status_code == 403 and r.json()["codigo"] == "CSRF_INVALIDO"
    # Administrador: cualquier sede.
    r = cliente.post(f"/sedes/{datos.norte}/entradas", json=cuerpo, headers={**admin, "Idempotency-Key": "f5-rol-0003"})
    assert r.status_code == 201
    lote = existencia(cliente, datos.norte, admin, "F53-R")["lote_id"]
    # Bloqueo: solo el administrador (PN-02.P1 provisional).
    r = cliente.post(f"/sedes/{datos.centro}/lotes/{lote}/bloqueo", json={"motivo": "x"}, headers=op)
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO"
    r = cliente.post(f"/sedes/{datos.norte}/lotes/{lote}/bloqueo", json={"motivo": "Revisión"}, headers=admin)
    assert r.status_code == 200 and r.json()["bloqueada"] is True
    e = existencia(cliente, datos.norte, admin, "F53-R")
    assert e["estado"] == "BLOQUEADO" and e["disponible_para_venta"] == 0 and e["cantidad_fisica"] == 10
    # Catálogo: crear solo el administrador.
    assert cliente.post("/fabricantes", json={"nombre": "F53"}, headers=op).status_code == 403
    assert cliente.post("/fabricantes", json={"nombre": "F53"}, headers=admin).status_code == 201
