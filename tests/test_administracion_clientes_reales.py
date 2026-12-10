"""Fase 3, C9: clientes REALES (Identity Platform y Cloud Run) sin red.

Se sustituyen solo las fronteras (funciones públicas de `firebase_admin.auth`,
el abridor HTTP y las ADC); se comprueba qué se enviaría. No demuestra la
configuración IAM real de GCP.
"""

import io
import json
import urllib.error

import google.auth
import google.auth.credentials
import pytest
from firebase_admin import auth
from firebase_admin import exceptions as firebase_exceptions
from pydantic import ValidationError

from app.admin import identidades
from app.admin.identidades import (
    ConfiguracionGestorInvalida,
    GestorIdentityPlatform,
    IdentidadExistente,
    IdentidadInconsistente,
    ProveedorIdentidadNoDisponible,
)
from app.api.cliente_admin import AdministracionNoDisponible, ClienteAdministracionCloudRun
from app.core.config import VARIABLE_EMULADOR_AUTH, VARIABLES_CLOUD_RUN, Settings
from app.main import create_app

PROYECTO = "stockalert-test-123"
URL_PRIVADA = "https://stockalert-admin-abc123-uc.a.run.app"


@pytest.fixture(autouse=True)
def _entorno(monkeypatch):
    for nombre in (*VARIABLES_CLOUD_RUN, VARIABLE_EMULADOR_AUTH, "AUTH_MODE", "ENVIRONMENT", "GCP_PROJECT_ID",
                   "ADMIN_SERVICE_URL", "ADMIN_SERVICE_AUDIENCE"):
        monkeypatch.delenv(nombre, raising=False)
    monkeypatch.setattr(google.auth, "default",
                        lambda *a, **k: (google.auth.credentials.AnonymousCredentials(), PROYECTO))


class _Respuesta:
    def __init__(self, estado: int, cuerpo: bytes) -> None:
        self.status, self._cuerpo = estado, cuerpo

    def read(self) -> bytes:
        return self._cuerpo

    def __enter__(self):  # type: ignore[no-untyped-def]
        return self

    def __exit__(self, *a) -> None:  # type: ignore[no-untyped-def]
        return None


class AbridorFalso:
    def __init__(self, respuestas) -> None:  # type: ignore[no-untyped-def]
        self.respuestas = list(respuestas)
        self.peticiones: list = []

    def open(self, peticion, timeout=None):  # type: ignore[no-untyped-def]
        self.peticiones.append((peticion, timeout))
        respuesta = self.respuestas.pop(0)
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta


# ----------------------------------------------------------------- gestor de Identity Platform


@pytest.fixture
def gestor():
    g = GestorIdentityPlatform(PROYECTO)
    yield g
    g.cerrar()


def test_crear_usuario_sin_contrasena_ni_correo_verificado(gestor, monkeypatch):
    recibidos = {}

    def crear(**kwargs):  # type: ignore[no-untyped-def]
        recibidos.update(kwargs)
        return type("U", (), {"uid": "uid-real-1"})()

    monkeypatch.setattr(auth, "create_user", crear)
    assert gestor.crear_usuario("e@ejemplo.test", "Empleado") == "uid-real-1"
    assert recibidos["email"] == "e@ejemplo.test" and recibidos["email_verified"] is False
    assert recibidos["disabled"] is False and "password" not in recibidos
    assert recibidos["app"] is gestor._app


@pytest.mark.parametrize("error,esperado", [
    (auth.EmailAlreadyExistsError("detalle-sdk-91f2", None, None), IdentidadExistente),
    (firebase_exceptions.UnavailableError("detalle-sdk-91f3"), ProveedorIdentidadNoDisponible),
    (ValueError("detalle-sdk-91f4"), identidades.DatosIdentidadInvalidos),
])
def test_errores_del_sdk_traducidos(gestor, monkeypatch, error, esperado):
    def fallar(**_k):  # type: ignore[no-untyped-def]
        raise error

    monkeypatch.setattr(auth, "create_user", fallar)
    with pytest.raises(esperado) as capturado:
        gestor.crear_usuario("e@ejemplo.test", "E")
    assert str(error) not in capturado.value.mensaje


def test_deshabilitar_revocar_e_invalidar_contrasena(gestor, monkeypatch):
    llamadas = []
    monkeypatch.setattr(auth, "update_user", lambda uid, **k: llamadas.append(("update", uid, k)))
    monkeypatch.setattr(auth, "revoke_refresh_tokens", lambda uid, **k: llamadas.append(("revoke", uid, k)))
    gestor.establecer_habilitado("u1", False)
    gestor.revocar_tokens("u1")
    gestor.invalidar_contrasena("u1")
    gestor.invalidar_contrasena("u1")
    assert llamadas[0][2]["disabled"] is True and llamadas[1][0] == "revoke"
    claves = [llamadas[2][2]["password"], llamadas[3][2]["password"]]
    assert len(set(claves)) == 2 and all(len(c) >= 48 for c in claves)  # aleatorias y no reutilizadas


def test_eliminar_usuario_es_idempotente(gestor, monkeypatch):
    def no_existe(uid, **_k):  # type: ignore[no-untyped-def]
        raise auth.UserNotFoundError("no existe")

    monkeypatch.setattr(auth, "delete_user", no_existe)
    gestor.eliminar_usuario("u1")  # sin excepción


def test_retirada_de_factores_por_la_api_rest(gestor, monkeypatch):
    monkeypatch.setattr(gestor._credencial, "get_access_token",
                        lambda: type("T", (), {"access_token": "tok-acceso"})())
    abridor = AbridorFalso([_Respuesta(200, b"{}")])
    monkeypatch.setattr(identidades, "_ABRIDOR", abridor)
    gestor.eliminar_segundos_factores("u1")
    (peticion, timeout), = abridor.peticiones
    assert peticion.full_url == f"https://identitytoolkit.googleapis.com/v1/projects/{PROYECTO}/accounts:update"
    assert peticion.get_method() == "POST" and timeout == identidades.TIEMPO_ESPERA_SEGUNDOS
    assert json.loads(peticion.data) == {"localId": "u1", "mfa": {"enrollments": []}}
    assert peticion.get_header("Authorization") == "Bearer tok-acceso"


@pytest.mark.parametrize("fallo,esperado", [
    (urllib.error.HTTPError("u", 400, "USER_NOT_FOUND", {}, io.BytesIO(b"{}")), IdentidadInconsistente),
    (urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(b"{}")), ProveedorIdentidadNoDisponible),
    (urllib.error.URLError("sin red"), ProveedorIdentidadNoDisponible),
])
def test_retirada_de_factores_fallos(gestor, monkeypatch, fallo, esperado):
    monkeypatch.setattr(gestor._credencial, "get_access_token",
                        lambda: type("T", (), {"access_token": "tok"})())
    monkeypatch.setattr(identidades, "_ABRIDOR", AbridorFalso([fallo]))
    with pytest.raises(esperado):
        gestor.eliminar_segundos_factores("u1")


def test_gestor_rechaza_el_emulador_y_la_falta_de_adc(monkeypatch, gestor):
    monkeypatch.setenv(VARIABLE_EMULADOR_AUTH, "127.0.0.1:9099")
    with pytest.raises(ConfiguracionGestorInvalida):
        GestorIdentityPlatform(PROYECTO)
    with pytest.raises(ConfiguracionGestorInvalida):
        gestor.revocar_tokens("u1")  # también en cada operación
    monkeypatch.delenv(VARIABLE_EMULADOR_AUTH)

    def sin_adc(*_a, **_k):  # type: ignore[no-untyped-def]
        raise google.auth.exceptions.DefaultCredentialsError("sin ADC")

    monkeypatch.setattr(google.auth, "default", sin_adc)
    with pytest.raises(ConfiguracionGestorInvalida):
        GestorIdentityPlatform(PROYECTO)


def test_redirecciones_desactivadas():
    assert identidades._SinRedirecciones().redirect_request() is None


# ----------------------------------------------------------------- cliente Cloud Run


def test_cliente_cloud_run_usa_id_token_de_google_y_solo_reenvia_la_sesion():
    cliente = ClienteAdministracionCloudRun(URL_PRIVADA, URL_PRIVADA)
    abridor = AbridorFalso([_Respuesta(200, b"id-token-google"), _Respuesta(201, b'{"id": 7}')])
    cliente._abridor = abridor
    estado, cuerpo = cliente.enviar("POST", "/empleados", sesion="s" * 43, csrf="c" * 43, cuerpo={"a": 1})
    assert (estado, cuerpo) == (201, {"id": 7})
    (metadatos, _), (llamada, timeout) = abridor.peticiones
    assert metadatos.full_url.startswith("http://metadata.google.internal/computeMetadata/v1/instance/")
    assert "audience=https%3A%2F%2Fstockalert-admin" in metadatos.full_url
    assert metadatos.get_header("Metadata-flavor") == "Google"
    assert llamada.full_url == URL_PRIVADA + "/empleados" and timeout == 15
    cabeceras = {k.lower(): v for k, v in llamada.header_items()}
    assert cabeceras["x-serverless-authorization"] == "Bearer id-token-google"
    assert cabeceras["x-stockalert-sesion"] == "s" * 43 and cabeceras["x-csrf-token"] == "c" * 43
    assert "authorization" not in cabeceras and "cookie" not in cabeceras


@pytest.mark.parametrize("respuesta", [
    urllib.error.URLError("sin red"),
    urllib.error.HTTPError("u", 500, "x", {}, io.BytesIO(b"{}")),
    urllib.error.HTTPError("u", 302, "x", {}, io.BytesIO(b"")),
    urllib.error.HTTPError("u", 403, "x", {}, io.BytesIO(b"<html>Forbidden</html>")),  # IAM de Cloud Run
])
def test_cliente_cloud_run_falla_cerrado(respuesta):
    cliente = ClienteAdministracionCloudRun(URL_PRIVADA, URL_PRIVADA)
    cliente._abridor = AbridorFalso([_Respuesta(200, b"tok"), respuesta])
    with pytest.raises(AdministracionNoDisponible):
        cliente.enviar("GET", "/empleados", sesion="s" * 43, csrf=None, cuerpo=None)


def test_cliente_cloud_run_reenvia_errores_de_dominio_del_privado():
    cliente = ClienteAdministracionCloudRun(URL_PRIVADA, URL_PRIVADA)
    error = urllib.error.HTTPError("u", 409, "x", {}, io.BytesIO(b'{"codigo": "ULTIMO_ADMINISTRADOR"}'))
    cliente._abridor = AbridorFalso([_Respuesta(200, b"tok"), error])
    assert cliente.enviar("PUT", "/empleados/1/rol", sesion="s", csrf="c", cuerpo={}) == (
        409, {"codigo": "ULTIMO_ADMINISTRADOR"})


@pytest.mark.parametrize("ruta", ["/sesiones", "/empleados/../sedes", "/empleados/1/borrar", "//evil", "/empleados?x=1"])
def test_cliente_cloud_run_solo_rutas_de_administracion(ruta):
    cliente = ClienteAdministracionCloudRun(URL_PRIVADA, URL_PRIVADA)
    cliente._abridor = AbridorFalso([])
    with pytest.raises(ValueError):
        cliente.enviar("GET", ruta, sesion="s", csrf=None, cuerpo=None)
    assert cliente._abridor.peticiones == []


def test_cliente_cloud_run_exige_https():
    with pytest.raises(ValueError):
        ClienteAdministracionCloudRun("http://stockalert-admin.run.app", URL_PRIVADA)


# ----------------------------------------------------------------- configuración


def _settings(**cambios) -> Settings:
    valores = {"database_url": "postgresql+psycopg://u:p@localhost:1/x", "chain_timezone": "America/Bogota",
               "environment": "test", "auth_mode": "identity_platform", "gcp_project_id": PROYECTO, **cambios}
    return Settings(_env_file=None, **valores)  # type: ignore[call-arg]


@pytest.mark.parametrize("url", ["http://admin.run.app", "https://user:pass@admin.run.app", "https://admin.run.app?x=1",
                                 "https://admin.run.app#f", "ftp://admin", "admin.run.app"])
def test_url_del_servicio_privado_invalida(url):
    with pytest.raises(ValidationError):
        _settings(admin_service_url=url)
    with pytest.raises(ValidationError):
        _settings(admin_service_audience=url)


def test_url_del_servicio_privado_solo_con_identity_platform():
    with pytest.raises(ValidationError):
        _settings(auth_mode="dev", gcp_project_id=None, admin_service_url=URL_PRIVADA)


def test_create_app_construye_el_cliente_real_con_la_url(monkeypatch):
    from tests.verificador_simulado import VerificadorSimulado

    s = _settings(admin_service_url=URL_PRIVADA)
    assert s.audiencia_servicio_admin == URL_PRIVADA
    app = create_app(s, verificador=VerificadorSimulado({}))
    cliente = app.state.cliente_admin
    assert type(cliente) is ClienteAdministracionCloudRun and cliente.audiencia == URL_PRIVADA
    otra = _settings(admin_service_url=URL_PRIVADA, admin_service_audience="https://audiencia.ejemplo.test")
    assert create_app(otra, verificador=VerificadorSimulado({})).state.cliente_admin.audiencia == (
        "https://audiencia.ejemplo.test")
