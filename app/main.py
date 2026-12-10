"""Aplicación FastAPI de StockAlert Cloud."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.routers import catalogo, disponibilidad, reservas, sedes, sesiones
from app.core.config import AUTH_MODE_DEV, AUTH_MODE_IDENTITY_PLATFORM, Settings, es_entorno_cloud, get_settings
from app.api.deps import METODOS_SEGUROS
from app.core.seguridad import MfaRequerido, VerificadorIdToken
from app.db.session import crear_engine, crear_session_factory
from app.services.errores import ErrorDominio, PermisoDenegado
from app.services.registro import auditar_rechazo
from app.services.sesiones import CsrfInvalido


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


def _auditar_denegacion(request: Request, error: ErrorDominio) -> None:
    """C7: una escritura denegada por las reglas de autorización a un usuario
    autenticado queda auditada (transacción propia; un fallo de auditoría no
    altera la respuesta). Las lecturas denegadas no se auditan: la auditoría de
    lecturas depende de PN-11 (PENDIENTE). MFA y CSRF tienen su propio evento."""
    actor = getattr(request.state, "actor", None)
    if (
        actor is None
        or request.method in METODOS_SEGUROS
        or not isinstance(error, PermisoDenegado)
        or isinstance(error, (MfaRequerido, CsrfInvalido))
    ):
        return
    auditar_rechazo(request.app.state.session_factory, actor=actor, operacion="AUTORIZACION_DENEGADA",
                    entidad="endpoint", sede_id=actor.sede_id,
                    detalle={"metodo": request.method, "ruta": request.url.path[:200], "codigo": error.codigo})


def create_app(settings: Settings | None = None, *, verificador: VerificadorIdToken | None = None) -> FastAPI:
    """`verificador` es la ÚNICA vía de inyección del verificador de ID tokens:
    explícita, en código. Ninguna variable de entorno lo selecciona. Sin
    inyección, el modo identity_platform construye el verificador real."""
    settings = settings or get_settings()
    verificador = exigir_autenticacion_operativa(settings, verificador)
    app = FastAPI(
        title="StockAlert Cloud",
        version="0.1.0",
        description="Inventarios farmacéuticos de tres droguerías con base de datos central.",
    )
    engine = crear_engine(settings)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = crear_session_factory(engine)
    app.state.verificador_token = verificador

    @app.exception_handler(ErrorDominio)
    def _error_dominio(request: Request, error: ErrorDominio) -> JSONResponse:
        _auditar_denegacion(request, error)
        # Los 401 de POST /sesiones (Bearer) añaden WWW-Authenticate (RFC 6750).
        cabeceras = getattr(error, "cabeceras", None)
        return JSONResponse(status_code=error.status_code, content=error.a_dict(), headers=cabeceras)

    @app.get("/salud", tags=["sistema"])
    def salud() -> dict[str, str]:
        with engine.connect() as conexion:
            conexion.execute(text("SELECT 1"))
        return {"estado": "ok"}

    app.include_router(sedes.router)
    app.include_router(catalogo.router)
    app.include_router(disponibilidad.router)
    app.include_router(reservas.router)
    if settings.auth_mode == AUTH_MODE_IDENTITY_PLATFORM:
        # C6: las sesiones de servidor solo existen con Identity Platform.
        app.include_router(sesiones.router)
    return app
