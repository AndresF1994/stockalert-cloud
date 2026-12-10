"""Gestión de cuentas en Identity Platform para el servicio privado (C9).

Métodos de `firebase_admin.auth` usados (comprobados en firebase-admin 7.8.0):
`create_user`, `update_user` (disabled, password), `delete_user` y
`revoke_refresh_tokens`.

El SDK de Python NO ofrece gestión de MFA: `update_user` no admite factores y
no existe API de inscripciones. La retirada del factor TOTP usa la API REST de
Identity Toolkit (`projects.accounts.update` con `mfa.enrollments` vacío)
autenticada con las mismas ADC. **[POR VERIFICAR]** con Identity Platform real
antes de producción. Un fallo deja la cuenta como estaba (sin bypass de MFA).
"""

import json
import os
import secrets
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from typing import Protocol, TypeVar, runtime_checkable

import firebase_admin
import google.auth.exceptions
from firebase_admin import auth, credentials
from firebase_admin import exceptions as firebase_exceptions

from app.core.config import VARIABLE_EMULADOR_AUTH
from app.services.errores import Conflicto, ErrorDominio, ReglaNegocio

T = TypeVar("T")
TIEMPO_ESPERA_SEGUNDOS = 10
URL_IDENTITY_TOOLKIT = "https://identitytoolkit.googleapis.com/v1/projects/{proyecto}/accounts:update"


class IdentidadExistente(Conflicto):
    codigo = "IDENTIDAD_EXISTENTE"


class IdentidadInconsistente(Conflicto):
    """El empleado existe en PostgreSQL pero no en Identity Platform."""

    codigo = "IDENTIDAD_INCONSISTENTE"


class DatosIdentidadInvalidos(ReglaNegocio):
    codigo = "DATOS_IDENTIDAD_INVALIDOS"


class ProveedorIdentidadNoDisponible(ErrorDominio):
    status_code = 503
    codigo = "IDENTIDAD_NO_DISPONIBLE"


class IdentidadNoSincronizada(ErrorDominio):
    """PostgreSQL ya se actualizó (de forma segura) pero Identity Platform no:
    la operación es idempotente y debe reintentarse."""

    status_code = 503
    codigo = "IDENTIDAD_NO_SINCRONIZADA"


class ConfiguracionGestorInvalida(RuntimeError):
    pass


@runtime_checkable
class GestorIdentidades(Protocol):
    es_simulado: bool

    def crear_usuario(self, email: str, nombre_visible: str) -> str: ...
    def eliminar_usuario(self, uid: str) -> None: ...
    def establecer_habilitado(self, uid: str, habilitado: bool) -> None: ...
    def revocar_tokens(self, uid: str) -> None: ...
    def invalidar_contrasena(self, uid: str) -> None: ...
    def eliminar_segundos_factores(self, uid: str) -> None: ...


def _sin_emulador() -> None:
    if os.environ.get(VARIABLE_EMULADOR_AUTH) is not None:
        raise ConfiguracionGestorInvalida(f"{VARIABLE_EMULADOR_AUTH} no se admite en el gestor de identidades.")


def _traducir(operacion: Callable[[], T]) -> T:
    """Traduce errores del SDK a errores de dominio sin exponer sus mensajes."""
    try:
        return operacion()
    except auth.EmailAlreadyExistsError:
        raise IdentidadExistente("Ya existe una cuenta con ese correo en Identity Platform.") from None
    except auth.UserNotFoundError:
        raise IdentidadInconsistente("La cuenta no existe en Identity Platform.") from None
    except ValueError:
        raise DatosIdentidadInvalidos("Datos de la cuenta no válidos para Identity Platform.") from None
    except firebase_exceptions.FirebaseError:
        raise ProveedorIdentidadNoDisponible("Identity Platform no está disponible.") from None


class GestorIdentityPlatform:
    es_simulado = False

    def __init__(self, proyecto: str | None) -> None:
        _sin_emulador()
        if not proyecto:
            raise ConfiguracionGestorInvalida("Falta GCP_PROJECT_ID.")
        self._proyecto = proyecto
        self._credencial = credentials.ApplicationDefault()
        try:
            self._credencial.get_credential()
        except google.auth.exceptions.DefaultCredentialsError:
            raise ConfiguracionGestorInvalida("No hay Application Default Credentials.") from None
        self._app = firebase_admin.initialize_app(
            self._credencial,
            options={"projectId": proyecto, "httpTimeout": TIEMPO_ESPERA_SEGUNDOS},
            name=f"stockalert-admin-{uuid.uuid4().hex}",
        )

    @property
    def proyecto(self) -> str:
        return self._proyecto

    def cerrar(self) -> None:
        firebase_admin.delete_app(self._app)

    def crear_usuario(self, email: str, nombre_visible: str) -> str:
        """Cuenta sin contraseña y con correo sin verificar: el empleado la
        establece con el flujo de restablecimiento del frontend y luego inscribe
        TOTP. Nunca se fija ni se devuelve una contraseña."""
        _sin_emulador()
        usuario = _traducir(lambda: auth.create_user(email=email, display_name=nombre_visible,
                                                     email_verified=False, disabled=False, app=self._app))
        return usuario.uid

    def eliminar_usuario(self, uid: str) -> None:
        _sin_emulador()
        try:
            _traducir(lambda: auth.delete_user(uid, app=self._app))
        except IdentidadInconsistente:
            return  # ya no existe: compensación idempotente

    def establecer_habilitado(self, uid: str, habilitado: bool) -> None:
        _sin_emulador()
        _traducir(lambda: auth.update_user(uid, disabled=not habilitado, app=self._app))

    def revocar_tokens(self, uid: str) -> None:
        _sin_emulador()
        _traducir(lambda: auth.revoke_refresh_tokens(uid, app=self._app))

    def invalidar_contrasena(self, uid: str) -> None:
        """Sustituye la contraseña por un valor aleatorio que nadie conoce ni se
        guarda: quien tuviera la contraseña anterior no puede inscribir un TOTP
        nuevo durante la recuperación."""
        _sin_emulador()
        _traducir(lambda: auth.update_user(uid, password=secrets.token_urlsafe(48), app=self._app))

    def eliminar_segundos_factores(self, uid: str) -> None:
        """[POR VERIFICAR] API REST de Identity Toolkit (no hay método en el SDK)."""
        _sin_emulador()
        try:
            token = self._credencial.get_access_token().access_token
        except Exception:  # noqa: BLE001
            raise ProveedorIdentidadNoDisponible("Identity Platform no está disponible.") from None
        peticion = urllib.request.Request(
            URL_IDENTITY_TOOLKIT.format(proyecto=self._proyecto),
            data=json.dumps({"localId": uid, "mfa": {"enrollments": []}}).encode(),
            method="POST",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        try:
            with _ABRIDOR.open(peticion, timeout=TIEMPO_ESPERA_SEGUNDOS) as respuesta:
                if respuesta.status != 200:
                    raise ProveedorIdentidadNoDisponible("Identity Platform no está disponible.")
        except urllib.error.HTTPError as error:
            if error.code in (400, 404):
                raise IdentidadInconsistente("No se pudo actualizar la cuenta en Identity Platform.") from None
            raise ProveedorIdentidadNoDisponible("Identity Platform no está disponible.") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ProveedorIdentidadNoDisponible("Identity Platform no está disponible.") from None


class _SinRedirecciones(urllib.request.HTTPRedirectHandler):
    """Nunca seguir redirecciones con credenciales en las cabeceras."""

    def redirect_request(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return None


_ABRIDOR = urllib.request.build_opener(_SinRedirecciones())
