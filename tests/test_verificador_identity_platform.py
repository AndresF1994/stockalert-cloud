"""Fase 3, C4: verificador real de ID tokens (firebase_admin.auth.verify_id_token).

Sin red ni recursos de GCP:
- Las claves RSA y el certificado X.509 se generan en la prueba; los tokens se
  firman localmente con PyJWT (RS256) y los verifica el SDK OFICIAL completo.
- Solo se sustituye la descarga HTTP de certificados
  (`firebase_admin._token_gen.CertificateFetchRequest.__call__`), que devuelve
  los certificados locales o simula fallos del proveedor.
- Application Default Credentials se simulan con credenciales anónimas.
- C6: con `check_revoked=True` el SDK consulta la cuenta (`auth.Client.get_user`,
  API pública del SDK); se sustituye por `CuentasFirebase`, sin red.
"""

import base64
import hashlib
import hmac
import json
import logging
import time
from datetime import UTC, datetime, timedelta

import firebase_admin
import google.auth
import google.auth.credentials
import google.auth.exceptions
import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from firebase_admin import _token_gen, auth
from firebase_admin import exceptions as firebase_exceptions
from sqlalchemy import update

from app.core.config import VARIABLE_EMULADOR_AUTH, VARIABLES_CLOUD_RUN, Settings
from app.core.identity_platform import (
    ConfiguracionVerificadorInvalida,
    ProveedorCertificadosNoDisponible,
    VerificadorIdentityPlatform,
    VerificadorNoOperativo,
)
from app.core.seguridad import IdentidadVerificada, TokenRechazado
from app.main import AutenticacionNoDisponible, create_app
from app.models import Usuario
from tests.conftest import Datos
from tests.sesiones_ayuda import URL_BASE, abrir_sesion
from tests.verificador_simulado import VerificadorSimulado

PROYECTO = "stockalert-test-123"
OTRO_PROYECTO = "otro-proyecto-456"
KID = "clave-local-1"
EMISOR = f"https://securetoken.google.com/{PROYECTO}"


# ----------------------------------------------------------------- material criptográfico local


def _par_rsa() -> tuple[rsa.RSAPrivateKey, str]:
    clave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nombre = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "prueba-local")])
    ahora = datetime.now(UTC)
    certificado = (
        x509.CertificateBuilder().subject_name(nombre).issuer_name(nombre).public_key(clave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(ahora - timedelta(days=1)).not_valid_after(ahora + timedelta(days=1))
        .sign(clave, hashes.SHA256())
    )
    return clave, certificado.public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture(scope="module")
def claves():
    return {"buena": _par_rsa(), "ajena": _par_rsa()}


class _Respuesta:
    def __init__(self, status: int, cuerpo: dict | None = None):
        self.status = status
        self.headers = {"cache-control": "no-cache"}
        self.data = json.dumps(cuerpo or {}).encode()


class ProveedorCertificados:
    """Sustituye la descarga de certificados de Google (único acceso a red del SDK)."""

    def __init__(self, certificados: dict[str, str]):
        self.certificados = certificados
        self.urls: list[str] = []
        self.modo = "ok"  # ok | http_500 | caida

    def responder(self, url: str):
        self.urls.append(url)
        if self.modo == "http_500":
            return _Respuesta(500)
        if self.modo == "caida":
            raise google.auth.exceptions.TransportError("conexión rechazada (simulada)")
        return _Respuesta(200, self.certificados)


@pytest.fixture
def certificados(monkeypatch, claves) -> ProveedorCertificados:
    proveedor = ProveedorCertificados({KID: claves["buena"][1]})

    def _llamada(self, url, method="GET", body=None, headers=None, timeout=None, **kwargs):
        return proveedor.responder(url)

    monkeypatch.setattr(_token_gen.CertificateFetchRequest, "__call__", _llamada)
    return proveedor


@pytest.fixture(autouse=True)
def _entorno(monkeypatch):
    for nombre in (*VARIABLES_CLOUD_RUN, VARIABLE_EMULADOR_AUTH, "AUTH_MODE", "ENVIRONMENT", "GCP_PROJECT_ID"):
        monkeypatch.delenv(nombre, raising=False)
    # ADC simuladas: nunca se consultan credenciales reales ni el servidor de metadatos.
    monkeypatch.setattr(google.auth, "default",
                        lambda *a, **k: (google.auth.credentials.AnonymousCredentials(), PROYECTO))


class _Cuenta:
    def __init__(self, disabled: bool, tokens_valid_after_timestamp: int) -> None:
        self.disabled = disabled
        self.tokens_valid_after_timestamp = tokens_valid_after_timestamp


class CuentasFirebase:
    """Sustituye la consulta de la cuenta que hace check_revoked=True."""

    def __init__(self) -> None:
        self.deshabilitadas: set[str] = set()
        self.inexistentes: set[str] = set()
        self.revocadas_desde: dict[str, int] = {}  # uid -> epoch en ms (revokeRefreshTokens)
        self.caida = False
        self.consultas: list[str] = []

    def get_user(self, uid: str) -> _Cuenta:
        self.consultas.append(uid)
        if self.caida:
            raise firebase_exceptions.UnavailableError("Identity Platform no disponible (prueba)")
        if uid in self.inexistentes:
            raise auth.UserNotFoundError("cuenta inexistente (prueba)")
        return _Cuenta(uid in self.deshabilitadas, self.revocadas_desde.get(uid, 0))


@pytest.fixture(autouse=True)
def cuentas(monkeypatch) -> CuentasFirebase:
    registro = CuentasFirebase()
    monkeypatch.setattr(auth.Client, "get_user", lambda _self, uid: registro.get_user(uid))
    return registro


@pytest.fixture
def verificador(certificados):
    v = VerificadorIdentityPlatform(PROYECTO)
    yield v
    v.cerrar()


def emitir(claves, *, clave: str = "buena", kid: str | None = KID, alg: str = "RS256", **claims) -> str:
    ahora = int(time.time())
    base = {"iss": EMISOR, "aud": PROYECTO, "sub": "uid-prueba", "iat": ahora - 10, "exp": ahora + 3600,
            # C5: por defecto, un inicio de sesión completado con TOTP.
            "auth_time": ahora - 20,
            "firebase": {"sign_in_provider": "password", "sign_in_second_factor": "totp"}}
    for nombre, valor in claims.items():
        if valor is _OMITIR:
            base.pop(nombre, None)
        else:
            base[nombre] = valor
    cabecera = {"kid": kid} if kid else {}
    return jwt.encode(base, claves[clave][0], algorithm=alg, headers=cabecera)


_OMITIR = object()


def _b64(datos: bytes) -> str:
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode()


def token_sin_firma_rs256(cabecera: dict, claims: dict, secreto: bytes | None = None) -> str:
    """Construye a mano tokens con alg none o HS256 (ataques clásicos)."""
    parte = f"{_b64(json.dumps(cabecera).encode())}.{_b64(json.dumps(claims).encode())}"
    if secreto is None:
        return parte + "."
    return parte + "." + _b64(hmac.new(secreto, parte.encode(), hashlib.sha256).digest())


def claims_validos(**cambios) -> dict:
    ahora = int(time.time())
    return {"iss": EMISOR, "aud": PROYECTO, "sub": "uid-prueba", "iat": ahora - 10, "exp": ahora + 3600,
            "auth_time": ahora - 20, **cambios}


# ----------------------------------------------------------------- token válido


def test_token_valido_aceptado_por_el_sdk_oficial(verificador, claves, certificados):
    identidad = verificador.verificar(emitir(claves, firebase={"sign_in_provider": "password",
                                                                "sign_in_second_factor": "totp"}))
    assert isinstance(identidad, IdentidadVerificada)
    assert identidad.uid == "uid-prueba"
    assert identidad.autenticado_en and identidad.emitido_en and identidad.expira_en
    assert identidad.segundo_factor == "totp"
    assert dict(identidad.claims_adicionales) == {"sign_in_provider": "password"}
    # Solo se consultó el endpoint oficial de certificados de los ID tokens.
    assert set(certificados.urls) == {_token_gen.ID_TOKEN_CERT_URI}


# ----------------------------------------------------------------- firma y algoritmo


def test_firma_de_otra_clave_con_el_mismo_kid(verificador, claves):
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves, clave="ajena"))


def test_kid_desconocido(verificador, claves):
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves, kid="kid-desconocido"))


def test_sin_kid(verificador, claves):
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves, kid=None))


def test_alg_none(verificador):
    with pytest.raises(TokenRechazado):
        verificador.verificar(token_sin_firma_rs256({"alg": "none", "kid": KID, "typ": "JWT"}, claims_validos()))


def test_hs256_firmado_con_el_certificado_publico(verificador, claves):
    """Confusión de algoritmo: HMAC usando la clave pública como secreto."""
    token = token_sin_firma_rs256({"alg": "HS256", "kid": KID, "typ": "JWT"}, claims_validos(),
                                  secreto=claves["buena"][1].encode())
    with pytest.raises(TokenRechazado):
        verificador.verificar(token)


def test_rs512_no_admitido(verificador, claves):
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves, alg="RS512"))


def test_contenido_alterado_tras_firmar(verificador, claves):
    cabecera, _, firma = emitir(claves).split(".")
    alterado = _b64(json.dumps(claims_validos(sub="t-admin")).encode())
    with pytest.raises(TokenRechazado):
        verificador.verificar(f"{cabecera}.{alterado}.{firma}")


@pytest.mark.parametrize("token", ["abc", "a.b.c", "a.b", "eyJ.eyJ.x", "....", _b64(b"[1]") + "." + _b64(b"[2]") + ".x"])
def test_tokens_malformados(verificador, token):
    with pytest.raises(TokenRechazado):
        verificador.verificar(token)


# ----------------------------------------------------------------- claims


def test_token_vencido(verificador, claves):
    ahora = int(time.time())
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves, iat=ahora - 7200, auth_time=ahora - 7200, exp=ahora - 60))


def test_aud_de_otro_proyecto(verificador, claves):
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves, aud=OTRO_PROYECTO))


@pytest.mark.parametrize("iss", [f"https://securetoken.google.com/{OTRO_PROYECTO}", "https://accounts.google.com",
                                 f"http://securetoken.google.com/{PROYECTO}", _OMITIR])
def test_iss_incorrecto(verificador, claves, iss):
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves, iss=iss))


def test_token_de_otro_proyecto_completo(verificador, claves):
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves, aud=OTRO_PROYECTO, iss=f"https://securetoken.google.com/{OTRO_PROYECTO}"))


@pytest.mark.parametrize("sub", ["", "x" * 129, 12345, None, _OMITIR, " uid-con-espacios "])
def test_sub_vacio_o_invalido(verificador, claves, sub):
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves, sub=sub))


def test_iat_futuro(verificador, claves):
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves, iat=int(time.time()) + 600))


@pytest.mark.parametrize("auth_time", [int(time.time()) + 600, _OMITIR, "ayer", True])
def test_auth_time_futuro_ausente_o_no_numerico(verificador, claves, auth_time):
    """El SDK no valida auth_time; lo hace el verificador (requisito de Firebase)."""
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves, auth_time=auth_time))


def test_tolerancia_de_reloj_pequena(verificador, claves):
    ahora = int(time.time())
    assert verificador.verificar(emitir(claves, iat=ahora + 2, auth_time=ahora + 2)).uid == "uid-prueba"


def test_token_de_tenant_rechazado(verificador, claves):
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves, firebase={"sign_in_provider": "password", "tenant": "t-1"}))


def test_custom_token_rechazado(verificador, claves):
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves, aud=_token_gen.FIREBASE_AUDIENCE))


# ----------------------------------------------------------------- proveedor de certificados


@pytest.mark.parametrize("modo", ["http_500", "caida"])
def test_fallo_temporal_de_certificados_no_es_un_rechazo(verificador, claves, certificados, modo):
    certificados.modo = modo
    with pytest.raises(ProveedorCertificadosNoDisponible):
        verificador.verificar(emitir(claves))


# ----------------------------------------------------------------- emulador


def test_emulador_bloqueado_al_construir(monkeypatch, certificados):
    monkeypatch.setenv(VARIABLE_EMULADOR_AUTH, "127.0.0.1:9099")
    with pytest.raises(ConfiguracionVerificadorInvalida, match=VARIABLE_EMULADOR_AUTH):
        VerificadorIdentityPlatform(PROYECTO)


def test_emulador_definido_despues_del_arranque_bloquea_cada_verificacion(monkeypatch, certificados, claves):
    """Con el emulador, el SDK acepta tokens SIN firma: se demuestra el riesgo y
    que el verificador real lo impide antes de llamar al SDK."""
    v = VerificadorIdentityPlatform(PROYECTO)
    sin_firma = token_sin_firma_rs256({"alg": "none", "typ": "JWT"}, claims_validos(sub="t-admin"))
    try:
        monkeypatch.setenv(VARIABLE_EMULADOR_AUTH, "127.0.0.1:9099")
        assert auth.verify_id_token(sin_firma, app=v._app)["uid"] == "t-admin"  # el riesgo real del SDK
        for token in (sin_firma, emitir(claves)):
            with pytest.raises(VerificadorNoOperativo):
                v.verificar(token)
        monkeypatch.setenv(VARIABLE_EMULADOR_AUTH, "")  # definida aunque vacía: también se bloquea
        with pytest.raises(VerificadorNoOperativo):
            v.verificar(emitir(claves))
    finally:
        v.cerrar()


# ----------------------------------------------------------------- configuración y credenciales


def test_sin_adc_fallo_cerrado(monkeypatch, certificados):
    def _sin_adc(*_a, **_k):
        raise google.auth.exceptions.DefaultCredentialsError("sin ADC (prueba)")

    monkeypatch.setattr(google.auth, "default", _sin_adc)
    with pytest.raises(ConfiguracionVerificadorInvalida, match="Application Default Credentials"):
        VerificadorIdentityPlatform(PROYECTO)


@pytest.mark.parametrize("proyecto", ["", "  ", None])
def test_sin_proyecto_fallo_cerrado(proyecto):
    with pytest.raises(ConfiguracionVerificadorInvalida):
        VerificadorIdentityPlatform(proyecto)  # type: ignore[arg-type]


def test_no_toca_la_app_por_defecto_de_firebase(verificador):
    assert firebase_admin._DEFAULT_APP_NAME not in firebase_admin._apps


def test_revocacion_comprobada_en_identity_platform(verificador, claves, cuentas):
    """C6: check_revoked=True. Se consulta la cuenta del uid del token."""
    verificador.verificar(emitir(claves))
    assert cuentas.consultas == ["uid-prueba"]


def test_token_revocado_rechazado(verificador, claves, cuentas):
    ahora = int(time.time())
    cuentas.revocadas_desde["uid-prueba"] = (ahora - 5) * 1000  # revocado después del iat
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves, iat=ahora - 10))
    # Un token emitido después de la revocación (nuevo inicio de sesión) sí vale.
    verificador.verificar(emitir(claves, iat=ahora - 1, auth_time=ahora - 1))


@pytest.mark.parametrize("estado", ["deshabilitada", "inexistente"])
def test_cuenta_deshabilitada_o_inexistente_rechazada(verificador, claves, cuentas, estado):
    (cuentas.deshabilitadas if estado == "deshabilitada" else cuentas.inexistentes).add("uid-prueba")
    with pytest.raises(TokenRechazado):
        verificador.verificar(emitir(claves))


def test_identity_platform_no_disponible_no_es_un_rechazo(verificador, claves, cuentas):
    cuentas.caida = True
    with pytest.raises(Exception) as error:
        verificador.verificar(emitir(claves))
    assert not isinstance(error.value, TokenRechazado)


# ================================================================= integración con la API


def settings_ip(base: Settings, **cambios) -> Settings:
    valores = {"database_url": base.database_url, "chain_timezone": base.chain_timezone, "environment": "test",
               "auth_mode": "identity_platform", "gcp_project_id": PROYECTO,
               "lock_timeout_ms": base.lock_timeout_ms, **cambios}
    return Settings(_env_file=None, **valores)  # type: ignore[call-arg]


@pytest.fixture
def cliente_real(settings, engine, certificados, datos: Datos):
    """create_app construye internamente el verificador real (sin inyección)."""
    app = create_app(settings_ip(settings))
    assert type(app.state.verificador_token) is VerificadorIdentityPlatform
    with TestClient(app, base_url=URL_BASE) as cliente:
        yield cliente
    app.state.verificador_token.cerrar()
    app.state.engine.dispose()


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_api_con_verificador_real_resuelve_rol_y_sede(cliente_real, claves, datos: Datos):
    admin = abrir_sesion(cliente_real, emitir(claves, sub=datos.admin.uid))
    op = abrir_sesion(cliente_real, emitir(claves, sub=datos.op_centro.uid))
    assert cliente_real.get("/sedes", headers=admin).status_code == 200
    assert cliente_real.get(f"/sedes/{datos.centro}/inventario", headers=op).status_code == 200
    r = cliente_real.get(f"/sedes/{datos.norte}/inventario", headers=op)
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO", r.text
    assert cliente_real.get(f"/sedes/{datos.norte}/inventario", headers=admin).status_code == 200


def test_api_token_invalido_o_de_otro_proyecto_401(cliente_real, claves, datos: Datos):
    ahora = int(time.time())
    for token in (emitir(claves, sub=datos.admin.uid, clave="ajena"),
                  emitir(claves, sub=datos.admin.uid, aud=OTRO_PROYECTO),
                  emitir(claves, sub=datos.admin.uid, iat=ahora - 7200, auth_time=ahora - 7200, exp=ahora - 60)):
        r = cliente_real.post("/sesiones", headers=bearer(token))
        assert r.status_code == 401 and r.headers["www-authenticate"] == 'Bearer error="invalid_token"'


def test_api_usuario_desconocido_o_inactivo_401(cliente_real, claves, datos: Datos, factory):
    r = cliente_real.post("/sesiones", headers=bearer(emitir(claves, sub="uid-sin-usuario")))
    assert r.status_code == 401
    token = emitir(claves, sub=datos.op_norte.uid)
    sesion = abrir_sesion(cliente_real, token)
    assert cliente_real.get("/sedes", headers=sesion).status_code == 200
    with factory() as session, session.begin():
        session.execute(update(Usuario).where(Usuario.uid_externo == datos.op_norte.uid).values(activo=False))
    assert cliente_real.get("/sedes", headers=sesion).status_code == 401
    assert cliente_real.post("/sesiones", headers=bearer(token)).status_code == 401


def test_api_token_revocado_o_cuenta_deshabilitada_no_crea_sesion(cliente_real, claves, datos: Datos, cuentas):
    ahora = int(time.time())
    cuentas.revocadas_desde[datos.admin.uid] = (ahora - 5) * 1000
    r = cliente_real.post("/sesiones", headers=bearer(emitir(claves, sub=datos.admin.uid, iat=ahora - 10)))
    assert r.status_code == 401 and r.headers["www-authenticate"] == 'Bearer error="invalid_token"'
    cuentas.deshabilitadas.add(datos.op_centro.uid)
    assert cliente_real.post("/sesiones", headers=bearer(emitir(claves, sub=datos.op_centro.uid))).status_code == 401
    cuentas.caida = True
    r = cliente_real.post("/sesiones", headers=bearer(emitir(claves, sub=datos.op_norte.uid)))
    assert r.status_code == 503 and r.json()["codigo"] == "AUTENTICACION_NO_DISPONIBLE"


def test_api_x_usuario_uid_no_sirve_con_el_verificador_real(cliente_real, claves, datos: Datos):
    assert cliente_real.get("/sedes", headers={"X-Usuario-Uid": datos.admin.uid}).status_code == 401
    op = abrir_sesion(cliente_real, emitir(claves, sub=datos.op_centro.uid))
    r = cliente_real.get(f"/sedes/{datos.norte}/inventario",
                         headers={**op, "X-Usuario-Uid": datos.admin.uid})
    # Manda el token del operador, no la cabecera.
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO", r.text


def test_api_fallo_de_certificados_503(cliente_real, claves, certificados, datos: Datos):
    certificados.modo = "caida"
    r = cliente_real.post("/sesiones", headers=bearer(emitir(claves, sub=datos.admin.uid)))
    assert r.status_code == 503 and r.json()["codigo"] == "AUTENTICACION_NO_DISPONIBLE"


def test_api_emulador_tras_el_arranque_503(cliente_real, claves, datos: Datos, monkeypatch):
    monkeypatch.setenv(VARIABLE_EMULADOR_AUTH, "127.0.0.1:9099")
    sin_firma = token_sin_firma_rs256({"alg": "none", "typ": "JWT"}, claims_validos(sub=datos.admin.uid))
    assert cliente_real.post("/sesiones", headers=bearer(sin_firma)).status_code == 503


def test_api_ningun_token_en_respuestas_ni_registros(cliente_real, claves, certificados, datos: Datos, caplog):
    caplog.set_level(logging.DEBUG)
    tokens = [emitir(claves, sub=datos.admin.uid, clave="ajena"), emitir(claves, sub="uid-sin-usuario"),
              emitir(claves, sub=datos.admin.uid, aud=OTRO_PROYECTO)]
    for token in tokens:
        r = cliente_real.post("/sesiones", headers=bearer(token))
        assert token not in r.text and all(token not in v for v in r.headers.values())
    certificados.modo = "http_500"
    r = cliente_real.post("/sesiones", headers=bearer(tokens[0]))
    assert r.status_code == 503 and tokens[0] not in r.text
    for token in tokens:
        assert token not in caplog.text
        assert token.split(".")[2] not in caplog.text  # ni siquiera la firma


# ----------------------------------------------------------------- selección del verificador


def test_create_app_rechaza_emulador_configurado(settings, certificados):
    with pytest.raises(AutenticacionNoDisponible, match=VARIABLE_EMULADOR_AUTH):
        create_app(settings_ip(settings, environment="local", firebase_auth_emulator_host="127.0.0.1:9099"))


def test_create_app_rechaza_emulador_en_el_proceso(settings, certificados, monkeypatch):
    monkeypatch.setenv(VARIABLE_EMULADOR_AUTH, "127.0.0.1:9099")
    with pytest.raises(AutenticacionNoDisponible, match=VARIABLE_EMULADOR_AUTH):
        create_app(settings_ip(settings, environment="local"))


class _Arbitrario:
    es_simulado = False

    def verificar(self, token: str) -> IdentidadVerificada:
        return IdentidadVerificada(uid="t-admin")


class _SubclaseDelReal(VerificadorIdentityPlatform):
    def verificar(self, token: str) -> IdentidadVerificada:
        return IdentidadVerificada(uid="t-admin")


@pytest.mark.parametrize("entorno", ["test", "local", "cloud"])
def test_objeto_arbitrario_no_simulado_rechazado(settings, entorno):
    with pytest.raises(AutenticacionNoDisponible, match="Solo se admite el verificador real"):
        create_app(settings_ip(settings, environment=entorno), verificador=_Arbitrario())


def test_subclase_del_verificador_real_rechazada(settings, certificados):
    sub = _SubclaseDelReal(PROYECTO)
    try:
        for entorno in ("test", "cloud"):
            with pytest.raises(AutenticacionNoDisponible):
                create_app(settings_ip(settings, environment=entorno), verificador=sub)
    finally:
        sub.cerrar()


def test_simulador_rechazado_en_cloud(settings, monkeypatch):
    with pytest.raises(AutenticacionNoDisponible):
        create_app(settings_ip(settings, environment="cloud"), verificador=VerificadorSimulado({}))
    monkeypatch.setenv("K_SERVICE", "api")
    with pytest.raises(AutenticacionNoDisponible):
        create_app(settings_ip(settings), verificador=VerificadorSimulado({}))


def test_verificador_real_inyectado_se_acepta_en_cloud(settings, verificador):
    app = create_app(settings_ip(settings, environment="cloud"), verificador=verificador)
    assert app.state.verificador_token is verificador
    app.state.engine.dispose()


def test_verificador_real_de_otro_proyecto_rechazado(settings, certificados):
    otro = VerificadorIdentityPlatform(OTRO_PROYECTO)
    try:
        with pytest.raises(AutenticacionNoDisponible, match="GCP_PROJECT_ID"):
            create_app(settings_ip(settings, environment="cloud"), verificador=otro)
    finally:
        otro.cerrar()


def test_cloud_sin_adc_no_arranca(settings, monkeypatch):
    def _sin_adc(*_a, **_k):
        raise google.auth.exceptions.DefaultCredentialsError("sin ADC (prueba)")

    monkeypatch.setattr(google.auth, "default", _sin_adc)
    monkeypatch.setenv("K_SERVICE", "api")
    with pytest.raises(AutenticacionNoDisponible, match="Application Default Credentials"):
        create_app(settings_ip(settings, environment="cloud"))
