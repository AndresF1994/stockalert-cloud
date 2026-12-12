"""Fase 5, F5-2: autenticación del frontend (Identity Platform + TOTP).

Pruebas SIMULADAS: no contactan con Identity Platform. El flujo del navegador
se prueba con un adaptador de Firebase falso (Node, `node --test`); el backend,
con el verificador simulado de las fases anteriores. La verificación con un
proyecto real de Identity Platform queda PENDIENTE (docs/fase5-frontend.md).

Cubre:
- GET /configuracion-frontend: pública, solo identity_platform, exactamente
  tres campos públicos, 503 sin configurar, validación de Settings;
- integridad del SDK copiado en vendor/ (SHA-256 fijado y verificado contra
  npm) y del import map;
- CSP con solo los orígenes de Identity Platform añadidos;
- uso de memoria (inMemoryPersistence) y ausencia de popups, redirecciones y
  almacenamiento persistente en el código propio;
- flujo: sin acceso a la API antes del TOTP, inscripción, desafío, limpieza
  del estado de Firebase y errores seguros;
- navegación por rol;
- ciclo HTTP de sesión: creación, /yo, cierre con CSRF y sesión inválida.
"""

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.deps import CABECERA_CSRF
from app.api.seguridad_http import CSP_APLICACION, DIRECTORIO_ESTATICOS, ORIGENES_IDENTITY_PLATFORM, hash_csp
from app.core.config import Settings
from app.main import create_app
from tests.conftest import Datos
from tests.sesiones_ayuda import URL_BASE, abrir_sesion, identidad
from tests.test_autenticacion_bearer import PROYECTO, _entorno_limpio, settings_ip  # noqa: F401
from tests.verificador_simulado import VerificadorSimulado

CLAVE_WEB = "AIza" + "S" * 35  # clave de API web ficticia con el formato válido
VERSION_SDK = "13.5.0"
# SHA-256 de los módulos oficiales para navegador de gstatic, idénticos a los del
# paquete npm firebase@13.5.0 (integridad sha512 del registro verificada).
HASHES_SDK = {
    "firebase-app.js": "71f2f267fc1a40f376ad04d7620909550fa1198bc9a504c436021f104af6139b",
    "firebase-auth.js": "6c040a3ea2dd6f76f64339394815e6cc1434b99b15d27699aceddedd5449ad1f",
}
URL_APP_GSTATIC = f"https://www.gstatic.com/firebasejs/{VERSION_SDK}/firebase-app.js"
JS = DIRECTORIO_ESTATICOS / "js"


def crear_cliente(settings, datos: Datos, **cambios):  # type: ignore[no-untyped-def]
    verificador = VerificadorSimulado({"t.admin": identidad(datos.admin.uid),
                                       "t.op.centro": identidad(datos.op_centro.uid),
                                       "t.sin.mfa": identidad(datos.op_centro.uid, segundo_factor=None)})
    return create_app(settings_ip(settings, **cambios), verificador=verificador)


@pytest.fixture
def cliente(settings, engine, datos: Datos):
    app = crear_cliente(settings, datos, firebase_web_api_key=CLAVE_WEB)
    with TestClient(app, base_url=URL_BASE) as c:
        yield c
    app.state.engine.dispose()


# ----------------------------------------------------------------- GET /configuracion-frontend


def test_configuracion_publica_con_tres_campos(cliente):
    r = cliente.get("/configuracion-frontend")
    assert r.status_code == 200
    assert r.json() == {"api_key": CLAVE_WEB, "auth_domain": f"{PROYECTO}.firebaseapp.com", "project_id": PROYECTO}
    assert r.headers["Cache-Control"] == "no-store"
    assert r.headers["Content-Security-Policy"] == CSP_APLICACION


def test_configuracion_con_dominio_propio(settings, engine, datos: Datos):
    app = crear_cliente(settings, datos, firebase_web_api_key=CLAVE_WEB, firebase_auth_domain="acceso.ejemplo.test")
    with TestClient(app, base_url=URL_BASE) as c:
        assert c.get("/configuracion-frontend").json()["auth_domain"] == "acceso.ejemplo.test"
    app.state.engine.dispose()


def test_configuracion_sin_clave_responde_503(settings, engine, datos: Datos):
    app = crear_cliente(settings, datos)
    with TestClient(app, base_url=URL_BASE) as c:
        r = c.get("/configuracion-frontend")
        assert r.status_code == 503 and r.json()["codigo"] == "CONFIGURACION_FRONTEND_NO_DISPONIBLE"
    app.state.engine.dispose()


def test_configuracion_no_existe_en_modo_dev(client):
    assert client.get("/configuracion-frontend").status_code == 404


def test_configuracion_es_solo_lectura_y_sin_credenciales(cliente):
    for metodo in ("POST", "PUT", "PATCH", "DELETE"):
        assert cliente.request(metodo, "/configuracion-frontend").status_code == 405
    # Las credenciales no cambian la respuesta ni se exigen.
    r = cliente.get("/configuracion-frontend", headers={"Authorization": "Bearer t.admin"})
    assert r.status_code == 200 and set(r.json()) == {"api_key", "auth_domain", "project_id"}


def test_configuracion_documentada_como_publica(cliente):
    operacion = cliente.get("/openapi.json").json()["paths"]["/configuracion-frontend"]["get"]
    assert operacion["security"] == []


@pytest.mark.parametrize("cambios", [
    {"firebase_web_api_key": "clave-falsa"},
    {"firebase_web_api_key": CLAVE_WEB + "x"},
    {"firebase_web_api_key": CLAVE_WEB, "firebase_auth_domain": "https://acceso.ejemplo.test"},
    {"firebase_web_api_key": CLAVE_WEB, "firebase_auth_domain": "acceso.ejemplo.test/ruta"},
])
def test_configuracion_web_invalida_se_rechaza(settings, cambios):
    with pytest.raises(ValidationError):
        settings_ip(settings, **cambios)


def test_configuracion_web_solo_con_identity_platform(settings):
    with pytest.raises(ValidationError, match="identity_platform"):
        Settings(_env_file=None, database_url=settings.database_url, environment="test",  # type: ignore[call-arg]
                 auth_mode="dev", firebase_web_api_key=CLAVE_WEB)


# ----------------------------------------------------------------- SDK de Firebase e import map


def test_sdk_de_firebase_integro_y_con_version_fijada():
    carpeta = DIRECTORIO_ESTATICOS / "vendor" / "firebase" / VERSION_SDK
    for nombre, esperado in HASHES_SDK.items():
        assert hashlib.sha256((carpeta / nombre).read_bytes()).hexdigest() == esperado, nombre
    assert sorted(p.name for p in (DIRECTORIO_ESTATICOS / "vendor").rglob("*") if p.is_file()) == sorted(HASHES_SDK)


def test_sdk_solo_importa_firebase_app_de_su_version():
    auth = (DIRECTORIO_ESTATICOS / "vendor" / "firebase" / VERSION_SDK / "firebase-auth.js").read_text(encoding="utf-8")
    assert set(re.findall(r'from\s*"([^"]+)"', auth)) == {URL_APP_GSTATIC}
    assert re.search(r'import\s*\(\s*"', auth) is None


def test_import_map_redirige_al_sdk_local(cliente):
    html = cliente.get("/app/").text
    mapas = re.findall(r'<script type="importmap">(.*?)</script>', html, re.DOTALL)
    assert len(mapas) == 1
    assert json.loads(mapas[0]) == {"imports": {URL_APP_GSTATIC: f"./vendor/firebase/{VERSION_SDK}/firebase-app.js"}}
    # La CSP autoriza exactamente ese contenido (y el import map precede al módulo principal).
    assert hash_csp(mapas[0]) in CSP_APLICACION
    assert html.index('type="importmap"') < html.index('src="js/main.js"')
    r = cliente.get(f"/app/vendor/firebase/{VERSION_SDK}/firebase-auth.js")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript")


def test_csp_solo_anade_los_origenes_de_identity_platform():
    assert ORIGENES_IDENTITY_PLATFORM == ("https://identitytoolkit.googleapis.com",
                                          "https://securetoken.googleapis.com")
    for prohibido in ("gstatic", "apis.google.com", "www.google.com", "recaptcha", "unsafe-", "firebaseapp",
                      "frame-src", "child-src"):
        assert prohibido not in CSP_APLICACION, prohibido


def propio(nombre: str) -> str:
    return (JS / nombre).read_text(encoding="utf-8")


def test_firebase_solo_en_memoria_y_sin_popups():
    codigo = propio("firebase.js")
    assert "initializeAuth(app, { persistence: inMemoryPersistence })" in codigo
    for prohibido in ("getAuth", "browserLocalPersistence", "browserSessionPersistence", "indexedDBLocalPersistence",
                      "signInWithPopup", "signInWithRedirect", "browserPopupRedirectResolver", "RecaptchaVerifier",
                      "connectAuthEmulator"):
        assert prohibido not in codigo, prohibido
    # Solo firebase.js importa el SDK, y de forma diferida desde la vista de acceso.
    for ruta in JS.rglob("*.js"):
        if ruta.name != "firebase.js":
            assert "vendor/firebase" not in ruta.read_text(encoding="utf-8"), ruta.name
    assert 'await import("../firebase.js")' in propio("vistas/inicio-sesion.js")


def test_la_vista_descarta_intentos_abandonados_y_recarga_si_firebase_no_se_limpia():
    """Entrar en la vista o abandonar la página cancela el flujo (sin usuario ni
    secreto TOTP pendientes); si signOut() no se confirmó, se recarga la página."""
    vista = propio("vistas/inicio-sesion.js")
    assert vista.count("await flujo.cancelar();") >= 2  # al entrar y al pulsar Cancelar
    assert 'window.addEventListener("pagehide"' in vista
    assert vista.count("flujo.requiereRecarga") >= 4 and "window.location.reload()" in vista


def test_la_contrasena_no_permanece_en_el_dom():
    vista = propio("vistas/inicio-sesion.js")
    assert 'entradaContrasena.value = ""' in vista
    assert 'autocomplete: "current-password"' in vista and 'autocomplete: "one-time-code"' in vista


# ----------------------------------------------------------------- flujo en el navegador (Node)

PRUEBAS_NODE = r"""
import { test } from "node:test";
import assert from "node:assert/strict";
import { crearFlujoAutenticacion, mensajeSeguro, PASOS } from "./js/flujo-autenticacion.js";
import { resolverRuta, seccionesPara } from "./js/navegacion.js";

function falso({ primerFactor, desafio, inscribir, token = "id.token.totp", fallosCierre = 0 } = {}) {
  const llamadas = [];
  const firebase = {
    async iniciarConContrasena(correo, contrasena) {
      llamadas.push(["contrasena", correo]);
      if (primerFactor instanceof Error) throw primerFactor;
      return primerFactor;
    },
    async resolverDesafio(resolver, hint, codigo) {
      llamadas.push(["desafio", hint.uid, codigo]);
      if (desafio instanceof Error) throw desafio;
      return { uid: "u-1" };
    },
    async generarSecretoTotp() { llamadas.push(["secreto"]); return { secreto: {}, clave: "JBSWY3DP", uri: "otpauth://x" }; },
    async confirmarInscripcionTotp(usuario, secreto, codigo) {
      llamadas.push(["inscribir", codigo]);
      if (inscribir instanceof Error) throw inscribir;
    },
    async obtenerIdToken() { llamadas.push(["token"]); return token; },
    async cerrar() {
      llamadas.push(["cerrar"]);
      if (fallosCierre > 0) {
        fallosCierre -= 1;
        throw new Error("signOut falló");
      }
    },
  };
  const api = {
    peticiones: [],
    respuesta: { csrf_token: "c" },
    async post(ruta, cuerpo, opciones) {
      this.peticiones.push([ruta, opciones]);
      if (this.respuesta instanceof Error) throw this.respuesta;
      return this.respuesta;
    },
  };
  return { firebase, api, llamadas };
}

const conCodigo = (code) => Object.assign(new Error("firebase"), { code });
const DESAFIO = { tipo: "desafio", resolver: {}, hint: { uid: "totp-1", factorId: "totp" } };

test("desafío TOTP: la sesión del servidor se crea solo tras el segundo factor y se limpia Firebase", async () => {
  const { firebase, api, llamadas } = falso({ primerFactor: DESAFIO });
  const flujo = crearFlujoAutenticacion({ firebase, api });
  assert.equal(await flujo.iniciar("ana@ejemplo.test", "secreta"), PASOS.DESAFIO);
  assert.equal(api.peticiones.length, 0, "ninguna llamada a la API antes del TOTP");
  await flujo.verificarDesafio(" 123 456 ");
  assert.deepEqual(api.peticiones, [["/sesiones", { cabeceras: { Authorization: "Bearer id.token.totp" } }]]);
  assert.deepEqual(llamadas.at(-1), ["cerrar"], "Firebase se limpia tras crear la sesión");
  assert.ok(llamadas.findIndex((l) => l[0] === "token") > llamadas.findIndex((l) => l[0] === "desafio"));
  assert.equal(flujo.paso, PASOS.COMPLETADO);
  assert.ok(!JSON.stringify(llamadas).includes("secreta"), "la contraseña no se conserva");
});

test("código con formato inválido no llega a Firebase", async () => {
  const { firebase, api, llamadas } = falso({ primerFactor: DESAFIO });
  const flujo = crearFlujoAutenticacion({ firebase, api });
  await flujo.iniciar("ana@ejemplo.test", "x");
  for (const codigo of ["12345", "1234567", "abcdef", "", null]) {
    await assert.rejects(flujo.verificarDesafio(codigo), { codigo: "CODIGO_INVALIDO" });
  }
  assert.equal(llamadas.filter((l) => l[0] === "desafio").length, 0);
  assert.equal(flujo.paso, PASOS.DESAFIO);
});

test("código TOTP incorrecto permite reintentar sin crear sesión", async () => {
  const { firebase, api } = falso({ primerFactor: DESAFIO, desafio: conCodigo("auth/invalid-verification-code") });
  const flujo = crearFlujoAutenticacion({ firebase, api });
  await flujo.iniciar("ana@ejemplo.test", "x");
  await assert.rejects(flujo.verificarDesafio("000000"), /Código TOTP incorrecto/);
  assert.equal(flujo.paso, PASOS.DESAFIO);
  assert.equal(api.peticiones.length, 0);
});

test("inscripción inicial: genera la clave, inscribe y exige volver a iniciar sesión sin llamar a la API", async () => {
  const { firebase, api, llamadas } = falso({ primerFactor: { tipo: "sin-mfa", usuario: {}, factores: 0 } });
  const flujo = crearFlujoAutenticacion({ firebase, api });
  assert.equal(await flujo.iniciar("nuevo@ejemplo.test", "x"), PASOS.INSCRIPCION);
  await assert.rejects(flujo.confirmarInscripcion("123456"), { codigo: "PASO_INVALIDO" });
  assert.deepEqual(await flujo.prepararInscripcion(), { clave: "JBSWY3DP", uri: "otpauth://x" });
  assert.equal(await flujo.confirmarInscripcion("123456"), PASOS.REINGRESO);
  assert.deepEqual(llamadas.at(-1), ["cerrar"]);
  assert.equal(api.peticiones.length, 0, "la inscripción no crea sesión en el servidor");
  await assert.rejects(flujo.verificarDesafio("123456"), { codigo: "PASO_INVALIDO" });
});

test("primer factor sin TOTP con factores inscritos se rechaza", async () => {
  const { firebase, api } = falso({ primerFactor: { tipo: "sin-mfa", usuario: {}, factores: 1 } });
  const flujo = crearFlujoAutenticacion({ firebase, api });
  await assert.rejects(flujo.iniciar("ana@ejemplo.test", "x"), { codigo: "MFA_INCONSISTENTE" });
  assert.equal(flujo.paso, PASOS.CREDENCIALES);
  assert.equal(api.peticiones.length, 0);
});

test("segundo factor distinto de TOTP no se admite", async () => {
  const { firebase, api } = falso({ primerFactor: { tipo: "desafio", resolver: {}, hint: null } });
  const flujo = crearFlujoAutenticacion({ firebase, api });
  await assert.rejects(flujo.iniciar("ana@ejemplo.test", "x"), { codigo: "FACTOR_NO_ADMITIDO" });
});

test("sin pasos previos no se puede verificar ni inscribir", async () => {
  const { firebase, api } = falso();
  const flujo = crearFlujoAutenticacion({ firebase, api });
  await assert.rejects(flujo.verificarDesafio("123456"), { codigo: "PASO_INVALIDO" });
  await assert.rejects(flujo.prepararInscripcion(), { codigo: "PASO_INVALIDO" });
  await assert.rejects(flujo.iniciar("", ""), { codigo: "DATOS_INCOMPLETOS" });
});

test("rechazo del backend en POST /sesiones limpia Firebase y vuelve al inicio", async () => {
  const { firebase, api, llamadas } = falso({ primerFactor: DESAFIO });
  api.respuesta = Object.assign(new Error("Se requiere autenticación reciente."),
    { name: "ErrorApi", estado: 401, codigo: "AUTENTICACION_RECIENTE_REQUERIDA" });
  const flujo = crearFlujoAutenticacion({ firebase, api });
  await flujo.iniciar("ana@ejemplo.test", "x");
  await assert.rejects(flujo.verificarDesafio("123456"), /autenticación reciente/);
  assert.deepEqual(llamadas.at(-1), ["cerrar"]);
  assert.equal(flujo.paso, PASOS.CREDENCIALES);
});

test("errores de credenciales con mensaje genérico (no revela si la cuenta existe)", async () => {
  for (const code of ["auth/user-not-found", "auth/wrong-password", "auth/invalid-credential"]) {
    const { firebase, api, llamadas } = falso({ primerFactor: conCodigo(code) });
    const flujo = crearFlujoAutenticacion({ firebase, api });
    await assert.rejects(flujo.iniciar("ana@ejemplo.test", "x"), { message: "Correo o contraseña incorrectos." });
    assert.deepEqual(llamadas.at(-1), ["cerrar"]);
  }
  assert.equal(mensajeSeguro(new Error("detalle interno: stack")), "No fue posible iniciar sesión. Inténtalo de nuevo.");
  assert.equal(mensajeSeguro(conCodigo("auth/desconocido")), "No fue posible iniciar sesión. Inténtalo de nuevo.");
});

test("signOut falla siempre: el flujo exige recargar y no llega a la API", async () => {
  const { firebase, api, llamadas } = falso({ primerFactor: DESAFIO, fallosCierre: 99 });
  const flujo = crearFlujoAutenticacion({ firebase, api });
  // iniciar() limpia antes de empezar: sin signOut confirmado no se usa Firebase.
  await assert.rejects(flujo.iniciar("ana@ejemplo.test", "x"), { codigo: "RECARGA_REQUERIDA" });
  assert.equal(flujo.requiereRecarga, true);
  assert.equal(llamadas.filter((l) => l[0] === "contrasena").length, 0);
  await assert.rejects(flujo.verificarDesafio("123456"), { codigo: "RECARGA_REQUERIDA" });
  assert.equal(api.peticiones.length, 0);
  assert.ok(llamadas.filter((l) => l[0] === "cerrar").length >= 2, "se reintenta signOut");
});

test("signOut falla solo después de POST /sesiones: no se lanza error ni se borra la sesión", async () => {
  const { firebase, api } = falso({ primerFactor: DESAFIO });
  const flujo = crearFlujoAutenticacion({ firebase, api });
  await flujo.iniciar("ana@ejemplo.test", "x");
  firebase.cerrar = async () => { throw new Error("signOut falló"); };
  const sesion = await flujo.verificarDesafio("123456");
  assert.deepEqual(sesion, { csrf_token: "c" });
  assert.equal(api.peticiones.length, 1, "solo POST /sesiones; ningún DELETE de la sesión");
  assert.equal(flujo.paso, PASOS.COMPLETADO);
  assert.equal(flujo.requiereRecarga, true, "la limpieza no se da por confirmada");
  assert.equal(flujo.tienePendiente, false);
  await assert.rejects(flujo.iniciar("ana@ejemplo.test", "x"), { codigo: "RECARGA_REQUERIDA" });
});

test("un fallo transitorio de signOut se recupera con el reintento", async () => {
  const { firebase, api } = falso({ primerFactor: DESAFIO });
  const flujo = crearFlujoAutenticacion({ firebase, api });
  await flujo.iniciar("ana@ejemplo.test", "x");
  let fallos = 1;
  firebase.cerrar = async () => { if (fallos-- > 0) throw new Error("transitorio"); };
  await flujo.verificarDesafio("123456");
  assert.equal(flujo.requiereRecarga, false);
});

test("signOut falla en un camino de error: se informa el error original y se exige recargar", async () => {
  const { firebase, api } = falso({ primerFactor: DESAFIO });
  const flujo = crearFlujoAutenticacion({ firebase, api });
  await flujo.iniciar("ana@ejemplo.test", "x");
  firebase.cerrar = async () => { throw new Error("signOut falló"); };
  api.respuesta = Object.assign(new Error("Sesión rechazada."), { name: "ErrorApi", estado: 403 });
  await assert.rejects(flujo.verificarDesafio("123456"), { message: "Sesión rechazada." });
  assert.equal(flujo.requiereRecarga, true);
  assert.equal(flujo.tienePendiente, false);
});

test("cancelar la inscripción elimina el usuario y el secreto TOTP", async () => {
  const { firebase, api, llamadas } = falso({ primerFactor: { tipo: "sin-mfa", usuario: {}, factores: 0 } });
  const flujo = crearFlujoAutenticacion({ firebase, api });
  await flujo.iniciar("nuevo@ejemplo.test", "x");
  await flujo.prepararInscripcion();
  assert.equal(flujo.tienePendiente, true);
  await flujo.cancelar();
  assert.equal(flujo.tienePendiente, false);
  assert.equal(flujo.paso, PASOS.CREDENCIALES);
  assert.deepEqual(llamadas.at(-1), ["cerrar"]);
  await assert.rejects(flujo.confirmarInscripcion("123456"), { codigo: "PASO_INVALIDO" });
  assert.equal(llamadas.filter((l) => l[0] === "inscribir").length, 0);
});

test("reiniciar el flujo durante la inscripción descarta el secreto anterior", async () => {
  const { firebase, api } = falso({ primerFactor: { tipo: "sin-mfa", usuario: {}, factores: 0 } });
  const flujo = crearFlujoAutenticacion({ firebase, api });
  await flujo.iniciar("nuevo@ejemplo.test", "x");
  await flujo.prepararInscripcion();
  firebase.iniciarConContrasena = async () => { throw conCodigo("auth/invalid-credential"); };
  await assert.rejects(flujo.iniciar("otro@ejemplo.test", "y"));
  assert.equal(flujo.tienePendiente, false);
  await assert.rejects(flujo.confirmarInscripcion("123456"), { codigo: "PASO_INVALIDO" });
});

test("un error no recuperable en la inscripción descarta el secreto", async () => {
  const { firebase, api } = falso({ primerFactor: { tipo: "sin-mfa", usuario: {}, factores: 0 },
    inscribir: conCodigo("auth/requires-recent-login") });
  const flujo = crearFlujoAutenticacion({ firebase, api });
  await flujo.iniciar("nuevo@ejemplo.test", "x");
  await flujo.prepararInscripcion();
  await assert.rejects(flujo.confirmarInscripcion("123456"));
  assert.equal(flujo.tienePendiente, false);
  assert.equal(flujo.paso, PASOS.CREDENCIALES);
});

test("navegación por rol: el operador no ve secciones de administrador", () => {
  const admin = { rol: "ADMINISTRADOR", sede_id: null };
  const operador = { rol: "OPERADOR", sede_id: 2 };
  assert.deepEqual(seccionesPara(admin).map((s) => s.ruta),
    ["/inicio", "/sedes", "/catalogo", "/inventario", "/movimientos", "/reservas", "/alertas", "/precios",
     "/empleados", "/sesiones"]);
  assert.deepEqual(seccionesPara(operador).map((s) => s.ruta),
    ["/inicio", "/mi-sede", "/catalogo", "/inventario", "/movimientos", "/reservas", "/alertas", "/precios",
     "/sesiones"]);
  assert.deepEqual(seccionesPara(null), []);
  assert.equal(resolverRuta(null, "/sedes"), "/acceso");
  assert.equal(resolverRuta(operador, "/sedes"), "/sin-permiso");
  assert.equal(resolverRuta(admin, "/mi-sede"), "/sin-permiso");
  assert.equal(resolverRuta(admin, "/acceso"), "/inicio");
  assert.equal(resolverRuta(operador, "/no-existe"), "/no-existe");
});
"""


def test_flujo_del_navegador_con_node(tmp_path: Path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js no está disponible: el flujo del navegador no se pudo ejecutar")
    shutil.copytree(JS, tmp_path / "js")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "flujo.test.mjs").write_text(PRUEBAS_NODE, encoding="utf-8")
    r = subprocess.run([node, "--test", "--test-reporter=tap", "flujo.test.mjs"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=120, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"# pass 17\b", r.stdout), r.stdout
    assert re.search(r"# fail 0\b", r.stdout), r.stdout


# ----------------------------------------------------------------- ciclo HTTP de la sesión


def test_ciclo_de_sesion_del_frontend(cliente, datos: Datos):
    """Lo que hace el navegador: POST /sesiones (Bearer con TOTP) → GET /yo →
    DELETE /sesiones/actual con CSRF → GET /yo 401."""
    sesion = abrir_sesion(cliente, "t.op.centro")
    assert cliente.get("/yo", headers=sesion).json()["rol"] == "OPERADOR"
    sin_csrf = {k: v for k, v in sesion.items() if k != CABECERA_CSRF}
    r = cliente.delete("/sesiones/actual", headers=sin_csrf)
    assert r.status_code == 403 and r.json()["codigo"] == "CSRF_INVALIDO"
    assert cliente.delete("/sesiones/actual", headers=sesion).status_code == 204
    r = cliente.get("/yo", headers=sesion)
    assert r.status_code == 401 and r.json()["codigo"] == "SESION_INVALIDA"


def test_sin_totp_no_hay_sesion_ni_acceso(cliente):
    r = cliente.post("/sesiones", headers={"Authorization": "Bearer t.sin.mfa"})
    assert r.status_code == 403 and r.json()["codigo"] == "MFA_REQUERIDO"
    assert "set-cookie" not in r.headers
    assert cliente.get("/yo").status_code == 401


def test_navegacion_del_frontend_coincide_con_la_autorizacion_del_backend(cliente, datos: Datos):
    """Las secciones de cada rol usan rutas que el backend le permite; el
    backend sigue denegando al operador lo que no es suyo."""
    admin, op = abrir_sesion(cliente, "t.admin"), abrir_sesion(cliente, "t.op.centro")
    assert cliente.get("/sedes", headers=admin).status_code == 200
    assert cliente.get(f"/sedes/{datos.centro}", headers=op).status_code == 200
    assert cliente.get("/sesiones", headers=op).status_code == 200
    r = cliente.get(f"/sedes/{datos.norte}/inventario", headers=op)
    assert r.status_code == 403
