"""Configuración por variables de entorno (12-factor).

Valores marcados como PENDIENTE en docs/01-alcance.md §8.5 no tienen valor por
defecto: deben configurarse explícitamente y no se consideran reglas aprobadas.
"""

import os
from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # Conexión SQLAlchemy, p. ej. postgresql+psycopg://usuario:clave@host:5432/bd
    database_url: str

    # PN-06.P1 (PENDIENTE): zona horaria única de la cadena. Sin valor por defecto.
    chain_timezone: str

    # Entorno de ejecución. En "cloud" no se permite la autenticación de desarrollo.
    environment: Literal["local", "test", "cloud"] = "local"

    # Autenticación. "dev": cabecera X-Usuario-Uid resuelta contra la tabla
    # usuario. La integración con Identity Platform corresponde a la fase 3.
    auth_mode: Literal["dev"] = "dev"

    # PN-01 (APROBADO): vigencia de la reserva = 24 horas desde su creación.
    reserva_vigencia_horas: int = Field(default=24, ge=1)

    # PT-02 (APROBADO): espera máxima por bloqueos y reintentos ante interbloqueo.
    lock_timeout_ms: int = Field(default=5000, ge=100)
    reintentos_interbloqueo: int = Field(default=1, ge=0, le=3)

    @field_validator("chain_timezone")
    @classmethod
    def _zona_valida(cls, valor: str) -> str:
        try:
            ZoneInfo(valor)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Zona horaria IANA no válida: {valor!r}") from exc
        return valor

    @model_validator(mode="after")
    def _sin_auth_dev_en_nube(self) -> "Settings":
        # Cloud Run define K_SERVICE en todos los contenedores: se usa como
        # salvaguarda por si ENVIRONMENT no se configuró en el despliegue.
        en_nube = self.environment == "cloud" or bool(os.environ.get("K_SERVICE"))
        if en_nube and self.auth_mode == "dev":
            raise ValueError(
                "AUTH_MODE=dev no está permitido con ENVIRONMENT=cloud; "
                "la autenticación con Identity Platform es de la fase 3."
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
