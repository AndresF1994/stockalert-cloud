"""Fase 5, F5-4: disponibilidad y reservas en el frontend.

- `GET /reservas` (solo lectura): permisos de D1, filtros, límite y sin filtración
  entre sedes; nunca modifica reservas (D4).
- Flujo HTTP del navegador (sesión, CSRF e Idempotency-Key): crear, buscar por
  código, entregar sin duplicar y cancelar, con los permisos D2/D3 sin cambios.
- Node (datos simulados): acciones ofrecidas por rol y estado, y validaciones.
"""

import re
from datetime import date
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.seguridad_http import DIRECTORIO_ESTATICOS
from app.main import create_app
from tests.ayudas_reservas import forzar_vencimiento
from tests.conftest import Datos, crear_existencia
from tests.sesiones_ayuda import URL_BASE, abrir_sesion, identidad
from tests.test_autenticacion_bearer import PROYECTO, _entorno_limpio, settings_ip  # noqa: F401
from tests.verificador_simulado import VerificadorSimulado

JS = DIRECTORIO_ESTATICOS / "js"
VENCE = date(2031, 12, 31)


@pytest.fixture
def cliente(settings, engine, datos: Datos):
    verificador = VerificadorSimulado({
        "t.admin": identidad(datos.admin.uid), "t.op.centro": identidad(datos.op_centro.uid),
        "t.op.norte": identidad(datos.op_norte.uid), "t.op.sur": identidad(datos.op_sur.uid),
    })
    app = create_app(settings_ip(settings), verificador=verificador)
    with TestClient(app, base_url=URL_BASE) as c:
        yield c
    app.state.engine.dispose()


@pytest.fixture
def stock(factory, datos: Datos):
    for sede in (datos.norte, datos.centro):
        crear_existencia(factory, sede_id=sede, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                         numero=f"F54-{sede}", vence=VENCE, fisica=20)


def reservar(cliente, cab, recogida, cantidad, clave):
    cabeceras = {k: v for k, v in cab.items() if k != "_p"}
    cuerpo = {"sede_recogida_id": recogida, "presentacion_id": cab["_p"], "cantidad": cantidad}
    return cliente.post("/reservas", json=cuerpo, headers={**cabeceras, "Idempotency-Key": clave})


def test_listado_respeta_d1_y_no_filtra_otras_sedes(cliente, datos: Datos, stock, factory):
    centro, sur = abrir_sesion(cliente, "t.op.centro"), abrir_sesion(cliente, "t.op.sur")
    norte, admin = abrir_sesion(cliente, "t.op.norte"), abrir_sesion(cliente, "t.admin")
    p = {"_p": datos.acetaminofen}
    r1 = reservar(cliente, {**centro, **p}, datos.norte, 2, "f54-lista-1").json()
    r2 = reservar(cliente, {**sur, **p}, datos.norte, 3, "f54-lista-2").json()
    r3 = reservar(cliente, {**sur, **p}, datos.centro, 1, "f54-lista-3").json()
    ids = lambda cab, q="": [r["id"] for r in cliente.get(f"/reservas{q}", headers=cab).json()]  # noqa: E731
    assert ids(centro) == [r3["id"], r1["id"]]                 # solicitante o recogida, recientes primero
    assert ids(norte) == [r2["id"], r1["id"]]
    assert ids(sur) == [r3["id"], r2["id"]]
    assert ids(admin) == [r3["id"], r2["id"], r1["id"]]
    assert ids(admin, f"?sede_id={datos.centro}") == [r3["id"], r1["id"]]
    assert ids(admin, "?limite=1") == [r3["id"]]
    assert ids(centro, f"?sede_id={datos.centro}") == [r3["id"], r1["id"]]
    # Otra sede o una inexistente: 403 sin revelar nada.
    for q in (f"?sede_id={datos.sur}", "?sede_id=999999"):
        r = cliente.get(f"/reservas{q}", headers=centro)
        assert r.status_code == 403 and str(r2["codigo"]) not in r.text
    assert cliente.get("/reservas?limite=201", headers=admin).status_code == 422
    assert cliente.get("/reservas?estado=OTRO", headers=admin).status_code == 422
    # D4: la reserva vencida se muestra con vencida=true y sigue ACTIVA (el GET no la expira).
    forzar_vencimiento(factory, r1["id"])
    fila = next(r for r in cliente.get("/reservas?estado=ACTIVA", headers=centro).json() if r["id"] == r1["id"])
    assert fila["vencida"] is True and fila["estado"] == "ACTIVA"
    assert cliente.get(f"/reservas/{r1['id']}", headers=centro).json()["estado"] == "ACTIVA"
    assert cliente.get("/reservas", headers={}).status_code == 401


def test_flujo_del_navegador_sin_entregas_duplicadas(cliente, datos: Datos, stock):
    centro, norte, admin = (abrir_sesion(cliente, t) for t in ("t.op.centro", "t.op.norte", "t.admin"))
    p = {"_p": datos.acetaminofen}
    r = reservar(cliente, {**centro, **p}, datos.norte, 4, "f54-crear-1")
    assert r.status_code == 201
    replay = reservar(cliente, {**centro, **p}, datos.norte, 4, "f54-crear-1")
    assert replay.headers.get("Idempotent-Replayed") == "true" and replay.json()["id"] == r.json()["id"]
    reserva = r.json()
    assert len(cliente.get("/reservas", headers=centro).json()) == 1
    # D2: el administrador no crea; nadie reserva en su propia sede.
    assert reservar(cliente, {**admin, **p}, datos.norte, 1, "f54-crear-2").status_code == 403
    assert reservar(cliente, {**norte, **p}, datos.norte, 1, "f54-crear-3").status_code in (403, 422)
    # D5: búsqueda por código sin distinguir mayúsculas.
    assert cliente.get(f"/reservas/codigo/{reserva['codigo'].lower()}", headers=norte).json()["id"] == reserva["id"]
    # D3: entrega solo la sede de recogida; repetida con la misma clave no duplica la salida.
    ruta = f"/reservas/{reserva['id']}/entrega"
    assert cliente.post(ruta, headers={**centro, "Idempotency-Key": "f54-ent-0"}).status_code == 403
    e1 = cliente.post(ruta, headers={**norte, "Idempotency-Key": "f54-ent-1"})
    e2 = cliente.post(ruta, headers={**norte, "Idempotency-Key": "f54-ent-1"})
    assert e1.status_code == e2.status_code == 200 and e2.headers.get("Idempotent-Replayed") == "true"
    assert e1.json()["movimiento_salida_id"] == e2.json()["movimiento_salida_id"]
    # Una clave nueva (otro envío) no vuelve a entregar: el estado ya es final.
    e3 = cliente.post(ruta, headers={**norte, "Idempotency-Key": "f54-ent-2"})
    assert e3.status_code == 409 and e3.json()["codigo"] == "ESTADO_RESERVA_INVALIDO"
    salidas = [m for m in cliente.get(f"/sedes/{datos.norte}/movimientos", headers=norte).json()
               if m["tipo"] == "SALIDA_RESERVA"]
    assert len(salidas) == 1
    # Cancelación por la sede solicitante, sin CSRF rechazada.
    otra = reservar(cliente, {**centro, **p}, datos.norte, 1, "f54-crear-4").json()
    sin_csrf = {k: v for k, v in centro.items() if k.lower() != "x-csrf-token"}
    assert cliente.post(f"/reservas/{otra['id']}/cancelacion",
                        headers={**sin_csrf, "Idempotency-Key": "f54-can-0"}).status_code == 403
    c = cliente.post(f"/reservas/{otra['id']}/cancelacion", headers={**centro, "Idempotency-Key": "f54-can-1"})
    assert c.status_code == 200 and c.json()["estado"] == "CANCELADA"


PRUEBAS_NODE = r"""
import { test } from "node:test";
import assert from "node:assert/strict";
import { construirReserva, puedeCancelar, puedeCrear, puedeEntregar, rutaBusqueda } from "./js/reservas-datos.js";

const op = (sede) => ({ rol: "OPERADOR", sede_id: sede });
const admin = { rol: "ADMINISTRADOR", sede_id: null };
const reserva = { estado: "ACTIVA", sede_solicitante_id: 1, sede_recogida_id: 2 };

test("acciones ofrecidas según D2/D3 (el backend decide)", () => {
  assert.equal(puedeCrear(op(1)), true);
  assert.equal(puedeCrear(admin), false);
  assert.equal(puedeEntregar(op(2), reserva), true);
  assert.equal(puedeEntregar(op(1), reserva), false);
  assert.equal(puedeEntregar(admin, reserva), false);
  assert.equal(puedeCancelar(op(1), reserva), true);
  assert.equal(puedeCancelar(op(2), reserva), true);
  assert.equal(puedeCancelar(op(3), reserva), false);
  assert.equal(puedeCancelar(op(1), { ...reserva, estado: "COMPLETADA" }), false);
  assert.equal(puedeEntregar(op(2), { ...reserva, estado: "EXPIRADA" }), false);
});

test("cuerpo de ReservaCrear: enteros positivos y otra sede", () => {
  assert.deepEqual(construirReserva(op(1), { sede_recogida_id: "2", presentacion_id: "5", cantidad: "3" }),
    { sede_recogida_id: 2, presentacion_id: 5, cantidad: 3 });
  assert.throws(() => construirReserva(op(1), { sede_recogida_id: "1", presentacion_id: "5", cantidad: "3" }), /otra sede/);
  assert.throws(() => construirReserva(op(1), { sede_recogida_id: "2", presentacion_id: "5", cantidad: "0" }), /Cantidad/);
  assert.throws(() => construirReserva(op(1), { sede_recogida_id: "2", presentacion_id: "5", cantidad: "1.5" }), /Cantidad/);
});

test("búsqueda: número = ID, texto = código en mayúsculas y escapado", () => {
  assert.equal(rutaBusqueda(" 42 "), "/reservas/42");
  assert.equal(rutaBusqueda("r-ab12"), "/reservas/codigo/R-AB12");
  assert.equal(rutaBusqueda("a/b"), "/reservas/codigo/A%2FB");
  assert.throws(() => rutaBusqueda(" "), /código/);
  assert.throws(() => rutaBusqueda("x".repeat(21)), /20/);
});
"""


def test_reglas_de_reservas_con_node(tmp_path: Path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js no está disponible")
    shutil.copytree(JS, tmp_path / "js")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "reservas.test.mjs").write_text(PRUEBAS_NODE, encoding="utf-8")
    r = subprocess.run([node, "--test", "--test-reporter=tap", "reservas.test.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=120, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"# pass 3\b", r.stdout) and re.search(r"# fail 0\b", r.stdout), r.stdout


def test_escrituras_de_reservas_separan_registro_y_recarga():
    codigo = (JS / "vistas" / "reservas.js").read_text(encoding="utf-8")
    assert codigo.count("registrar(") == 2 and codigo.count("enviarIdempotente(") == 3


# ----------------------------------------------------------------- clic real en la vista (regresión)

PRUEBAS_CLIC = r"""
import { test } from "node:test";
import assert from "node:assert/strict";
import { botones, hasta, instalarDom, instalarFetch } from "./dom_simulado.mjs";

const body = instalarDom();
const { fijarUsuario } = await import("./js/estado.js");
const { vistaReservas } = await import("./js/vistas/reservas.js");

function escenario() {
  const estado = { reserva: "ACTIVA", fallaGetDetalle: true, fallaPost: false, posts: [] };
  const reserva = () => ({ id: 7, codigo: "R-ABC", sede_solicitante_id: 1, sede_recogida_id: 2, presentacion_id: 3,
    cantidad: 2, estado: estado.reserva, creada_en: "2030-01-01T10:00:00Z", expira_en: "2030-01-02T10:00:00Z",
    cerrada_en: null, motivo_cierre: null, asignaciones: [{ existencia_id: 1, lote_id: 4, cantidad: 2 }], vencida: false });
  const llamadas = instalarFetch((metodo, url) => {
    if (metodo === "GET" && url === "/presentaciones") return [200, [{ id: 3, medicamento_id: 1, descripcion: "Caja",
      concentracion: "500 mg", activa: true, control_especial: false, cadena_frio: false }]];
    if (metodo === "GET" && url === "/medicamentos") return [200, [{ id: 1, nombre: "Acetaminofén" }]];
    if (metodo === "GET" && url === "/fabricantes") return [200, []];
    if (metodo === "GET" && url.startsWith("/reservas?")) return [200, [reserva()]];
    if (metodo === "GET" && url === "/reservas/7") {
      return estado.fallaGetDetalle ? [503, { codigo: "NO_DISPONIBLE", mensaje: "Servicio no disponible", detalle: {} }]
        : [200, reserva()];
    }
    if (metodo === "POST" && /^\/reservas\/7\/(entrega|cancelacion)$/.test(url)) {
      if (estado.fallaPost) { estado.fallaPost = false; return [503, { codigo: "RED", mensaje: "Fallo de red", detalle: {} }]; }
      estado.posts.push(url);
      estado.reserva = url.endsWith("entrega") ? "COMPLETADA" : "CANCELADA";
      return [200, { ...reserva(), movimiento_salida_id: 99 }];
    }
    return [404, { codigo: "NO_ENCONTRADO", mensaje: `${metodo} ${url}`, detalle: {} }];
  });
  return { estado, llamadas };
}

async function abrirDetalle(usuario, textoAccion) {
  fijarUsuario(usuario);
  const contenedor = document.createElement("main");
  body.replaceChildren(contenedor);
  await vistaReservas(contenedor);
  botones(body, "R-ABC")[0].click();
  await hasta(() => botones(body, textoAccion).length === 1, `botón ${textoAccion}`);
  return botones(body, textoAccion)[0];
}

for (const [accion, texto, usuario, exito] of [
  ["entrega", "Confirmar entrega", { usuario_id: 20, rol: "OPERADOR", sede_id: 2 }, "entregada (salida #99)"],
  ["cancelacion", "Cancelar reserva", { usuario_id: 10, rol: "OPERADOR", sede_id: 1 }, "cancelada"],
]) {
  test(`${accion}: el clic registra, y con la recarga fallida una segunda pulsación no repite el POST`, async () => {
    const { estado, llamadas } = escenario();
    const control = await abrirDetalle(usuario, texto);
    control.click();
    await hasta(() => body.textContent.includes("No la repitas"), "aviso de recarga fallida");
    assert.equal(estado.posts.length, 1);
    assert.ok(body.textContent.includes(exito), body.textContent);
    const post = llamadas.find((l) => l.metodo === "POST");
    assert.ok(post.cabeceras["idempotency-key"].length >= 8);
    // Segunda pulsación: el botón ya no se ofrece y el antiguo no vuelve a escribir.
    assert.equal(botones(body, texto).length, 0);
    control.click();
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(estado.posts.length, 1);
    // «Actualizar datos» solo recarga: muestra el estado final, conserva la confirmación y no escribe.
    estado.fallaGetDetalle = false;
    botones(body, "Actualizar datos")[0].click();
    await hasta(() => !body.textContent.includes("No la repitas"), "recarga correcta");
    assert.ok(body.textContent.includes(exito) && body.textContent.includes(accion === "entrega" ? "COMPLETADA" : "CANCELADA"));
    assert.equal(botones(body, texto).length, 0);
    assert.equal(llamadas.filter((l) => l.metodo === "POST").length, 1);
  });
}

test("POST fallido: el botón vuelve a estar disponible y el reintento reutiliza la clave", async () => {
  const { estado, llamadas } = escenario();
  estado.fallaPost = true;
  const control = await abrirDetalle({ usuario_id: 20, rol: "OPERADOR", sede_id: 2 }, "Confirmar entrega");
  control.click();
  await hasta(() => body.textContent.includes("Fallo de red") && !control.disabled, "error del POST");
  assert.equal(botones(body, "Confirmar entrega").length, 1);
  control.click();
  await hasta(() => estado.posts.length === 1, "reintento");
  const claves = llamadas.filter((l) => l.metodo === "POST").map((l) => l.cabeceras["idempotency-key"]);
  assert.equal(claves.length, 2);
  assert.equal(claves[0], claves[1]);
});
"""


def test_entrega_y_cancelacion_con_clic_real(tmp_path: Path):
    """Regresión: el callback de `boton()` no recibe el evento; las acciones deben
    funcionar al pulsar y no repetir la escritura si falla la recarga."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js no está disponible")
    shutil.copytree(JS, tmp_path / "js")
    shutil.copy(Path(__file__).parent / "node" / "dom_simulado.mjs", tmp_path / "dom_simulado.mjs")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "clic.test.mjs").write_text(PRUEBAS_CLIC, encoding="utf-8")
    r = subprocess.run([node, "--test", "--test-reporter=tap", "clic.test.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=120, encoding="utf-8")
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    assert re.search(r"# pass 3\b", r.stdout) and re.search(r"# fail 0\b", r.stdout), r.stdout[-3000:]
