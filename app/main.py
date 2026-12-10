"""Aplicación FastAPI de StockAlert Cloud."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.routers import catalogo, disponibilidad, reservas, sedes
from app.core.config import AUTH_MODE_DEV, AUTH_MODE_IDENTITY_PLATFORM, Settings, es_entorno_cloud, get_settings
from app.core.seguridad import VerificadorIdToken
from app.db.session import crear_engine, crear_session_factory
from app.services.errores import ErrorDominio


class AutenticacionNoDisponible(RuntimeError):
    """El modo de autenticación configurado no puede operar con seguridad."""


def exigir_autenticacion_operativa(settings: Settings, verificador: VerificadorIdToken | None) -> None:
    """Decide, ANTES de crear la aplicación, si la autenticación puede operar.

    - AUTH_MODE=dev: no admite verificador (la identidad llega por X-Usuario-Uid
      y Settings ya prohíbe este modo en la nube).
    - AUTH_MODE=identity_platform: exige un verificador inyectado de forma
      explícita. Hasta C4 no existe verificador real, así que sin inyección la
      API no arranca. Un verificador simulado solo se admite con
      ENVIRONMENT=test y fuera de Cloud Run."""
    if settings.auth_mode == AUTH_MODE_DEV:
        if verificador is not None:
            raise AutenticacionNoDisponible("AUTH_MODE=dev no usa verificador de ID tokens.")
        return
    if settings.auth_mode != AUTH_MODE_IDENTITY_PLATFORM:  # defensa ante modos futuros
        raise AutenticacionNoDisponible(f"AUTH_MODE={settings.auth_mode} no está soportado.")
    if verificador is None:
        raise AutenticacionNoDisponible(
            "AUTH_MODE=identity_platform requiere un verificador real de ID tokens (fase 3, C4: "
            "Identity Platform). La API no puede iniciarse en este modo."
        )
    if not isinstance(verificador, VerificadorIdToken) or not isinstance(verificador.es_simulado, bool):
        raise AutenticacionNoDisponible("El verificador no cumple el contrato VerificadorIdToken.")
    if verificador.es_simulado and (settings.environment != "test" or es_entorno_cloud(settings)):
        raise AutenticacionNoDisponible(
            "Un verificador simulado solo se admite con ENVIRONMENT=test fuera de Cloud Run."
        )


def create_app(settings: Settings | None = None, *, verificador: VerificadorIdToken | None = None) -> FastAPI:
    """`verificador` es la ÚNICA vía de inyección del verificador de ID tokens:
    explícita, en código. Ninguna variable de entorno lo selecciona."""
    settings = settings or get_settings()
    exigir_autenticacion_operativa(settings, verificador)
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
    def _error_dominio(_request: Request, error: ErrorDominio) -> JSONResponse:
        # Los 401 del modo Bearer añaden WWW-Authenticate (RFC 6750).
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
    return app
