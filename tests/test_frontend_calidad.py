"""Fase 5, F5-7: comprobaciones transversales de calidad del frontend.

- Navegación: cada sección tiene vista y cada vista protegida, sección por rol.
- Escrituras: en todas las vistas, cada llamada que modifica datos pasa por
  `registrar` (un fallo al recargar no invita a repetir la escritura).
- Accesibilidad estática: cada control creado en las vistas lleva etiqueta
  (`campo`), los avisos usan `role=alert/status` y las zonas dinámicas
  `aria-live`; foco visible y diseño adaptable en la hoja de estilos.
- Seguridad: ninguna vista usa `innerHTML`, `eval`, almacenamiento del navegador
  ni accede a Identity Platform fuera del flujo de inicio de sesión.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.api.seguridad_http import DIRECTORIO_ESTATICOS

JS = DIRECTORIO_ESTATICOS / "js"
VISTAS_CON_ESCRITURA = ("movimientos", "catalogo", "inventario", "reservas", "alertas", "empleados", "precios")


def sin_comentarios(codigo: str) -> str:
    return re.sub(r"//[^\n]*|/\*.*?\*/", "", codigo, flags=re.DOTALL)


@pytest.mark.parametrize("vista", VISTAS_CON_ESCRITURA)
def test_cada_escritura_separa_registro_y_recarga(vista: str):
    codigo = sin_comentarios((JS / "vistas" / f"{vista}.js").read_text(encoding="utf-8"))
    # Sitios de escritura: llamadas directas de la API y llamadas a los envíos
    # idempotentes (sin contar el api.post interno de esos ayudantes ni su definición).
    directas = [m for m in re.finditer(r"api\.(?:post|put|patch|delete)\(", codigo)
                if not re.match(r"api\.post\(ruta, cuerpo, \{ cabeceras", codigo[m.start():])]
    ayudantes = re.findall(r"(?<!function )enviar(?:Movimiento|Idempotente)\(", codigo)
    escrituras = len(directas) + len(ayudantes)
    assert escrituras, vista
    # Cada escritura queda dentro de un `registrar(` (en empleados, una fábrica de
    # formularios comparte uno entre activar y desactivar).
    assert codigo.count("registrar(") >= escrituras - (1 if vista == "empleados" else 0), (vista, escrituras)


@pytest.mark.parametrize("archivo", sorted(p.name for p in (JS / "vistas").glob("*.js")))
def test_controles_con_etiqueta_y_sin_apis_peligrosas(archivo: str):
    codigo = sin_comentarios((JS / "vistas" / archivo).read_text(encoding="utf-8"))
    for prohibido in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "new Function", "localStorage",
                      "sessionStorage", "indexedDB", "document.cookie"):
        assert prohibido not in codigo, (archivo, prohibido)
    if archivo != "inicio-sesion.js":
        assert "identitytoolkit" not in codigo and "firebase" not in codigo.lower(), archivo
    # Cada control creado con `selector(`/`entrada(` necesita una etiqueta: `campo(` o `aria-label`.
    controles = len(re.findall(r"\b(?:selector|entrada)\(", codigo))
    etiquetas = len(re.findall(r"\bcampo\(", codigo)) + codigo.count('"aria-label"')
    assert etiquetas >= controles, (archivo, controles, etiquetas)


def test_estilos_de_foco_contraste_y_adaptable():
    css = "".join(p.read_text(encoding="utf-8") for p in (DIRECTORIO_ESTATICOS / "css").glob("*.css"))
    assert ":focus-visible" in css and "prefers-reduced-motion" in css and "prefers-color-scheme: dark" in css
    assert re.search(r"@media \(max-width: \d+rem\)", css)
    assert "outline: none" not in css.replace(".contenido:focus { outline: none; }", "")


def test_avisos_y_zonas_dinamicas_accesibles():
    componentes = (JS / "componentes.js").read_text(encoding="utf-8")
    assert 'role: error ? "alert" : "status"' in componentes
    for vista in VISTAS_CON_ESCRITURA:
        assert '"aria-live": "polite"' in (JS / "vistas" / f"{vista}.js").read_text(encoding="utf-8"), vista


PRUEBAS_NODE = r"""
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { SECCIONES, resolverRuta, seccionesPara } from "./js/navegacion.js";

const main = readFileSync("./js/main.js", "utf-8");
const admin = { rol: "ADMINISTRADOR", sede_id: null };
const op = { rol: "OPERADOR", sede_id: 1 };

test("cada sección tiene una vista registrada en el enrutador", () => {
  for (const s of SECCIONES) assert.ok(s.ruta === "/inicio" || main.includes(`"${s.ruta}":`), s.ruta);
  assert.ok(main.includes("[RUTA_INICIO]:"));
});

test("recorridos por rol: el operador no ve empleados ni sedes; el administrador no ve «mi sede»", () => {
  assert.equal(resolverRuta(op, "/empleados"), "/sin-permiso");
  assert.equal(resolverRuta(op, "/sedes"), "/sin-permiso");
  assert.equal(resolverRuta(admin, "/mi-sede"), "/sin-permiso");
  for (const ruta of ["/reservas", "/alertas", "/inventario", "/movimientos", "/catalogo"]) {
    assert.equal(resolverRuta(op, ruta), ruta);
    assert.equal(resolverRuta(admin, ruta), ruta);
  }
  assert.equal(resolverRuta(null, "/reservas"), "/acceso");
  assert.ok(seccionesPara(admin).some((s) => s.ruta === "/empleados"));
  assert.ok(!seccionesPara(op).some((s) => s.ruta === "/empleados"));
});
"""


def test_navegacion_completa_con_node(tmp_path: Path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js no está disponible")
    shutil.copytree(JS, tmp_path / "js")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "calidad.test.mjs").write_text(PRUEBAS_NODE, encoding="utf-8")
    r = subprocess.run([node, "--test", "--test-reporter=tap", "calidad.test.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=120, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"# pass 2\b", r.stdout) and re.search(r"# fail 0\b", r.stdout), r.stdout


def test_los_callbacks_de_boton_no_esperan_el_evento():
    """`boton()` invoca el callback sin argumentos (vía `conBotonOcupado`): ninguno
    debe declarar parámetros (regresión del TypeError en entrega y cancelación)."""
    componentes = (JS / "componentes.js").read_text(encoding="utf-8")
    assert 'addEventListener("click", () => conBotonOcupado(nodo, alPulsar))' in componentes
    for archivo in JS.rglob("*.js"):
        codigo = sin_comentarios(archivo.read_text(encoding="utf-8"))
        for m in re.finditer(r"\bboton\(", codigo):
            resto = codigo[m.end():m.end() + 400]
            callback = re.search(r",\s*(async\s+)?\(([^)]*)\)\s*=>", resto)
            if callback and callback.start() < resto.find("=>"):
                assert callback.group(2).strip() == "", (archivo.name, resto[:120])
        assert "currentTarget" not in codigo, archivo.name
