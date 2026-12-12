"""Fase 5, F5-1: frontend estático, `GET /yo` y cabeceras de seguridad.

Cubre:
- los archivos estáticos se sirven en /app/ con su tipo MIME y sin salir del
  directorio;
- `GET /yo` solo con un actor válido y con exactamente cuatro campos;
- cabeceras de seguridad y CSP en todas las respuestas (API, estáticos, errores);
- /docs con una CSP propia cuyo hash corresponde al script en línea servido;
- revisión estática del frontend: sin scripts ni estilos en línea, sin
  sumideros de HTML, sin almacenamiento de tokens y sin recursos externos;
- la superficie fuera del OpenAPI no crece más allá de /docs, /openapi.json y /app.
"""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Mount

from app.admin.main import create_admin_app
from app.api.seguridad_http import CABECERAS_COMUNES, CSP_APLICACION, DIRECTORIO_ESTATICOS, hash_csp
from app.main import create_app
from tests.conftest import Datos, cabeceras
from tests.gestor_simulado import GestorSimulado
from tests.sesiones_ayuda import URL_BASE, abrir_sesion, identidad
from tests.test_autenticacion_bearer import PROYECTO, _entorno_limpio, settings_ip  # noqa: F401
from tests.verificador_simulado import VerificadorSimulado

CAMPOS_YO = {"usuario_id", "uid", "rol", "sede_id"}


@pytest.fixture
def cliente(settings, engine, datos: Datos):
    verificador = VerificadorSimulado({"t.admin": identidad(datos.admin.uid),
                                       "t.op.centro": identidad(datos.op_centro.uid)})
    app = create_app(settings_ip(settings), verificador=verificador)
    with TestClient(app, base_url=URL_BASE) as c:
        yield c
    app.state.engine.dispose()


def directivas(csp: str) -> dict[str, str]:
    return {d.split(" ", 1)[0]: (d.split(" ", 1)[1] if " " in d else "") for d in (x.strip() for x in csp.split(";"))}


def comprobar_cabeceras_comunes(respuesta) -> None:  # type: ignore[no-untyped-def]
    for nombre, valor in CABECERAS_COMUNES.items():
        assert respuesta.headers.get(nombre) == valor, (nombre, respuesta.request.url)
    assert respuesta.headers.get("Content-Security-Policy")


# ----------------------------------------------------------------- estáticos


@pytest.mark.parametrize("ruta, tipo", [
    ("/app/", "text/html"),
    ("/app/index.html", "text/html"),
    ("/app/css/base.css", "text/css"),
    ("/app/css/componentes.css", "text/css"),
    ("/app/js/main.js", "text/javascript"),
    ("/app/js/api.js", "text/javascript"),
    ("/app/js/vistas/inicio.js", "text/javascript"),
    ("/app/img/icono.svg", "image/svg+xml"),
])
def test_archivos_estaticos_con_tipo_mime(cliente, ruta, tipo):
    r = cliente.get(ruta)
    assert r.status_code == 200, ruta
    assert r.headers["content-type"].startswith(tipo), (ruta, r.headers["content-type"])
    assert r.headers["Cache-Control"] == "no-cache"
    assert r.headers["Content-Security-Policy"] == CSP_APLICACION
    comprobar_cabeceras_comunes(r)


def test_frontend_tambien_en_modo_dev(client):
    assert client.get("/app/").status_code == 200


def test_app_sin_barra_redirige_al_frontend(cliente):
    r = cliente.get("/app", follow_redirects=False)
    assert r.status_code in (307, 308) and r.headers["location"].endswith("/app/")


@pytest.mark.parametrize("ruta", [
    "/app/../main.py", "/app/%2e%2e/main.py", "/app/..%2fmain.py", "/app/%2e%2e%2fapi/deps.py",
    "/app/js/../../main.py", "/app/no-existe.js", "/app/.env",
])
def test_estaticos_no_salen_del_directorio(cliente, ruta):
    r = cliente.get(ruta)
    assert r.status_code == 404, (ruta, r.status_code)
    assert "create_app" not in r.text and "obtener_actor" not in r.text
    comprobar_cabeceras_comunes(r)


def test_estaticos_solo_lectura(cliente):
    for metodo in ("POST", "PUT", "DELETE", "PATCH"):
        assert cliente.request(metodo, "/app/index.html").status_code == 405, metodo


def test_rutas_existentes_sin_cambios(cliente):
    """El montaje en /app no captura rutas de la API ni la raíz."""
    assert cliente.get("/salud").status_code == 200
    assert cliente.get("/sedes").status_code == 401
    assert cliente.get("/").status_code == 404
    assert cliente.get("/application").status_code == 404


# ----------------------------------------------------------------- GET /yo


def test_yo_sin_sesion_responde_401(cliente):
    r = cliente.get("/yo")
    assert r.status_code == 401 and r.json()["codigo"] == "SESION_INVALIDA"
    assert r.headers["Cache-Control"] == "no-store"
    for credencial in ({"Authorization": "Bearer t.admin"}, {"X-Usuario-Uid": "t-admin"}):
        assert cliente.get("/yo", headers=credencial).status_code == 401


def test_yo_administrador(cliente, datos: Datos):
    r = cliente.get("/yo", headers=abrir_sesion(cliente, "t.admin"))
    assert r.status_code == 200
    assert r.json() == {"usuario_id": datos.admin.usuario_id, "uid": datos.admin.uid,
                        "rol": "ADMINISTRADOR", "sede_id": None}
    assert r.headers["Cache-Control"] == "no-store"
    comprobar_cabeceras_comunes(r)


def test_yo_operador_solo_cuatro_campos(cliente, datos: Datos):
    r = cliente.get("/yo", headers=abrir_sesion(cliente, "t.op.centro"))
    assert r.status_code == 200
    cuerpo = r.json()
    assert set(cuerpo) == CAMPOS_YO
    assert cuerpo == {"usuario_id": datos.op_centro.usuario_id, "uid": datos.op_centro.uid,
                      "rol": "OPERADOR", "sede_id": datos.centro}


def test_yo_tras_revocar_la_sesion_responde_401(cliente):
    sesion = abrir_sesion(cliente, "t.admin")
    assert cliente.delete("/sesiones/actual", headers=sesion).status_code == 204
    assert cliente.get("/yo", headers=sesion).status_code == 401


def test_yo_es_solo_lectura(cliente):
    sesion = abrir_sesion(cliente, "t.admin")
    for metodo in ("POST", "PUT", "DELETE", "PATCH"):
        assert cliente.request(metodo, "/yo", headers=sesion).status_code == 405, metodo


def test_yo_en_modo_dev(client, datos: Datos):
    assert client.get("/yo").status_code == 401
    r = client.get("/yo", headers=cabeceras(datos.op_norte))
    assert r.status_code == 200
    assert r.json() == {"usuario_id": datos.op_norte.usuario_id, "uid": datos.op_norte.uid,
                        "rol": "OPERADOR", "sede_id": datos.norte}


def test_yo_documentado_y_protegido_en_openapi(cliente):
    operacion = cliente.get("/openapi.json").json()["paths"]["/yo"]["get"]
    assert operacion["security"] == [{"CookieSesion": []}]
    assert {"401", "403"} <= set(operacion["responses"])
    esquema = cliente.get("/openapi.json").json()["components"]["schemas"]["UsuarioActualLeer"]
    assert set(esquema["properties"]) == CAMPOS_YO


# ----------------------------------------------------------------- cabeceras y CSP


def test_csp_de_la_aplicacion_es_restrictiva():
    d = directivas(CSP_APLICACION)
    assert d["default-src"] == "'none'"
    for directiva in ("style-src", "img-src", "font-src", "form-action"):
        assert d[directiva] == "'self'", directiva
    # F5-2: además de 'self', solo el hash del import map y las APIs de Identity Platform.
    fuentes = d["script-src"].split()
    assert fuentes[0] == "'self'" and all(f.startswith("'sha256-") for f in fuentes[1:]) and len(fuentes) == 2
    assert d["connect-src"].split() == ["'self'", "https://identitytoolkit.googleapis.com",
                                        "https://securetoken.googleapis.com"]
    assert d["trusted-types"] == "'none'"
    assert d["base-uri"] == "'none'" and d["frame-ancestors"] == "'none'" and d["object-src"] == "'none'"
    assert d["require-trusted-types-for"] == "'script'"
    assert "unsafe-inline" not in CSP_APLICACION and "unsafe-eval" not in CSP_APLICACION
    assert "http:" not in CSP_APLICACION and "*" not in CSP_APLICACION


@pytest.mark.parametrize("metodo, ruta", [
    ("GET", "/salud"), ("GET", "/openapi.json"), ("GET", "/sedes"), ("GET", "/no-existe"),
    ("POST", "/sesiones"), ("GET", "/yo"),
])
def test_cabeceras_en_api_y_errores(cliente, metodo, ruta):
    r = cliente.request(metodo, ruta)
    comprobar_cabeceras_comunes(r)
    assert r.headers["Content-Security-Policy"] == CSP_APLICACION
    assert r.headers["Cache-Control"] == "no-store"


def test_cabeceras_propias_de_sesiones_se_conservan(cliente):
    r = cliente.post("/sesiones", headers={"Authorization": "Bearer t.admin"})
    assert r.status_code == 201
    assert r.headers["Cache-Control"] == "no-store" and r.headers["Pragma"] == "no-cache"
    comprobar_cabeceras_comunes(r)


def test_docs_con_csp_por_hash_del_script_en_linea(cliente):
    r = cliente.get("/docs")
    assert r.status_code == 200 and "swagger-ui" in r.text
    comprobar_cabeceras_comunes(r)
    csp = r.headers["Content-Security-Policy"]
    d = directivas(csp)
    scripts = re.findall(r"<script>(.*?)</script>", r.text, re.DOTALL)
    assert scripts, "Swagger UI debe tener su script de arranque"
    for script in scripts:
        assert hash_csp(script) in d["script-src"]
    assert "'unsafe-inline'" not in d["script-src"] and "unsafe-eval" not in csp
    assert d["default-src"] == "'none'" and d["frame-ancestors"] == "'none'"
    assert d["connect-src"] == "'self'"
    assert "/openapi.json" in r.text


def test_docs_sin_redireccion_oauth_ni_redoc(cliente):
    for ruta in ("/redoc", "/docs/oauth2-redirect"):
        assert cliente.get(ruta).status_code == 404


def test_superficie_fuera_del_openapi(cliente):
    """Rutas no documentadas: solo /docs, /openapi.json y el montaje /app. Las
    rutas de los routers incluidos se documentan todas (include_in_schema)."""
    from app.api.routers import (administracion, alertas, catalogo, configuracion, disponibilidad, reservas, sedes,
                                 sesiones, usuario)

    documentadas = set(cliente.get("/openapi.json").json()["paths"])
    fuera = {r.path for r in cliente.app.routes  # type: ignore[attr-defined]
             if hasattr(r, "path") and (isinstance(r, Mount) or r.path not in documentadas)}
    assert fuera == {"/docs", "/openapi.json", "/app"}
    for modulo in (administracion, alertas, catalogo, configuracion, disponibilidad, reservas, sedes, sesiones,
                   usuario):
        for ruta in modulo.router.routes:
            assert getattr(ruta, "include_in_schema", False) is True, (modulo.__name__, ruta)


def test_servicio_privado_sin_frontend(settings, engine):
    app = create_admin_app(settings_ip(settings), gestor=GestorSimulado())
    caminos = {getattr(r, "path", "") for r in app.routes}
    assert "/app" not in caminos and "/yo" not in caminos and "/docs" not in caminos
    with TestClient(app, base_url=URL_BASE) as c:
        assert c.get("/app/").status_code == 404
        assert c.get("/yo").status_code == 404
    app.state.engine.dispose()


# ----------------------------------------------------------------- revisión estática del frontend


VENDOR = DIRECTORIO_ESTATICOS / "vendor"


def archivos(sufijo: str) -> list[Path]:
    """Código propio (el SDK de terceros de vendor/ se verifica por hash)."""
    return sorted(p for p in DIRECTORIO_ESTATICOS.rglob(f"*{sufijo}") if VENDOR not in p.parents)


def test_estructura_del_frontend():
    esperados = {"index.html", "css/base.css", "css/componentes.css", "img/icono.svg", "js/main.js", "js/api.js",
                 "js/dom.js", "js/estado.js", "js/enrutador.js", "js/vistas/inicio.js", "js/vistas/mensajes.js",
                 # F5-2
                 "js/firebase.js", "js/flujo-autenticacion.js", "js/navegacion.js", "js/vistas/inicio-sesion.js",
                 "js/vistas/sesiones.js", "js/vistas/sedes.js",
                 # F5-3
                 "js/componentes.js", "js/escritura.js", "js/idempotencia.js", "js/movimientos-datos.js", "js/reservas-datos.js", "js/vistas/reservas.js", "js/alertas-datos.js", "js/vistas/alertas.js", "js/empleados-datos.js", "js/vistas/empleados.js", "js/vistas/catalogo.js",
                 "js/vistas/inventario.js", "js/vistas/movimientos.js",
                 # Precios de venta
                 "js/precios-datos.js", "js/vistas/precios.js",
                 "vendor/firebase/13.5.0/firebase-app.js", "vendor/firebase/13.5.0/firebase-auth.js"}
    presentes = {p.relative_to(DIRECTORIO_ESTATICOS).as_posix() for p in DIRECTORIO_ESTATICOS.rglob("*") if p.is_file()}
    assert presentes == esperados


def test_html_sin_scripts_ni_estilos_en_linea():
    for ruta in archivos(".html"):
        html = ruta.read_text(encoding="utf-8")
        # F5-2: el único script en línea admitido es el import map (autorizado por hash en la CSP).
        en_linea = re.findall(r"<script(?![^>]*\bsrc=)([^>]*)>", html)
        assert en_linea in ([], [' type="importmap"']), (ruta, en_linea)
        assert "<style" not in html.lower(), ruta
        assert re.search(r"\sstyle\s*=", html, re.IGNORECASE) is None, ruta
        assert re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE) is None, ruta
        assert "javascript:" not in html.lower(), ruta
        assert re.search(r"(src|href)\s*=\s*\"(https?:)?//", html) is None, ruta
        assert '<html lang="es">' in html and 'name="viewport"' in html


PROHIBIDO_JS = [
    r"\.innerHTML", r"\.outerHTML", r"insertAdjacentHTML", r"document\.write", r"\beval\s*\(",
    r"new\s+Function", r"setTimeout\s*\(\s*['\"`]", r"setInterval\s*\(\s*['\"`]",
    r"localStorage", r"sessionStorage", r"indexedDB", r"createContextualFragment", r"DOMParser",
    r"https?://", r"console\.(log|debug|info)", r"\.srcdoc",
]


def sin_comentarios(codigo: str) -> str:
    """Quita comentarios de línea completa y de bloque (el código no usa
    comentarios al final de una línea)."""
    codigo = re.sub(r"/\*.*?\*/", "", codigo, flags=re.DOTALL)
    return "\n".join(linea for linea in codigo.splitlines() if not linea.lstrip().startswith("//"))


def test_javascript_sin_sumideros_ni_credenciales():
    js = archivos(".js")
    assert js
    for ruta in js:
        codigo = sin_comentarios(ruta.read_text(encoding="utf-8"))
        for patron in PROHIBIDO_JS:
            assert re.search(patron, codigo) is None, (ruta.name, patron)
        for importado in re.findall(r"""from\s+["']([^"']+)["']""", codigo):
            assert importado.startswith("./") or importado.startswith("../"), (ruta.name, importado)


def test_sin_secretos_ni_configuracion_de_firebase():
    """Ningún secreto ni configuración real en los estáticos: la configuración
    pública llega de GET /configuracion-frontend (F5-2)."""
    for ruta in DIRECTORIO_ESTATICOS.rglob("*"):
        if ruta.is_file():
            texto = ruta.read_text(encoding="utf-8")
            for patron in (r"AIza[0-9A-Za-z_-]{20,}", r"BEGIN [A-Z ]*PRIVATE KEY", r"client_secret",
                           r"Bearer\s+[A-Za-z0-9._-]{10,}", r"\.firebaseapp\.com", r"gserviceaccount"):
                assert re.search(patron, texto, re.IGNORECASE) is None, (ruta.name, patron)


def test_cliente_api_usa_csrf_y_mismo_origen():
    codigo = (DIRECTORIO_ESTATICOS / "js" / "api.js").read_text(encoding="utf-8")
    assert '"__Host-stockalert-csrf"' in codigo and '"X-CSRF-Token"' in codigo
    assert 'credentials: "same-origin"' in codigo and 'mode: "same-origin"' in codigo
    assert 'cache: "no-store"' in codigo


def test_constantes_del_frontend_coinciden_con_el_backend():
    from app.api.deps import CABECERA_CSRF, COOKIE_CSRF

    codigo = (DIRECTORIO_ESTATICOS / "js" / "api.js").read_text(encoding="utf-8")
    assert f'COOKIE_CSRF = "{COOKIE_CSRF}"' in codigo
    assert f'CABECERA_CSRF = "{CABECERA_CSRF}"' in codigo
