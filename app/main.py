"""Aplicación FastAPI de StockAlert Cloud."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.routers import catalogo, disponibilidad, reservas, sedes
from app.core.config import AUTH_MODE_DEV, Settings, get_settings
from app.db.session import crear_engine, crear_session_factory
from app.services.errores import ErrorDominio


class AutenticacionNoDisponible(RuntimeError):
    """El modo de autenticación configurado aún no tiene implementación operativa."""


def exigir_autenticacion_operativa(settings: Settings) -> None:
    """Fase 3, C2: AUTH_MODE=identity_platform se reconoce en la configuración,
    pero el verificador de ID tokens llega con C3. Hasta entonces la API se
    niega a arrancar en ese modo, para que nunca atienda peticiones sin
    verificar tokens ni acepte X-Usuario-Uid como sustituto del Bearer."""
    if settings.auth_mode != AUTH_MODE_DEV:
        raise AutenticacionNoDisponible(
            f"AUTH_MODE={settings.auth_mode} aún no está implementado (fase 3, C3: verificador de "
            "ID tokens de Identity Platform). La API no puede iniciarse en este modo."
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    exigir_autenticacion_operativa(settings)
    app = FastAPI(
        title="StockAlert Cloud",
        version="0.1.0",
        description="Inventarios farmacéuticos de tres droguerías con base de datos central.",
    )
    engine = crear_engine(settings)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = crear_session_factory(engine)

    @app.exception_handler(ErrorDominio)
    def _error_dominio(_request: Request, error: ErrorDominio) -> JSONResponse:
        return JSONResponse(status_code=error.status_code, content=error.a_dict())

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
