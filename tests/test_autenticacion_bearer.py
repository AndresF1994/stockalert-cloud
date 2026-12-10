"""Fase 3, C3: adaptador de autenticación Authorization: Bearer.

Usa verificadores simulados (tests/verificador_simulado.py) inyectados de forma
explícita en create_app, con ENVIRONMENT=test. No hay validación criptográfica:
eso es C4. Desde C6 el Bearer solo se acepta en POST /sesiones; los endpoints
de negocio usan la sesión de servidor creada con él.
"""

import logging
import re
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from app.core import config
from app.core.config import VARIABLE_EMULADOR_AUTH, VARIABLES_CLOUD_RUN, Settings
from app.core.seguridad import (
    LONGITUD_MAXIMA_TOKEN,
    CredencialesBearerInvalidas,
    IdentidadVerificada,
    extraer_token_bearer,
)
from app.main import AutenticacionNoDisponible, create_app
from app.models import Usuario
from tests.conftest import Datos
from tests.sesiones_ayuda import URL_BASE, abrir_sesion, identidad
from tests.verificador_simulado import (
    VerificadorConFalloInterno,
    VerificadorQueRechazaConToken,
    VerificadorSimulado,
    VerificadorSinContrato,
)

PROYECTO = "stockalert-test-123"
RAIZ = Path(__file__).resolve().parent.parent

# Tokens opacos de prueba (forma de JWT, sin significado criptográfico).
T_ADMIN = "eyJ0ZXN0.YWRtaW4.firma-admin"
T_OP_CENTRO = "eyJ0ZXN0.Y2VudHJv.firma-centro"
T_OP_NORTE = "eyJ0ZXN0.bm9ydGU.firma-norte"
T_DESCONOCIDO = "eyJ0ZXN0.ZGVzY29ub2NpZG8.firma-x"
T_RECHAZADO = "eyJ0ZXN0.cmVjaGF6YWRv.firma-mala"


@pytest.fixture(autouse=True)
def _entorno_limpio(monkeypatch):
    for nombre in (*VARIABLES_CLOUD_RUN, VARIABLE_EMULADOR_AUTH, "AUTH_MODE", "ENVIRONMENT", "GCP_PROJECT_ID"):
        monkeypatch.delenv(nombre, raising=False)


def settings_ip(base: Settings, **cambios) -> Settings:
    valores = {"database_url": base.database_url, "chain_timezone": base.chain_timezone,
               "environment": "test", "auth_mode": "identity_platform", "gcp_project_id": PROYECTO,
               "lock_timeout_ms": base.lock_timeout_ms, **cambios}
    return Settings(_env_file=None, **valores)  # type: ignore[call-arg]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def verificador(datos: Datos) -> VerificadorSimulado:
    return VerificadorSimulado({
        # C5: identidades con MFA TOTP completado; la política MFA se prueba en test_mfa_totp.py.
        # C6: además, autenticación reciente (auth_time) para poder crear la sesión.
        T_ADMIN: identidad(datos.admin.uid),
        T_OP_CENTRO: identidad(datos.op_centro.uid),
        T_OP_NORTE: identidad(datos.op_norte.uid),
        T_DESCONOCIDO: identidad("uid-que-no-existe-en-postgresql"),
    })


@pytest.fixture
def cliente_ip(settings: Settings, engine, verificador):
    app = create_app(settings_ip(settings), verificador=verificador)
    with TestClient(app, base_url=URL_BASE) as cliente:
        yield cliente
    app.state.engine.dispose()


def crear(cliente, cabeceras):  # type: ignore[no-untyped-def]
    """C6: el adaptador Bearer se ejerce en POST /sesiones."""
    return cliente.post("/sesiones", headers=cabeceras)


def assert_401(r, error: str | None = "invalid_token") -> None:
    assert r.status_code == 401, r.text
    assert r.json()["codigo"] == "NO_AUTENTICADO"
    esperado = "Bearer" if error is None else f'Bearer error="{error}"'
    assert r.headers["www-authenticate"] == esperado


# --------------------------------------------------------- identidad válida


def test_bearer_valido_resuelve_usuario_y_respeta_rol_y_sede(cliente_ip, datos: Datos, verificador):
    admin, op = abrir_sesion(cliente_ip, T_ADMIN), abrir_sesion(cliente_ip, T_OP_CENTRO)
    assert cliente_ip.get("/sedes", headers=admin).status_code == 200
    # C1 intacto: el operador solo consulta el detalle de su sede; el admin, todas.
    assert cliente_ip.get(f"/sedes/{datos.centro}/inventario", headers=op).status_code == 200
    r = cliente_ip.get(f"/sedes/{datos.norte}/inventario", headers=op)
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO"
    for sede in (datos.centro, datos.norte, datos.sur):
        assert cliente_ip.get(f"/sedes/{sede}/inventario", headers=admin).status_code == 200
    # El token solo se verificó al crear la sesión.
    assert verificador.tokens_recibidos.count(T_OP_CENTRO) == 1


def test_bearer_valido_en_escrituras_con_permisos_por_sede(cliente_ip, datos: Datos):
    op = abrir_sesion(cliente_ip, T_OP_CENTRO)
    cuerpo = {"lineas": [{"presentacion_id": datos.acetaminofen, "fabricante_id": datos.fab_alfa,
                          "numero_lote": "C3", "fecha_vencimiento": "2099-01-01", "cantidad": 2}]}
    propia = cliente_ip.post(f"/sedes/{datos.centro}/entradas", json=cuerpo,
                             headers={**op, "Idempotency-Key": uuid.uuid4().hex})
    assert propia.status_code == 201, propia.text
    ajena = cliente_ip.post(f"/sedes/{datos.norte}/entradas", json=cuerpo,
                            headers={**op, "Idempotency-Key": uuid.uuid4().hex})
    assert ajena.status_code == 403 and ajena.json()["codigo"] == "PERMISO_DENEGADO", ajena.text


def test_reglas_de_reserva_se_mantienen_con_bearer(cliente_ip, datos: Datos):
    """D2: el administrador no crea reservas, también autenticado por Bearer."""
    r = cliente_ip.post("/reservas", json={"sede_recogida_id": datos.norte, "presentacion_id": datos.acetaminofen,
                                           "cantidad": 1},
                        headers={**abrir_sesion(cliente_ip, T_ADMIN), "Idempotency-Key": uuid.uuid4().hex})
    # Debe ser el 403 de la regla D2, no un rechazo de autenticación o de MFA.
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO", r.text


def test_esquema_bearer_sin_distinguir_mayusculas(cliente_ip):
    assert crear(cliente_ip, {"Authorization": f"bearer {T_ADMIN}"}).status_code == 201
    assert crear(cliente_ip, {"Authorization": f"BEARER {T_ADMIN}"}).status_code == 201


# --------------------------------------------------------- rechazos 401


def test_sin_authorization_responde_401_bearer(cliente_ip):
    assert_401(crear(cliente_ip, {}), error=None)


@pytest.mark.parametrize("valor", ["", " ", "Bearer", "Bearer ", "Bearer  ", "Bearer\t"])
def test_bearer_vacio_responde_401(cliente_ip, valor):
    assert_401(crear(cliente_ip, {"Authorization": valor}), error="invalid_request")


@pytest.mark.parametrize("valor", [
    f"Basic {T_ADMIN}",
    f"Token {T_ADMIN}",
    f"Bearer  {T_ADMIN}",           # doble espacio
    f"Bearer {T_ADMIN} extra",      # más de un token
    f" Bearer {T_ADMIN}",           # espacio inicial
    f"Bearer {T_ADMIN} ",           # espacio final
    "Bearer abc=def",               # '=' solo al final (b64token)
    "Bearer abc,def",               # carácter no permitido
    "Bearer abc\"def",
    f"Bearer{T_ADMIN}",             # sin separador
    T_ADMIN,                        # sin esquema
    "Bearer " + "a" * (LONGITUD_MAXIMA_TOKEN + 1),
])
def test_bearer_malformado_responde_401(cliente_ip, valor, verificador):
    assert_401(crear(cliente_ip, {"Authorization": valor}), error="invalid_request")
    assert verificador.tokens_recibidos == []  # ni siquiera llega al verificador


def test_authorization_duplicado_responde_401(cliente_ip, verificador):
    r = cliente_ip.post("/sesiones", headers=[("Authorization", f"Bearer {T_ADMIN}"),
                                              ("Authorization", f"Bearer {T_OP_CENTRO}")])
    assert_401(r, error="invalid_request")
    assert verificador.tokens_recibidos == []


def test_token_rechazado_por_el_verificador_responde_401(cliente_ip, verificador):
    assert_401(crear(cliente_ip, bearer(T_RECHAZADO)))
    assert verificador.tokens_recibidos == [T_RECHAZADO]


def test_uid_verificado_inexistente_en_postgresql_responde_401(cliente_ip):
    r = crear(cliente_ip, bearer(T_DESCONOCIDO))
    assert_401(r)
    assert "uid-que-no-existe" not in r.text


def test_usuario_inactivo_responde_401(cliente_ip, factory, datos: Datos):
    sesion = abrir_sesion(cliente_ip, T_OP_NORTE)
    assert cliente_ip.get("/sedes", headers=sesion).status_code == 200
    with factory() as session, session.begin():
        session.execute(update(Usuario).where(Usuario.uid_externo == datos.op_norte.uid).values(activo=False))
    # La sesión ya abierta deja de servir y no se puede crear otra.
    r = cliente_ip.get("/sedes", headers=sesion)
    assert r.status_code == 401 and r.json()["codigo"] == "NO_AUTENTICADO", r.text
    assert_401(crear(cliente_ip, bearer(T_OP_NORTE)))


def test_usuario_sin_rol_responde_401(settings, engine, factory, datos: Datos):
    with factory() as session, session.begin():
        session.add(Usuario(uid_externo="t-sin-rol", nombre_visible="Sin rol"))
    app = create_app(settings_ip(settings),
                     verificador=VerificadorSimulado({"tok.sin.rol": identidad("t-sin-rol")}))
    with TestClient(app, base_url=URL_BASE) as cliente:
        assert_401(crear(cliente, bearer("tok.sin.rol")))
    app.state.engine.dispose()


# ------------------------------------------------- sin suplantación por cabecera


def test_x_usuario_uid_sin_bearer_no_autentica(cliente_ip, datos: Datos, verificador):
    assert_401(crear(cliente_ip, {"X-Usuario-Uid": datos.admin.uid}), error=None)
    r = cliente_ip.get("/sedes", headers={"X-Usuario-Uid": datos.admin.uid})
    assert r.status_code == 401 and r.json()["codigo"] == "SESION_INVALIDA"
    assert verificador.tokens_recibidos == []


def test_bearer_no_autentica_endpoints_de_negocio(cliente_ip, verificador):
    """C6: un Bearer válido no sustituye a la sesión (no eludiría la inactividad)."""
    r = cliente_ip.get("/sedes", headers=bearer(T_ADMIN))
    assert r.status_code == 401 and r.json()["codigo"] == "SESION_INVALIDA"
    assert verificador.tokens_recibidos == []


def test_x_usuario_uid_junto_a_bearer_se_ignora(cliente_ip, datos: Datos):
    """La sesión del operador de Centro manda; la cabecera del admin no eleva privilegios."""
    cabeceras = {**abrir_sesion(cliente_ip, T_OP_CENTRO), "X-Usuario-Uid": datos.admin.uid}
    assert cliente_ip.get(f"/sedes/{datos.centro}/inventario", headers=cabeceras).status_code == 200
    r = cliente_ip.get(f"/sedes/{datos.norte}/inventario", headers=cabeceras)
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO", r.text


def test_x_usuario_uid_con_token_rechazado_no_autentica(cliente_ip, datos: Datos):
    assert_401(crear(cliente_ip, {**bearer(T_RECHAZADO), "X-Usuario-Uid": datos.admin.uid}))


# ------------------------------------------------- tokens fuera de respuestas y registros


def test_ningun_token_en_respuestas_ni_registros(settings, engine, datos: Datos, caplog):
    secreto = "eyJzZWNyZXRv.c2VjcmV0by11bmljbw.firma-secreta-7f3a"
    caplog.set_level(logging.DEBUG)
    casos = [
        (VerificadorSimulado({}), 401),                 # rechazado
        (VerificadorQueRechazaConToken(), 401),         # rechazo cuyo mensaje contiene el token
        (VerificadorConFalloInterno(), 503),            # excepción inesperada con el token
        (VerificadorSimulado({secreto: identidad("uid-inexistente")}), 401),
    ]
    for verificador, esperado in casos:
        app = create_app(settings_ip(settings), verificador=verificador)
        with TestClient(app, base_url=URL_BASE, raise_server_exceptions=True) as cliente:
            for cabeceras in (bearer(secreto), {**bearer(secreto), "X-Usuario-Uid": datos.admin.uid}):
                r = crear(cliente, cabeceras)
                assert r.status_code == esperado, (type(verificador).__name__, r.text)
                assert secreto not in r.text
                assert all(secreto not in v for v in r.headers.values())
        app.state.engine.dispose()
    assert secreto not in caplog.text


def test_fallo_interno_del_verificador_responde_503_generico(settings, engine, datos: Datos):
    app = create_app(settings_ip(settings), verificador=VerificadorConFalloInterno())
    with TestClient(app, base_url=URL_BASE) as cliente:
        r = crear(cliente, bearer(T_ADMIN))
    app.state.engine.dispose()
    assert r.status_code == 503
    assert r.json() == {"codigo": "AUTENTICACION_NO_DISPONIBLE",
                        "mensaje": "La verificación de identidad no está disponible.", "detalle": {}}


def test_verificador_que_no_devuelve_identidad_falla_cerrado(settings, engine, datos: Datos):
    app = create_app(settings_ip(settings), verificador=VerificadorSinContrato())
    with TestClient(app, base_url=URL_BASE) as cliente:
        assert crear(cliente, bearer(T_ADMIN)).status_code == 503
    app.state.engine.dispose()


# ------------------------------------------------- no se puede omitir el verificador


def test_sin_verificador_tras_crear_la_app_falla_cerrado(cliente_ip):
    cliente_ip.app.state.verificador_token = None
    assert_401(crear(cliente_ip, bearer(T_ADMIN)))


@pytest.fixture
def sin_adc(monkeypatch):
    """Simula la ausencia de Application Default Credentials (sin red ni GCP)."""
    import google.auth
    import google.auth.exceptions

    def _sin_adc(*_a, **_k):
        raise google.auth.exceptions.DefaultCredentialsError("sin ADC (prueba)")

    monkeypatch.setattr(google.auth, "default", _sin_adc)


def test_identity_platform_sin_verificador_operativo_no_arranca(settings, sin_adc):
    """C4: sin inyección se intenta construir el verificador real; sin ADC, fallo cerrado."""
    for entorno in ("local", "test", "cloud"):
        with pytest.raises(AutenticacionNoDisponible, match="verificador real"):
            create_app(settings_ip(settings, environment=entorno))


def test_arranque_desde_el_entorno_no_obtiene_un_simulador(monkeypatch, settings, sin_adc):
    """Ruta real de uvicorn --factory: create_app() sin argumentos solo puede
    construir el verificador real; ninguna variable de entorno habilita un
    simulador. Sin ADC, la API no arranca."""
    for nombre, valor in {"DATABASE_URL": settings.database_url, "CHAIN_TIMEZONE": settings.chain_timezone,
                          "AUTH_MODE": "identity_platform", "GCP_PROJECT_ID": PROYECTO, "ENVIRONMENT": "test",
                          "VERIFICADOR": "simulado", "AUTH_VERIFIER": "fake"}.items():
        monkeypatch.setenv(nombre, valor)
    monkeypatch.setattr(config.Settings, "model_config", {**config.Settings.model_config, "env_file": None})
    config.get_settings.cache_clear()
    try:
        with pytest.raises(AutenticacionNoDisponible, match="verificador real"):
            create_app()
    finally:
        config.get_settings.cache_clear()


# ------------------------------------------------- simulador solo en pruebas aisladas


@pytest.mark.parametrize("entorno", ["local", "cloud"])
def test_verificador_simulado_rechazado_fuera_de_test(settings, entorno):
    with pytest.raises(AutenticacionNoDisponible, match="simulado"):
        create_app(settings_ip(settings, environment=entorno), verificador=VerificadorSimulado({}))


@pytest.mark.parametrize("variable", VARIABLES_CLOUD_RUN)
def test_verificador_simulado_rechazado_en_cloud_run(settings, monkeypatch, variable):
    monkeypatch.setenv(variable, "x")
    with pytest.raises(AutenticacionNoDisponible, match="simulado"):
        create_app(settings_ip(settings), verificador=VerificadorSimulado({}))


def test_modo_dev_no_admite_verificador(settings):
    with pytest.raises(AutenticacionNoDisponible, match="dev"):
        create_app(settings, verificador=VerificadorSimulado({}))


class _SinMarca:
    def verificar(self, token: str) -> IdentidadVerificada:
        return IdentidadVerificada(uid="t-admin")


class _MarcaNoBooleana:
    es_simulado = "no"

    def verificar(self, token: str) -> IdentidadVerificada:
        return IdentidadVerificada(uid="t-admin")


@pytest.mark.parametrize("objeto", [object(), _SinMarca(), _MarcaNoBooleana()])
def test_verificador_sin_contrato_no_arranca(settings, objeto):
    with pytest.raises(AutenticacionNoDisponible, match="contrato"):
        create_app(settings_ip(settings), verificador=objeto)  # type: ignore[arg-type]


def test_el_codigo_de_la_api_no_contiene_simuladores():
    """El simulador solo existe en tests/ (fuera de la imagen Docker) y app/
    no importa nada de tests/."""
    for ruta in (RAIZ / "app").rglob("*.py"):
        contenido = ruta.read_text(encoding="utf-8")
        assert "from tests" not in contenido and "import tests" not in contenido, ruta
        # Ninguna clase de app/ se declara simulada (asignación real, no texto en docstrings).
        assert not re.search(r"^\s*es_simulado\s*(:\s*bool\s*)?=\s*True\s*$", contenido, re.MULTILINE), ruta
    assert "COPY tests" not in (RAIZ / "Dockerfile").read_text(encoding="utf-8")


# ------------------------------------------------- modo dev sin cambios


def test_modo_dev_ignora_bearer_y_usa_la_cabecera(client, datos: Datos):
    assert client.get("/sedes", headers=bearer(T_ADMIN)).status_code == 401
    assert client.get("/sedes", headers={"X-Usuario-Uid": datos.admin.uid}).status_code == 200


# ------------------------------------------------- unidades


def test_identidad_verificada_valida_el_uid():
    for uid in ("", "   ", " t-admin", "t-admin ", "x" * 129):
        with pytest.raises(ValueError):
            IdentidadVerificada(uid=uid)
    identidad = IdentidadVerificada(uid="t-admin", claims_adicionales={"a": 1})
    with pytest.raises(TypeError):
        identidad.claims_adicionales["a"] = 2  # type: ignore[index]
    assert "token" not in {f for f in IdentidadVerificada.__dataclass_fields__}


def test_extraer_token_bearer():
    assert extraer_token_bearer(["Bearer abc.def-_~+/=="]) == "abc.def-_~+/=="
    for valores in ([], ["Bearer"], ["Bearer x", "Bearer y"], ["Bearer a b"]):
        with pytest.raises(CredencialesBearerInvalidas):
            extraer_token_bearer(valores)
