"""Aplicación FastAPI de StockAlert Cloud."""

from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from sqlalchemy import text

from app.api.deps import CABECERA_CSRF, COOKIE_SESION, METODOS_SEGUROS
from app.api.manejadores import registrar_manejadores
from app.api.cliente_admin import ClienteAdministracion, ClienteAdministracionCloudRun
from app.api.routers import (administracion, alertas, catalogo, configuracion, disponibilidad, precios, reservas,
                             sedes, sesiones, usuario)
from app.api.seguridad_http import montar_frontend, registrar_cabeceras_seguridad, registrar_documentacion
from app.core.config import AUTH_MODE_DEV, AUTH_MODE_IDENTITY_PLATFORM, Settings, es_entorno_cloud, get_settings
from app.core.seguridad import VerificadorIdToken
from app.db.session import crear_engine, crear_session_factory


class AutenticacionNoDisponible(RuntimeError):
    """El modo de autenticación configurado no puede operar con seguridad."""


def exigir_autenticacion_operativa(
    settings: Settings, verificador: VerificadorIdToken | None
) -> VerificadorIdToken | None:
    """Decide, ANTES de crear la aplicación, qué verificador se usa. Devuelve
    None en modo dev.

    - AUTH_MODE=dev: no admite verificador (la identidad llega por X-Usuario-Uid
      y Settings ya prohíbe este modo en la nube).
    - AUTH_MODE=identity_platform:
      * sin inyección, se construye el verificador real
        (`VerificadorIdentityPlatform`: ADC + GCP_PROJECT_ID); si no puede
        construirse, la API no arranca (fallo cerrado);
      * se admite inyectar una instancia de esa clase exacta (no subclases);
      * cualquier otro objeto solo se admite si es un simulador declarado
        (`es_simulado = True`), con ENVIRONMENT=test y fuera de Cloud Run.
        `es_simulado = False` NO basta: un objeto arbitrario nunca se acepta."""
    if settings.auth_mode == AUTH_MODE_DEV:
        if verificador is not None:
            raise AutenticacionNoDisponible("AUTH_MODE=dev no usa verificador de ID tokens.")
        return None
    if settings.auth_mode != AUTH_MODE_IDENTITY_PLATFORM:  # defensa ante modos futuros
        raise AutenticacionNoDisponible(f"AUTH_MODE={settings.auth_mode} no está soportado.")

    # Importación diferida: el modo dev no carga firebase_admin.
    from app.core.identity_platform import (
        ConfiguracionVerificadorInvalida,
        VerificadorIdentityPlatform,
        construir_verificador,
    )

    if verificador is None:
        try:
            return construir_verificador(settings.gcp_project_id, settings.firebase_auth_emulator_host)
        except ConfiguracionVerificadorInvalida as error:
            raise AutenticacionNoDisponible(
                f"AUTH_MODE=identity_platform requiere un verificador real de ID tokens operativo: {error} "
                "La API no puede iniciarse en este modo."
            ) from None
    if type(verificador) is VerificadorIdentityPlatform:
        if settings.firebase_auth_emulator_host:
            raise AutenticacionNoDisponible("El verificador real no opera con el emulador de Authentication.")
        if verificador.proyecto != settings.gcp_project_id:
            raise AutenticacionNoDisponible("El verificador real no corresponde a GCP_PROJECT_ID.")
        return verificador
    if not isinstance(verificador, VerificadorIdToken) or not isinstance(verificador.es_simulado, bool):
        raise AutenticacionNoDisponible("El verificador no cumple el contrato VerificadorIdToken.")
    if verificador.es_simulado and settings.environment == "test" and not es_entorno_cloud(settings):
        return verificador
    raise AutenticacionNoDisponible(
        "Solo se admite el verificador real (VerificadorIdentityPlatform) o, con ENVIRONMENT=test fuera "
        "de Cloud Run, un verificador simulado de pruebas."
    )


# C8: rutas públicas aprobadas (sin credenciales). Cualquier otra ruta de la
# API depende de `obtener_actor`. /docs y /openapi.json también son públicas, y
# desde F5-1 los archivos estáticos del frontend en /app/ (fuera del OpenAPI).
# F5-2: GET /configuracion-frontend (configuración pública del SDK web; solo
# identity_platform).
RUTAS_PUBLICAS = frozenset({("GET", "/salud"), ("POST", "/sesiones"), ("GET", "/configuracion-frontend")})
CABECERA_UID_DEV = "X-Usuario-Uid"  # solo la declara `obtener_actor`
_ERROR = {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorLeer"}}}}


def _documentar_seguridad(app: FastAPI, settings: Settings) -> None:
    """C8: OpenAPI con los esquemas de seguridad reales y los errores 401/403.

    Una operación está protegida si declara la cabecera X-Usuario-Uid, que solo
    introduce la dependencia `obtener_actor` (las pruebas comprueban que este
    conjunto coincide con las rutas que responden 401 sin credenciales). En
    identity_platform esa cabecera se retira del documento: no autentica."""
    identity = settings.auth_mode == AUTH_MODE_IDENTITY_PLATFORM

    def generar() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        esquema = get_openapi(title=app.title, version=app.version, description=app.description, routes=app.routes)
        componentes = esquema.setdefault("components", {})
        if identity:
            componentes["securitySchemes"] = {
                "BearerIdToken": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT",
                                  "description": "ID token de Identity Platform con MFA TOTP y autenticación "
                                                 "reciente. Solo en POST /sesiones."},
                "CookieSesion": {"type": "apiKey", "in": "cookie", "name": COOKIE_SESION,
                                 "description": "Sesión de servidor (HttpOnly, Secure, SameSite=Strict); "
                                                "inactividad máxima de 15 minutos."},
                "CsrfToken": {"type": "apiKey", "in": "header", "name": CABECERA_CSRF,
                              "description": "Token CSRF de la sesión; obligatorio en POST, PUT, PATCH y DELETE."},
            }
        else:
            componentes["securitySchemes"] = {
                "UidDesarrollo": {"type": "apiKey", "in": "header", "name": CABECERA_UID_DEV,
                                  "description": "Solo AUTH_MODE=dev (local y pruebas)."},
            }
        for ruta, operaciones in esquema.get("paths", {}).items():
            for metodo, operacion in operaciones.items():
                parametros = operacion.get("parameters", [])
                protegida = any(p.get("in") == "header" and p.get("name") == CABECERA_UID_DEV for p in parametros)
                respuestas = operacion.setdefault("responses", {})
                if (metodo.upper(), ruta) in RUTAS_PUBLICAS:
                    operacion["security"] = [{"BearerIdToken": []}] if identity and ruta == "/sesiones" else []
                    continue
                if not protegida:
                    operacion["security"] = []
                    continue
                if identity:
                    restantes = [p for p in parametros if p.get("name") != CABECERA_UID_DEV]
                    if restantes:
                        operacion["parameters"] = restantes
                    else:
                        operacion.pop("parameters", None)
                    requisito = {"CookieSesion": []}
                    if metodo.upper() not in METODOS_SEGUROS:
                        requisito["CsrfToken"] = []
                    operacion["security"] = [requisito]
                    respuestas.setdefault("401", {"description": "Sesión ausente, vencida o revocada "
                                                                 "(SESION_INVALIDA) o usuario no habilitado", **_ERROR})
                    respuestas.setdefault("403", {"description": "Sin permiso (PERMISO_DENEGADO) o CSRF "
                                                                 "inválido (CSRF_INVALIDO)", **_ERROR})
                else:
                    operacion["security"] = [{"UidDesarrollo": []}]
                    respuestas.setdefault("401", {"description": "Usuario no autenticado", **_ERROR})
                    respuestas.setdefault("403", {"description": "Sin permiso (PERMISO_DENEGADO)", **_ERROR})
        app.openapi_schema = esquema
        return esquema

    app.openapi = generar  # type: ignore[method-assign]


def exigir_cliente_admin(settings: Settings, cliente: ClienteAdministracion | None) -> ClienteAdministracion | None:
    """C9: cliente hacia el servicio privado de administración.

    - dev: no hay administración de identidades (ni cliente).
    - identity_platform: con ADMIN_SERVICE_URL se construye el cliente real
      (Cloud Run + ID token de Google); sin ella, las rutas responden 503.
      Un cliente simulado solo se acepta en pruebas aisladas."""
    if settings.auth_mode == AUTH_MODE_DEV:
        if cliente is not None:
            raise AutenticacionNoDisponible("AUTH_MODE=dev no usa el servicio de administración.")
        return None
    if cliente is None:
        if settings.admin_service_url:
            return ClienteAdministracionCloudRun(settings.admin_service_url,
                                                 settings.audiencia_servicio_admin or settings.admin_service_url)
        return None
    if type(cliente) is ClienteAdministracionCloudRun:
        return cliente
    if (isinstance(cliente, ClienteAdministracion) and cliente.es_simulado is True
            and settings.environment == "test" and not es_entorno_cloud(settings)):
        return cliente
    raise AutenticacionNoDisponible("Cliente de administración no admitido fuera de pruebas aisladas.")


def create_app(
    settings: Settings | None = None,
    *,
    verificador: VerificadorIdToken | None = None,
    cliente_admin: ClienteAdministracion | None = None,
) -> FastAPI:
    """`verificador` es la ÚNICA vía de inyección del verificador de ID tokens:
    explícita, en código. Ninguna variable de entorno lo selecciona. Sin
    inyección, el modo identity_platform construye el verificador real."""
    settings = settings or get_settings()
    verificador = exigir_autenticacion_operativa(settings, verificador)
    cliente_admin = exigir_cliente_admin(settings, cliente_admin)
    app = FastAPI(
        title="StockAlert Cloud",
        version="0.1.0",
        description="Inventarios farmacéuticos de tres droguerías con base de datos central.",
        # C8: solo /docs y /openapi.json; sin ReDoc ni redirección OAuth2 (no se usan).
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        docs_url=None,  # F5-1: /docs se registra con su propia CSP (registrar_documentacion)
    )
    engine = crear_engine(settings)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = crear_session_factory(engine)
    app.state.verificador_token = verificador
    app.state.cliente_admin = cliente_admin

    registrar_manejadores(app)
    registrar_cabeceras_seguridad(app)
    registrar_documentacion(app)

    @app.get("/salud", tags=["sistema"])
    def salud() -> dict[str, str]:
        with engine.connect() as conexion:
            conexion.execute(text("SELECT 1"))
        return {"estado": "ok"}

    app.include_router(sedes.router)
    app.include_router(catalogo.router)
    app.include_router(disponibilidad.router)
    app.include_router(reservas.router)
    app.include_router(alertas.router)
    app.include_router(precios.router)
    app.include_router(usuario.router)
    if settings.auth_mode == AUTH_MODE_IDENTITY_PLATFORM:
        # C6: las sesiones de servidor solo existen con Identity Platform.
        app.include_router(sesiones.router)
        # C9: intermediario hacia el servicio privado (nunca Identity Platform directo).
        app.include_router(administracion.router)
        # F5-2: configuración pública del SDK web de Firebase para el frontend.
        app.include_router(configuracion.router)
    _documentar_seguridad(app, settings)
    # F5-1: frontend estático en /app/ (mismo origen; sin datos ni credenciales).
    montar_frontend(app)
    return app
