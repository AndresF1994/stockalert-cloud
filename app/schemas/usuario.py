"""Fase 5, F5-1: identidad del actor para el frontend."""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class UsuarioActualLeer(BaseModel):
    """Solo lo necesario para mostrar u ocultar opciones; el backend sigue
    autorizando cada operación. Sin datos personales, tokens ni secretos."""

    model_config = ConfigDict(extra="forbid")

    usuario_id: int
    uid: str
    rol: Literal["ADMINISTRADOR", "OPERADOR"]
    sede_id: int | None


class ConfiguracionFrontendLeer(BaseModel):
    """F5-2: configuración PÚBLICA mínima del SDK web de Firebase. Sin secretos:
    la clave de API web identifica el proyecto y se restringe por dominio."""

    model_config = ConfigDict(extra="forbid")

    api_key: str
    auth_domain: str
    project_id: str
