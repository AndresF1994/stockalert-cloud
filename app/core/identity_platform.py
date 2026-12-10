"""Verificador real de ID tokens de Google Identity Platform (fase 3, C4).

Usa exclusivamente `firebase_admin.auth.verify_id_token()`; no decodifica ni
valida JWT por su cuenta. El SDK comprueba (firebase-admin 7.8.0):

- cabecera con `kid` y `alg` = RS256;
- firma con los certificados públicos de `securetoken@system.gserviceaccount.com`
  (descargados y cacheados según Cache-Control);
- `aud` = proyecto, `iss` = https://securetoken.google.com/<proyecto>;
- `sub` cadena no vacía de hasta 128 caracteres;
- `iat` no futuro y `exp` no vencido (con la tolerancia indicada).

Este módulo añade solo lo que el SDK no cubre:

- `auth_time` presente y no futuro (requisito de Firebase que el SDK omite);
- rechazo de tokens de tenants (el proyecto no usa tenants de Identity Platform);
- prohibición del emulador de Authentication en TODO momento: con
  FIREBASE_AUTH_EMULATOR_HOST definido, el SDK acepta tokens SIN firma. Se
  comprueba al construir y antes de cada verificación.

Revocación (C6): el ID token solo se usa para CREAR una sesión de servidor
(POST /sesiones), así que se verifica con `check_revoked=True`: el SDK consulta
la cuenta en Identity Platform y rechaza tokens revocados (revokeRefreshTokens)
y cuentas deshabilitadas o inexistentes. La revocación posterior la gestionan
las sesiones de servidor y `usuario.activo` en cada petición.
"""

import os
import uuid
from datetime import UTC, datetime
from typing import Any

import firebase_admin
import google.auth.exceptions
from firebase_admin import auth, credentials

from app.core.config import VARIABLE_EMULADOR_AUTH
from app.core.seguridad import IdentidadVerificada, TokenRechazado

# Tolerancia de reloj para iat, exp y auth_time (el SDK admite 0-60 s).
TOLERANCIA_RELOJ_SEGUNDOS = 5
# Tiempo máximo para descargar los certificados públicos.
TIEMPO_ESPERA_HTTP_SEGUNDOS = 10


class ConfiguracionVerificadorInvalida(RuntimeError):
    """El verificador real no puede construirse con seguridad (arranque)."""


class VerificadorNoOperativo(RuntimeError):
    """El verificador no puede verificar ahora (la API responde 503).
    Nunca incluye el token."""


class ProveedorCertificadosNoDisponible(VerificadorNoOperativo):
    """Fallo temporal al obtener los certificados públicos de Google."""


def _exigir_sin_emulador() -> None:
    if os.environ.get(VARIABLE_EMULADOR_AUTH) is not None:
        raise VerificadorNoOperativo(
            f"{VARIABLE_EMULADOR_AUTH} está definido: el verificador real no opera con el emulador."
        )


def _instante(valor: Any, nombre: str) -> datetime:
    # bool es subclase de int: se excluye de forma explícita.
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise TokenRechazado(f"claim {nombre} ausente o no numérico")
    return datetime.fromtimestamp(valor, tz=UTC)


class VerificadorIdentityPlatform:
    """Implementación real de `VerificadorIdToken`. Es la ÚNICA clase que
    `create_app` acepta como verificador fuera de las pruebas."""

    es_simulado = False

    def __init__(self, proyecto: str) -> None:
        _exigir_sin_emulador_en_arranque()
        if not isinstance(proyecto, str) or not proyecto.strip():
            raise ConfiguracionVerificadorInvalida("Se requiere el ID del proyecto de GCP.")
        self._proyecto = proyecto
        # Application Default Credentials: en Cloud Run, la cuenta de servicio
        # del servicio; en local, las credenciales de gcloud del desarrollador.
        # No se usan archivos de clave. Se resuelven ya para fallar cerrado.
        credencial = credentials.ApplicationDefault()
        try:
            credencial.get_credential()
        except google.auth.exceptions.DefaultCredentialsError:
            raise ConfiguracionVerificadorInvalida(
                "No hay Application Default Credentials disponibles."
            ) from None
        # App con nombre propio: no toca la app por defecto de firebase_admin.
        self._app = firebase_admin.initialize_app(
            credencial,
            options={"projectId": proyecto, "httpTimeout": TIEMPO_ESPERA_HTTP_SEGUNDOS},
            name=f"stockalert-verificador-{uuid.uuid4().hex}",
        )

    @property
    def proyecto(self) -> str:
        return self._proyecto

    def cerrar(self) -> None:
        firebase_admin.delete_app(self._app)

    def verificar(self, token: str) -> IdentidadVerificada:
        # Se repite en cada petición: el entorno pudo cambiar tras el arranque.
        _exigir_sin_emulador()
        try:
            claims = auth.verify_id_token(
                token, app=self._app, check_revoked=True, clock_skew_seconds=TOLERANCIA_RELOJ_SEGUNDOS
            )
        except auth.CertificateFetchError:
            raise ProveedorCertificadosNoDisponible("No se pudieron obtener los certificados públicos.") from None
        except (auth.InvalidIdTokenError, auth.UserDisabledError, auth.UserNotFoundError):
            # Incluye ExpiredIdTokenError y RevokedIdTokenError. Cualquier otro
            # FirebaseError (Identity Platform no disponible) se propaga: 503.
            raise TokenRechazado("ID token rechazado por firebase_admin") from None
        except (ValueError, TypeError, AttributeError, KeyError):
            # Contenido del token con una forma inesperada (p. ej. payload que
            # no es un objeto JSON). Nunca se acepta.
            raise TokenRechazado("ID token con estructura no válida") from None
        return self._identidad(claims)

    def _identidad(self, claims: dict[str, Any]) -> IdentidadVerificada:
        firebase = claims.get("firebase")
        if firebase is not None and not isinstance(firebase, dict):
            raise TokenRechazado("claim firebase no válido")
        firebase = firebase or {}
        if firebase.get("tenant") is not None:
            raise TokenRechazado("token de un tenant de Identity Platform")
        ahora = datetime.now(UTC).timestamp()
        autenticado_en = _instante(claims.get("auth_time"), "auth_time")
        if autenticado_en.timestamp() > ahora + TOLERANCIA_RELOJ_SEGUNDOS:
            raise TokenRechazado("auth_time en el futuro")
        segundo_factor = firebase.get("sign_in_second_factor")
        proveedor = firebase.get("sign_in_provider")
        try:
            return IdentidadVerificada(
                uid=claims["sub"],
                emitido_en=_instante(claims.get("iat"), "iat"),
                expira_en=_instante(claims.get("exp"), "exp"),
                autenticado_en=autenticado_en,
                segundo_factor=segundo_factor if isinstance(segundo_factor, str) else None,
                claims_adicionales={"sign_in_provider": proveedor} if isinstance(proveedor, str) else {},
            )
        except (KeyError, ValueError):
            raise TokenRechazado("uid del token no admitido") from None


def _exigir_sin_emulador_en_arranque() -> None:
    try:
        _exigir_sin_emulador()
    except VerificadorNoOperativo as error:
        raise ConfiguracionVerificadorInvalida(str(error)) from None


def construir_verificador(proyecto: str | None, emulador_configurado: str | None) -> VerificadorIdentityPlatform:
    """Construye el verificador real a partir de la configuración. También
    rechaza FIREBASE_AUTH_EMULATOR_HOST cuando llega solo por Settings (.env)."""
    if emulador_configurado:
        raise ConfiguracionVerificadorInvalida(
            f"{VARIABLE_EMULADOR_AUTH} está configurado: el verificador real no opera con el emulador."
        )
    if not proyecto:
        raise ConfiguracionVerificadorInvalida("Se requiere GCP_PROJECT_ID.")
    return VerificadorIdentityPlatform(proyecto)
