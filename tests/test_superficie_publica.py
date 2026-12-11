"""Fase 3, C8: superficie pública, protección de rutas y documentación OpenAPI.

El inventario se obtiene de la propia aplicación (OpenAPI) y se contrasta con su
comportamiento real: una ruta nueva sin `obtener_actor` hace fallar estas pruebas.
"""

import re

import pytest
from fastapi.testclient import TestClient

from app.api.deps import CABECERA_CSRF, COOKIE_SESION
from app.main import create_app
from tests.conftest import Datos, cabeceras
from tests.sesiones_ayuda import URL_BASE, abrir_sesion, identidad
from tests.test_autenticacion_bearer import PROYECTO, _entorno_limpio, settings_ip  # noqa: F401
from tests.verificador_simulado import VerificadorSimulado

# F5-2: GET /configuracion-frontend, habilitada explícitamente como pública.
PUBLICAS_IP = {("GET", "/salud"), ("POST", "/sesiones"), ("GET", "/configuracion-frontend")}
PUBLICAS_DEV = {("GET", "/salud")}
INSEGUROS = {"POST", "PUT", "PATCH", "DELETE"}


@pytest.fixture
def cliente(settings, engine, datos: Datos):
    verificador = VerificadorSimulado({"t.admin": identidad(datos.admin.uid),
                                       "t.op.centro": identidad(datos.op_centro.uid)})
    app = create_app(settings_ip(settings), verificador=verificador)
    with TestClient(app, base_url=URL_BASE) as c:
        yield c
    app.state.engine.dispose()


def operaciones(cliente) -> list[tuple[str, str, dict]]:  # type: ignore[no-untyped-def]
    paths = cliente.get("/openapi.json").json()["paths"]
    return [(m.upper(), ruta, op) for ruta, ops in paths.items() for m, op in ops.items()]


def concreta(ruta: str) -> str:
    return re.sub(r"\{codigo\}", "ABC123", re.sub(r"\{\w+_id\}", "1", ruta))


def protegidas(cliente, publicas) -> list[tuple[str, str]]:  # type: ignore[no-untyped-def]
    return [(m, r) for m, r, _ in operaciones(cliente) if (m, r) not in publicas]


# ----------------------------------------------------------------- inventario de rutas


def test_solo_las_rutas_publicas_aprobadas_responden_sin_credenciales(cliente):
    todas = {(m, r) for m, r, _ in operaciones(cliente)}
    assert PUBLICAS_IP <= todas
    for metodo, ruta in sorted(todas - PUBLICAS_IP):
        r = cliente.request(metodo, concreta(ruta), json={})
        assert r.status_code == 401 and r.json()["codigo"] == "SESION_INVALIDA", (metodo, ruta, r.text)
    assert cliente.get("/salud").status_code == 200
    assert cliente.post("/sesiones").status_code == 401  # pública, pero exige Bearer


def test_documentacion_publica_minima(cliente):
    assert cliente.get("/docs").status_code == 200
    assert cliente.get("/openapi.json").status_code == 200
    for ruta in ("/redoc", "/docs/oauth2-redirect"):
        assert cliente.get(ruta).status_code == 404


@pytest.mark.parametrize("credencial", [
    {"Authorization": "Bearer t.admin"},                 # el Bearer no autentica la API de negocio
    {"X-Usuario-Uid": "t-admin"},                        # cabecera de desarrollo
    {"Cookie": f"{COOKIE_SESION}={'a' * 43}"},           # sesión inexistente
    {CABECERA_CSRF: "a" * 43},                           # CSRF sin sesión
])
def test_credenciales_no_validas_en_todas_las_rutas_protegidas(cliente, credencial):
    for metodo, ruta in protegidas(cliente, PUBLICAS_IP):
        r = cliente.request(metodo, concreta(ruta), headers=credencial, json={})
        assert r.status_code == 401, (metodo, ruta, r.text)


def test_modo_dev_sin_cabecera_responde_401_en_todas_las_rutas(client):
    rutas = protegidas(client, PUBLICAS_DEV)
    assert ("POST", "/sesiones") not in {(m, r) for m, r, _ in operaciones(client)}
    for metodo, ruta in rutas:
        r = client.request(metodo, concreta(ruta), json={})
        assert r.status_code == 401 and r.json()["codigo"] == "NO_AUTENTICADO", (metodo, ruta)


def test_escrituras_sin_csrf_rechazadas_en_todas_las_rutas(cliente):
    cab = abrir_sesion(cliente, "t.admin")
    sin = {k: v for k, v in cab.items() if k != CABECERA_CSRF}
    for metodo, ruta in protegidas(cliente, PUBLICAS_IP):
        if metodo in INSEGUROS:
            r = cliente.request(metodo, concreta(ruta), headers=sin, json={})
            assert r.status_code == 403 and r.json()["codigo"] == "CSRF_INVALIDO", (metodo, ruta, r.text)


# ----------------------------------------------------------------- roles


def test_matriz_de_roles_con_sesion(cliente, datos: Datos):
    admin, op = abrir_sesion(cliente, "t.admin"), abrir_sesion(cliente, "t.op.centro")
    lecturas_comunes = ["/sedes", "/medicamentos", "/presentaciones", "/fabricantes", "/lotes",
                        f"/disponibilidad?presentacion_id={datos.acetaminofen}", f"/sedes/{datos.centro}/inventario",
                        "/sesiones"]
    for ruta in lecturas_comunes:
        assert cliente.get(ruta, headers=admin).status_code == 200, ruta
        assert cliente.get(ruta, headers=op).status_code == 200, ruta
    # C1: detalle de otra sede solo para el administrador.
    assert cliente.get(f"/sedes/{datos.norte}/inventario", headers=admin).status_code == 200
    r = cliente.get(f"/sedes/{datos.norte}/inventario", headers=op)
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO"
    # PN-02.P1 (provisional, solo administrador): catálogo.
    for ruta, cuerpo in [("/fabricantes", {"nombre": "C8"}),
                         ("/medicamentos", {"nombre": "C8", "principio_activo": "C8"})]:
        r = cliente.post(ruta, json=cuerpo, headers=op)
        assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO", ruta
        assert cliente.post(ruta, json=cuerpo, headers=admin).status_code == 201, ruta


# ----------------------------------------------------------------- OpenAPI


def test_openapi_documenta_esquemas_de_seguridad_y_errores(cliente):
    documento = cliente.get("/openapi.json").json()
    esquemas = documento["components"]["securitySchemes"]
    assert esquemas["BearerIdToken"] == {**esquemas["BearerIdToken"], "type": "http", "scheme": "bearer"}
    assert (esquemas["CookieSesion"]["in"], esquemas["CookieSesion"]["name"]) == ("cookie", COOKIE_SESION)
    assert (esquemas["CsrfToken"]["in"], esquemas["CsrfToken"]["name"]) == ("header", CABECERA_CSRF)
    assert "ErrorLeer" in documento["components"]["schemas"]
    for metodo, ruta, op in operaciones(cliente):
        if (metodo, ruta) in {("GET", "/salud"), ("GET", "/configuracion-frontend")}:
            assert op["security"] == []
            continue
        if (metodo, ruta) == ("POST", "/sesiones"):
            assert op["security"] == [{"BearerIdToken": []}]
            assert {"201", "401", "403", "503"} <= set(op["responses"])
            continue
        esperado = {"CookieSesion": []} | ({"CsrfToken": []} if metodo in INSEGUROS else {})
        assert op["security"] == [esperado], (metodo, ruta)
        assert {"401", "403"} <= set(op["responses"]), (metodo, ruta)
        for codigo in ("401", "403"):
            assert op["responses"][codigo]["content"]["application/json"]["schema"]["$ref"].endswith("/ErrorLeer")
        assert "X-Usuario-Uid" not in {p["name"] for p in op.get("parameters", [])}, (metodo, ruta)


def test_openapi_sin_informacion_sensible(cliente, settings):
    texto = cliente.get("/openapi.json").text
    url = settings.database_url
    for prohibido in (url, url.split("@")[-1], PROYECTO, "X-Usuario-Uid", "password", "t-admin", "t.admin",
                      "securetoken", "FIREBASE_AUTH_EMULATOR_HOST", "GOOGLE_APPLICATION_CREDENTIALS"):
        assert prohibido not in texto, prohibido


def test_openapi_modo_dev(client):
    documento = client.get("/openapi.json").json()
    assert set(documento["components"]["securitySchemes"]) == {"UidDesarrollo"}
    op = documento["paths"]["/sedes"]["get"]
    assert op["security"] == [{"UidDesarrollo": []}] and {"401", "403"} <= set(op["responses"])
    assert documento["paths"]["/salud"]["get"]["security"] == []
    assert "/sesiones" not in documento["paths"]
