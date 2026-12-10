"""Fase 3, C2: configuración segura de la autenticación.

- AUTH_MODE=dev solo con ENVIRONMENT=local o test y fuera de Cloud Run.
- AUTH_MODE=identity_platform exige un GCP_PROJECT_ID real y bien formado.
- El emulador de Firebase Authentication nunca en la nube.
- Mientras C3 no implemente el verificador de ID tokens, la API no arranca en
  modo identity_platform y X-Usuario-Uid nunca sustituye al Bearer.

Los Settings se construyen sin leer el archivo .env local (_env_file=None) y
con el entorno del proceso controlado, para que el resultado no dependa de la
máquina que ejecuta las pruebas.
"""

import pytest

from app.core import config
from app.core.config import VARIABLE_EMULADOR_AUTH, VARIABLES_CLOUD_RUN, Settings
from app.main import AutenticacionNoDisponible, create_app
from tests.conftest import Datos, cabeceras

PROYECTO_VALIDO = "stockalert-cloud-123"
VARIABLES_CONTROLADAS = (*VARIABLES_CLOUD_RUN, VARIABLE_EMULADOR_AUTH, "AUTH_MODE", "ENVIRONMENT",
                         "GCP_PROJECT_ID")


@pytest.fixture(autouse=True)
def _entorno_limpio(monkeypatch):
    for nombre in VARIABLES_CONTROLADAS:
        monkeypatch.delenv(nombre, raising=False)


def crear(**valores) -> Settings:
    base = {"database_url": "postgresql+psycopg://u:p@localhost:5432/x_test", "chain_timezone": "America/Bogota"}
    return Settings(_env_file=None, **{**base, **valores})  # type: ignore[call-arg]


# ------------------------------------------------------------ AUTH_MODE=dev


@pytest.mark.parametrize("entorno", ["local", "test"])
def test_dev_permitido_en_local_y_test(entorno):
    assert crear(environment=entorno, auth_mode="dev").auth_mode == "dev"


def test_dev_es_el_valor_por_defecto_solo_valido_fuera_de_la_nube():
    assert crear().auth_mode == "dev"
    with pytest.raises(ValueError, match="AUTH_MODE=dev"):
        crear(environment="cloud")


@pytest.mark.parametrize("variable", VARIABLES_CLOUD_RUN)
@pytest.mark.parametrize("entorno", ["local", "test", "cloud"])
def test_dev_rechazado_con_cualquier_variable_de_cloud_run(monkeypatch, variable, entorno):
    monkeypatch.setenv(variable, "valor")
    with pytest.raises(ValueError, match="AUTH_MODE=dev"):
        crear(environment=entorno, auth_mode="dev")


def test_variable_de_cloud_run_vacia_tambien_cuenta(monkeypatch):
    monkeypatch.setenv("CLOUD_RUN_JOB", "")
    with pytest.raises(ValueError, match="CLOUD_RUN_JOB"):
        crear(auth_mode="dev")


def test_dev_rechazado_desde_variables_de_entorno(monkeypatch):
    """Mismo resultado cuando la configuración llega por variables (como en Cloud Run)."""
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "cloud")
    with pytest.raises(ValueError, match="AUTH_MODE=dev"):
        crear()


def test_modo_desconocido_rechazado():
    with pytest.raises(ValueError):
        crear(auth_mode="ninguno")


# ------------------------------------------------- AUTH_MODE=identity_platform


@pytest.mark.parametrize("entorno", ["local", "test", "cloud"])
def test_identity_platform_valido(entorno):
    s = crear(environment=entorno, auth_mode="identity_platform", gcp_project_id=PROYECTO_VALIDO)
    assert (s.auth_mode, s.gcp_project_id) == ("identity_platform", PROYECTO_VALIDO)


def test_identity_platform_valido_dentro_de_cloud_run(monkeypatch):
    monkeypatch.setenv("K_SERVICE", "stockalert-api")
    monkeypatch.setenv("CLOUD_RUN_JOB", "expirar-reservas")
    s = crear(environment="cloud", auth_mode="identity_platform", gcp_project_id=PROYECTO_VALIDO)
    assert s.auth_mode == "identity_platform"


@pytest.mark.parametrize("proyecto", [None, "", "   "])
def test_identity_platform_exige_proyecto(proyecto):
    with pytest.raises(ValueError, match="requiere GCP_PROJECT_ID"):
        crear(environment="cloud", auth_mode="identity_platform", gcp_project_id=proyecto)


@pytest.mark.parametrize("proyecto", [
    "abc12",            # 5 caracteres
    "a" * 31,           # 31 caracteres
    "1proyecto",        # empieza por dígito
    "proyecto-",        # termina en guion
    "Proyecto-Real",    # mayúsculas
    "mi_proyecto",      # guion bajo
    "proyecto real",    # espacio
    "https://x.com",    # no es un ID
])
def test_identity_platform_rechaza_formato_invalido(proyecto):
    with pytest.raises(ValueError, match="formato"):
        crear(environment="cloud", auth_mode="identity_platform", gcp_project_id=proyecto)


def test_proyecto_demo_del_emulador_solo_fuera_de_la_nube(monkeypatch):
    assert crear(environment="local", auth_mode="identity_platform", gcp_project_id="demo-stockalert")
    with pytest.raises(ValueError, match="demostración"):
        crear(environment="cloud", auth_mode="identity_platform", gcp_project_id="demo-stockalert")
    monkeypatch.setenv("K_SERVICE", "stockalert-api")
    with pytest.raises(ValueError, match="demostración"):
        crear(environment="local", auth_mode="identity_platform", gcp_project_id="demo-stockalert")


# ------------------------------------------------------------ emulador


def test_emulador_permitido_en_local():
    s = crear(environment="local", auth_mode="identity_platform", gcp_project_id="demo-stockalert",
              firebase_auth_emulator_host="127.0.0.1:9099")
    assert s.firebase_auth_emulator_host == "127.0.0.1:9099"


def test_emulador_rechazado_en_cloud_por_configuracion():
    with pytest.raises(ValueError, match=VARIABLE_EMULADOR_AUTH):
        crear(environment="cloud", auth_mode="identity_platform", gcp_project_id=PROYECTO_VALIDO,
              firebase_auth_emulator_host="127.0.0.1:9099")


def test_emulador_rechazado_en_cloud_por_variable_del_proceso(monkeypatch):
    monkeypatch.setenv(VARIABLE_EMULADOR_AUTH, "127.0.0.1:9099")
    with pytest.raises(ValueError, match=VARIABLE_EMULADOR_AUTH):
        crear(environment="cloud", auth_mode="identity_platform", gcp_project_id=PROYECTO_VALIDO)


def test_emulador_rechazado_dentro_de_cloud_run_aunque_environment_sea_local(monkeypatch):
    monkeypatch.setenv("CLOUD_RUN_EXECUTION", "expirar-reservas-abc")
    with pytest.raises(ValueError, match=VARIABLE_EMULADOR_AUTH):
        crear(environment="local", auth_mode="identity_platform", gcp_project_id=PROYECTO_VALIDO,
              firebase_auth_emulator_host="127.0.0.1:9099")


def test_errores_de_configuracion_no_exponen_valores():
    """El rechazo no debe copiar DATABASE_URL (con contraseña) en el mensaje."""
    with pytest.raises(ValueError) as error:
        crear(database_url="postgresql+psycopg://u:clave-secreta-xyz@localhost:5432/x_test", environment="cloud")
    assert "AUTH_MODE=dev" in str(error.value)
    assert "clave-secreta-xyz" not in str(error.value)
    assert "postgresql" not in str(error.value)


# ---------------------------------------------- arranque de la aplicación


def test_api_no_arranca_en_identity_platform_sin_verificador_real(monkeypatch):
    # C4: sin credenciales (ADC) el verificador real no se construye y la API
    # no arranca. Se simula la ausencia de ADC: no se consulta ningún servicio.
    import google.auth
    import google.auth.exceptions

    def _sin_adc(*_a, **_k):
        raise google.auth.exceptions.DefaultCredentialsError("sin ADC (prueba)")

    monkeypatch.setattr(google.auth, "default", _sin_adc)
    s = crear(environment="cloud", auth_mode="identity_platform", gcp_project_id=PROYECTO_VALIDO)
    with pytest.raises(AutenticacionNoDisponible, match="verificador real"):
        create_app(s)


def test_api_no_arranca_con_configuracion_cloud_insegura(monkeypatch):
    """Arranque real (create_app sin argumentos lee el entorno, como uvicorn
    --factory en Cloud Run): AUTH_MODE=dev dentro de un job de Cloud Run."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/x_test")
    monkeypatch.setenv("CHAIN_TIMEZONE", "America/Bogota")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("CLOUD_RUN_JOB", "expirar-reservas")
    monkeypatch.setattr(config.Settings, "model_config", {**config.Settings.model_config, "env_file": None})
    config.get_settings.cache_clear()
    try:
        with pytest.raises(ValueError, match="AUTH_MODE=dev"):
            create_app()
    finally:
        config.get_settings.cache_clear()


def test_cabecera_de_desarrollo_no_autentica_fuera_de_modo_dev(client, datos: Datos):
    """Defensa en profundidad: aunque una aplicación ya creada recibiera una
    configuración identity_platform, X-Usuario-Uid no identifica a nadie y un
    Bearer tampoco: desde C6 solo autentica la cookie de sesión de servidor."""
    assert client.get("/sedes", headers=cabeceras(datos.admin)).status_code == 200
    client.app.state.settings = crear(environment="test", auth_mode="identity_platform",
                                      gcp_project_id=PROYECTO_VALIDO)
    for cabecera in (cabeceras(datos.admin), {"Authorization": "Bearer token-cualquiera"},
                     {**cabeceras(datos.admin), "Authorization": "Bearer token-cualquiera"}):
        r = client.get("/sedes", headers=cabecera)
        assert r.status_code == 401, (cabecera, r.text)
        assert r.json()["codigo"] == "SESION_INVALIDA"
    r = client.post(f"/sedes/{datos.centro}/entradas", headers=cabeceras(datos.admin, "clave-c2-0001"),
                    json={"lineas": [{"presentacion_id": datos.acetaminofen, "fabricante_id": datos.fab_alfa,
                                      "numero_lote": "C2", "fecha_vencimiento": "2099-01-01", "cantidad": 1}]})
    assert r.status_code == 401, r.text
    assert client.get("/salud").status_code == 200
