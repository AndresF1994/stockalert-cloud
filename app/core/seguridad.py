"""Autenticación por ID token (fase 3, C3): contrato del verificador y
extracción estricta del encabezado Authorization: Bearer.

Este módulo no verifica firmas: define el contrato y las reglas que lo rodean.
La verificación criptográfica real está en `app/core/identity_platform.py` (C4).

- `create_app` construye el verificador real; solo admite inyectar esa clase
  exacta o, con ENVIRONMENT=test fuera de Cloud Run, un simulador declarado
  (`es_simulado = True`). Nunca se elige por una variable de entorno.
- El único simulador existe en `tests/` y no forma parte de la imagen de la API.
- Ningún mensaje de error ni registro incluye el token.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

from app.services.errores import ErrorDominio, NoAutenticado, PermisoDenegado

# RFC 6750 §2.1: credenciales "b64token". Se exige el esquema Bearer (sin
# distinguir mayúsculas), un único espacio y un token no vacío.
_PATRON_BEARER = re.compile(r"^[Bb][Ee][Aa][Rr][Ee][Rr] ([A-Za-z0-9\-._~+/]+=*)$")
# Límite defensivo: un ID token de Identity Platform ocupa del orden de 1 KB.
LONGITUD_MAXIMA_TOKEN = 8192
# Igual que usuario.uid_externo (String(128)).
LONGITUD_MAXIMA_UID = 128
# Valor de firebase.sign_in_second_factor tras un inicio de sesión resuelto con
# TOTP (identificador del SDK de Firebase: TotpMultiFactorGenerator.FACTOR_ID).
SEGUNDO_FACTOR_TOTP = "totp"


@dataclass(frozen=True)
class IdentidadVerificada:
    """Resultado de verificar un ID token. Nunca contiene el token.

    `uid` es obligatorio. Los demás campos los rellenará el verificador real
    (C4) y los usarán MFA (C5) y las sesiones (C6)."""

    uid: str
    emitido_en: datetime | None = None  # claim iat
    expira_en: datetime | None = None  # claim exp
    autenticado_en: datetime | None = None  # claim auth_time
    segundo_factor: str | None = None  # p. ej. firebase.sign_in_second_factor (C5)
    claims_adicionales: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.uid, str) or not self.uid.strip() or self.uid != self.uid.strip():
            raise ValueError("La identidad verificada requiere un uid no vacío y sin espacios en los extremos.")
        if len(self.uid) > LONGITUD_MAXIMA_UID:
            raise ValueError("El uid verificado supera la longitud máxima admitida.")
        if not isinstance(self.claims_adicionales, MappingProxyType):
            object.__setattr__(self, "claims_adicionales", MappingProxyType(dict(self.claims_adicionales)))


class TokenRechazado(Exception):
    """El verificador rechaza el token (firma, emisor, audiencia, vigencia…).
    El mensaje es solo para diagnóstico interno y NUNCA debe contener el token;
    la API no lo devuelve al cliente."""


@runtime_checkable
class VerificadorIdToken(Protocol):
    """Contrato de un verificador de ID tokens.

    - `verificar` devuelve la identidad o lanza `TokenRechazado`.
    - `es_simulado` es True en verificadores de prueba: la aplicación solo los
      acepta en un entorno de pruebas aislado."""

    es_simulado: bool

    def verificar(self, token: str) -> IdentidadVerificada: ...


# ------------------------------------------------------------- errores HTTP


class CredencialesBearerInvalidas(NoAutenticado):
    """401 con `WWW-Authenticate: Bearer` (RFC 6750 §3). Mensaje genérico: no
    distingue token ausente de usuario desconocido más allá de lo que la RFC
    indica, y nunca repite el token ni el uid."""

    def __init__(self, mensaje: str = "Credenciales no válidas.", *, error_rfc6750: str | None = "invalid_token"):
        super().__init__(mensaje)
        valor = "Bearer" if error_rfc6750 is None else f'Bearer error="{error_rfc6750}"'
        self.cabeceras = {"WWW-Authenticate": valor}


class MfaRequerido(PermisoDenegado):
    """403: la identidad está verificada, pero el token no demuestra un inicio de
    sesión completado con segundo factor TOTP (C5). No incluye datos del token."""

    codigo = "MFA_REQUERIDO"


class VerificadorNoDisponible(ErrorDominio):
    """Fallo interno del verificador (no un rechazo del token). Se falla de
    forma cerrada con 503 y sin detalles."""

    status_code = 503
    codigo = "AUTENTICACION_NO_DISPONIBLE"


def extraer_token_bearer(valores_authorization: list[str]) -> str:
    """Devuelve el token de un único encabezado `Authorization: Bearer <token>`.
    Rechaza ausencia, encabezados repetidos, otro esquema, token vacío, espacios
    o caracteres fuera de la gramática b64token, y tokens excesivamente largos."""
    if not valores_authorization:
        raise CredencialesBearerInvalidas("Se requiere un token Bearer.", error_rfc6750=None)
    if len(valores_authorization) != 1:
        raise CredencialesBearerInvalidas("Encabezado Authorization duplicado.", error_rfc6750="invalid_request")
    valor = valores_authorization[0]
    if len(valor) > LONGITUD_MAXIMA_TOKEN + len("Bearer "):
        raise CredencialesBearerInvalidas("Token Bearer malformado.", error_rfc6750="invalid_request")
    coincidencia = _PATRON_BEARER.fullmatch(valor)
    if coincidencia is None:
        raise CredencialesBearerInvalidas("Token Bearer malformado.", error_rfc6750="invalid_request")
    return coincidencia.group(1)


def exigir_mfa_totp(identidad: IdentidadVerificada) -> None:
    """Fase 3, C5: MFA obligatorio para TODOS los empleados (administradores y
    operadores), sin excepciones por rol.

    La única evidencia admitida es `segundo_factor`, extraído del ID token ya
    verificado criptográficamente. Se exige igualdad EXACTA con "totp": sin
    normalizar mayúsculas ni espacios; ausente, nulo, vacío, "phone" o cualquier
    otro valor se rechazan. Nada que envíe el cliente (encabezados, parámetros,
    cuerpo) interviene en esta decisión.

    Se aplica antes de consultar PostgreSQL: un token sin TOTP no llega a
    resolver usuario, rol ni sede, ni a ninguna operación de negocio."""
    factor = identidad.segundo_factor
    if not (isinstance(factor, str) and factor == SEGUNDO_FACTOR_TOTP):
        raise MfaRequerido("Se requiere iniciar sesión con el segundo factor TOTP.")


def verificar_token(verificador: VerificadorIdToken | None, token: str) -> IdentidadVerificada:
    """Aplica el verificador y traduce cualquier resultado anómalo a un error
    HTTP genérico. Las excepciones originales se descartan (`from None`) para
    que ni su mensaje ni su traza, que podrían contener el token, lleguen a la
    respuesta o a los registros."""
    if verificador is None:
        # Fallo cerrado: nunca se omite la verificación.
        raise CredencialesBearerInvalidas()
    try:
        identidad = verificador.verificar(token)
    except TokenRechazado:
        raise CredencialesBearerInvalidas() from None
    except Exception:
        raise VerificadorNoDisponible("La verificación de identidad no está disponible.") from None
    if not isinstance(identidad, IdentidadVerificada):
        raise VerificadorNoDisponible("La verificación de identidad no está disponible.")
    return identidad
