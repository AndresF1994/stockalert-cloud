"""Configuración por variables de entorno (12-factor).

Valores marcados como PENDIENTE en docs/01-alcance.md §8.5 no tienen valor por
defecto: deben configurarse explícitamente y no se consideran reglas aprobadas.
"""

import os
import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AUTH_MODE_DEV = "dev"
AUTH_MODE_IDENTITY_PLATFORM = "identity_platform"

# Variables que Cloud Run define en el contenedor (documentación oficial de
# Cloud Run): servicios y funciones (K_*) y jobs (CLOUD_RUN_*). Si alguna está
# presente, el proceso se trata como entorno de Google Cloud.
VARIABLES_CLOUD_RUN = (
    "K_SERVICE",
    "K_REVISION",
    "K_CONFIGURATION",
    "CLOUD_RUN_JOB",
    "CLOUD_RUN_EXECUTION",
    "CLOUD_RUN_TASK_INDEX",
    "CLOUD_RUN_TASK_ATTEMPT",
    "CLOUD_RUN_TASK_COUNT",
)

# Variable que leen los SDK de Firebase/Identity Platform para usar el emulador.
VARIABLE_EMULADOR_AUTH = "FIREBASE_AUTH_EMULATOR_HOST"

# Formato de un ID de proyecto de GCP: 6-30 caracteres, minúsculas, dígitos y
# guiones; empieza por letra y no termina en guion.
_PATRON_PROYECTO_GCP = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
# Prefijo reservado por Firebase para proyectos de demostración del emulador:
# nunca corresponde a un proyecto real.
PREFIJO_PROYECTO_DEMO = "demo-"


def variables_cloud_run_presentes(entorno: Mapping[str, str] | None = None) -> list[str]:
    entorno = os.environ if entorno is None else entorno
    # Basta con que la variable exista (aunque esté vacía): criterio conservador.
    return [nombre for nombre in VARIABLES_CLOUD_RUN if nombre in entorno]


# URL de un servicio de Cloud Run: https, host sin usuario/contraseña, sin ?/#.
_PATRON_CUENTA_SERVICIO = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]@[a-z][a-z0-9-]{4,28}[a-z0-9]\.iam\.gserviceaccount\.com$")
# F5-2: configuración PÚBLICA del SDK web de Firebase (no es un secreto; se
# restringe por dominio en GCP). Formato de las claves de API de Google.
_PATRON_CLAVE_API_WEB = re.compile(r"AIza[0-9A-Za-z_-]{35}")
_PATRON_DOMINIO = re.compile(r"(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
_PATRON_URL_SERVICIO = re.compile(r"^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?$")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Los errores de validación no repiten los valores recibidos: evita que
        # DATABASE_URL (con su contraseña) llegue a los logs de arranque.
        hide_input_in_errors=True,
    )

    # Conexión SQLAlchemy, p. ej. postgresql+psycopg://usuario:clave@host:5432/bd
    database_url: str

    # PN-06.P1 (APROBADO 2026-12-10): zona horaria oficial de la cadena.
    chain_timezone: str = "America/Bogota"

    # Entorno de ejecución. En "cloud" no se permite la autenticación de desarrollo.
    environment: Literal["local", "test", "cloud"] = "local"

    # Autenticación.
    # - "dev": cabecera X-Usuario-Uid resuelta contra la tabla usuario. Solo con
    #   ENVIRONMENT=local o test y nunca dentro de Cloud Run.
    # - "identity_platform": Authorization: Bearer con ID token de Identity
    #   Platform, verificado por firebase-admin (app/core/identity_platform.py,
    #   C4). Requiere GCP_PROJECT_ID y Application Default Credentials.
    auth_mode: Literal["dev", "identity_platform"] = AUTH_MODE_DEV

    # ID del proyecto de GCP cuyo Identity Platform emite los tokens (audiencia
    # esperada). Obligatorio con AUTH_MODE=identity_platform; sin valor por defecto.
    gcp_project_id: str | None = None

    # Emulador de Firebase Authentication (host:puerto). Solo desarrollo local o
    # pruebas; prohibido en la nube. También se comprueba la variable del proceso.
    firebase_auth_emulator_host: str | None = None

    # Fase 3, C9: servicio privado de administración de identidades (Cloud Run
    # con IAM). URL HTTPS del servicio y audiencia del ID token de Google
    # (por defecto, la propia URL). Solo los usa el servicio público.
    admin_service_url: str | None = None
    admin_service_audience: str | None = None

    # Fase 5, F5-2: configuración PÚBLICA del SDK web de Firebase que entrega
    # GET /configuracion-frontend (solo identity_platform). La clave de API web
    # no es un secreto; el dominio de autenticación por defecto es
    # <GCP_PROJECT_ID>.firebaseapp.com.
    firebase_web_api_key: str | None = None
    firebase_auth_domain: str | None = None

    # Fase 4 (PT-03, APROBADO 2026-12-10): tema de Pub/Sub del publicador
    # (Cloud Run Job) y protección del consumidor push (Cloud Run privado):
    # audiencia del token OIDC y cuenta de servicio de la suscripción push.
    pubsub_tema_eventos: str | None = None
    pubsub_push_audiencia: str | None = None
    pubsub_push_cuenta_servicio: str | None = None

    # PN-01 (APROBADO): vigencia de la reserva = 24 horas desde su creación.
    reserva_vigencia_horas: int = Field(default=24, ge=1)

    # PT-02 (APROBADO): espera máxima por bloqueos y reintentos ante interbloqueo.
    lock_timeout_ms: int = Field(default=5000, ge=100)
    reintentos_interbloqueo: int = Field(default=1, ge=0, le=3)

    # PN-03.P1 (APROBADO 2026-12-10): aviso de vencimiento desde 30 días antes.
    alerta_vencimiento_dias: int = Field(default=30, ge=0, le=3650)

    # Alerta de precio (2026-12-11): el precio de venta supera al menor precio de
    # la competencia (extraído por el Job de IA) en más de este porcentaje.
    umbral_alerta_precio_pct: float = Field(default=10, ge=0, le=1000)

    @field_validator("chain_timezone")
    @classmethod
    def _zona_valida(cls, valor: str) -> str:
        try:
            ZoneInfo(valor)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Zona horaria IANA no válida: {valor!r}") from exc
        return valor

    @field_validator("gcp_project_id", "firebase_auth_emulator_host", "admin_service_url",
                     "admin_service_audience", "pubsub_tema_eventos", "pubsub_push_audiencia",
                     "pubsub_push_cuenta_servicio", "firebase_web_api_key", "firebase_auth_domain", mode="before")
    @classmethod
    def _vacio_es_none(cls, valor: object) -> object:
        if isinstance(valor, str):
            valor = valor.strip()
            return valor or None
        return valor

    @model_validator(mode="after")
    def _configuracion_segura(self) -> "Settings":
        # Las variables de Cloud Run son una salvaguarda por si ENVIRONMENT no
        # se configuró en el despliegue.
        senales = variables_cloud_run_presentes()
        en_nube = self.environment == "cloud" or bool(senales)
        origen = f"ENVIRONMENT={self.environment}" + (f", Cloud Run ({', '.join(senales)})" if senales else "")

        # 1) La autenticación de desarrollo solo con ENVIRONMENT=local o test,
        #    y nunca dentro de Cloud Run.
        if self.auth_mode == AUTH_MODE_DEV and en_nube:
            raise ValueError(
                f"AUTH_MODE=dev no está permitido en este entorno ({origen}); "
                "solo se admite con ENVIRONMENT=local o test fuera de Cloud Run."
            )

        # 2) Nunca el emulador de Authentication en la nube.
        if en_nube and (self.firebase_auth_emulator_host or os.environ.get(VARIABLE_EMULADOR_AUTH)):
            raise ValueError(
                f"{VARIABLE_EMULADOR_AUTH} no está permitido en un entorno cloud ({origen})."
            )

        # 3) Identity Platform exige un ID de proyecto real y bien formado.
        if self.auth_mode == AUTH_MODE_IDENTITY_PLATFORM:
            proyecto = self.gcp_project_id
            if not proyecto:
                raise ValueError("AUTH_MODE=identity_platform requiere GCP_PROJECT_ID.")
            if not _PATRON_PROYECTO_GCP.fullmatch(proyecto):
                raise ValueError(f"GCP_PROJECT_ID no tiene el formato de un ID de proyecto de GCP: {proyecto!r}.")
            if en_nube and proyecto.startswith(PREFIJO_PROYECTO_DEMO):
                raise ValueError(
                    f"GCP_PROJECT_ID {proyecto!r} es un proyecto de demostración del emulador "
                    f"(prefijo '{PREFIJO_PROYECTO_DEMO}'); no se admite en un entorno cloud."
                )

        # 4) C9: el servicio administrativo solo por HTTPS, sin credenciales ni
        #    parámetros en la URL, y solo con Identity Platform.
        for nombre in ("admin_service_url", "admin_service_audience"):
            valor = getattr(self, nombre)
            if valor is not None and not _PATRON_URL_SERVICIO.fullmatch(valor):
                raise ValueError(f"{nombre.upper()} debe ser una URL https:// sin credenciales, consulta ni fragmento.")
        if self.admin_service_url and self.auth_mode != AUTH_MODE_IDENTITY_PLATFORM:
            raise ValueError("ADMIN_SERVICE_URL requiere AUTH_MODE=identity_platform.")

        # 5) Fase 4: consumidor push solo con audiencia HTTPS y una cuenta de
        #    servicio de GCP explícita.
        if self.pubsub_push_audiencia is not None and not _PATRON_URL_SERVICIO.fullmatch(self.pubsub_push_audiencia):
            raise ValueError("PUBSUB_PUSH_AUDIENCIA debe ser una URL https:// sin credenciales, consulta ni fragmento.")
        if (self.pubsub_push_cuenta_servicio is not None
                and not _PATRON_CUENTA_SERVICIO.fullmatch(self.pubsub_push_cuenta_servicio)):
            raise ValueError("PUBSUB_PUSH_CUENTA_SERVICIO debe ser una cuenta de servicio de GCP.")

        # 6) F5-2: configuración pública del SDK web, bien formada y solo con
        #    Identity Platform.
        if self.firebase_web_api_key is not None and not _PATRON_CLAVE_API_WEB.fullmatch(self.firebase_web_api_key):
            raise ValueError("FIREBASE_WEB_API_KEY no tiene el formato de una clave de API web de Google.")
        if self.firebase_auth_domain is not None and not _PATRON_DOMINIO.fullmatch(self.firebase_auth_domain):
            raise ValueError("FIREBASE_AUTH_DOMAIN debe ser un nombre de dominio (sin esquema ni ruta).")
        if (self.firebase_web_api_key or self.firebase_auth_domain) and self.auth_mode != AUTH_MODE_IDENTITY_PLATFORM:
            raise ValueError("La configuración web de Firebase requiere AUTH_MODE=identity_platform.")
        return self

    @property
    def audiencia_servicio_admin(self) -> str | None:
        return self.admin_service_audience or self.admin_service_url


def es_entorno_cloud(settings: Settings) -> bool:
    """ENVIRONMENT=cloud o cualquier variable de Cloud Run presente (mismo
    criterio que la validación de Settings)."""
    return settings.environment == "cloud" or bool(variables_cloud_run_presentes())


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
