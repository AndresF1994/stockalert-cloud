"""Fase 5, F5-2: `GET /configuracion-frontend`, configuración pública del SDK web.

Ruta PÚBLICA aprobada para F5-2 (sin credenciales). Solo existe con
AUTH_MODE=identity_platform y entrega exactamente `api_key`, `auth_domain` y
`project_id`: nada de cuentas de servicio, secretos ni datos de usuarios."""

from fastapi import APIRouter

from app.api.deps import SettingsDep
from app.schemas.comun import ErrorLeer
from app.schemas.usuario import ConfiguracionFrontendLeer
from app.services.errores import ErrorDominio

router = APIRouter(tags=["usuario"])


class ConfiguracionFrontendNoDisponible(ErrorDominio):
    codigo = "CONFIGURACION_FRONTEND_NO_DISPONIBLE"
    status_code = 503


@router.get("/configuracion-frontend", response_model=ConfiguracionFrontendLeer,
            responses={503: {"model": ErrorLeer, "description": "FIREBASE_WEB_API_KEY sin configurar"}})
def leer_configuracion_frontend(settings: SettingsDep) -> ConfiguracionFrontendLeer:
    if not settings.firebase_web_api_key or not settings.gcp_project_id:
        raise ConfiguracionFrontendNoDisponible("El inicio de sesión no está configurado en este entorno.")
    return ConfiguracionFrontendLeer(
        api_key=settings.firebase_web_api_key,
        auth_domain=settings.firebase_auth_domain or f"{settings.gcp_project_id}.firebaseapp.com",
        project_id=settings.gcp_project_id,
    )
