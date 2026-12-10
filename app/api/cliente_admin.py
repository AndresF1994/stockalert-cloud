"""Cliente del servicio público hacia el servicio PRIVADO de administración (C9).

- Autenticación entre servicios: ID token de Google con audiencia = servicio
  privado, obtenido del servidor de metadatos de Cloud Run (cuenta de servicio
  del servicio público, que es la única con `roles/run.invoker`). Se envía en
  `X-Serverless-Authorization`, que Cloud Run valida antes de la aplicación.
- La sesión del empleado se reenvía en `X-StockAlert-Sesion` (y el CSRF) para
  que el servicio privado la valide por sí mismo. Nunca se reenvían la cookie,
  `Authorization` ni otras cabeceras del navegador.
- Sin redirecciones (no se filtran credenciales) y con tiempos de espera.
"""

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Protocol, runtime_checkable

from app.services.errores import ErrorDominio

URL_METADATOS_IDENTIDAD = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity"
)
CABECERA_SESION_REENVIADA = "X-StockAlert-Sesion"
CABECERA_CSRF = "X-CSRF-Token"
TIEMPO_ESPERA_SEGUNDOS = 15
_RUTA_PERMITIDA = re.compile(r"^/empleados(/[0-9]+/(rol|desactivacion|activacion|recuperacion-totp))?$")


class AdministracionNoDisponible(ErrorDominio):
    status_code = 503
    codigo = "ADMINISTRACION_NO_DISPONIBLE"

    def __init__(self, mensaje: str = "El servicio de administración no está disponible.") -> None:
        super().__init__(mensaje)


@runtime_checkable
class ClienteAdministracion(Protocol):
    es_simulado: bool

    def enviar(self, metodo: str, ruta: str, *, sesion: str, csrf: str | None,
               cuerpo: dict[str, Any] | None) -> tuple[int, Any]: ...


class _SinRedirecciones(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return None


class ClienteAdministracionCloudRun:
    es_simulado = False

    def __init__(self, url: str, audiencia: str) -> None:
        if not url.startswith("https://") or not audiencia.startswith("https://"):
            raise ValueError("El servicio de administración solo se invoca por HTTPS.")
        self.url = url.rstrip("/")
        self.audiencia = audiencia
        self._abridor = urllib.request.build_opener(_SinRedirecciones())

    def _id_token(self) -> str:
        consulta = urllib.parse.urlencode({"audience": self.audiencia})
        peticion = urllib.request.Request(f"{URL_METADATOS_IDENTIDAD}?{consulta}",
                                          headers={"Metadata-Flavor": "Google"})
        with self._abridor.open(peticion, timeout=5) as respuesta:
            token = respuesta.read().decode("ascii").strip()
        if not token:
            raise AdministracionNoDisponible()
        return token

    def enviar(self, metodo: str, ruta: str, *, sesion: str, csrf: str | None,
               cuerpo: dict[str, Any] | None) -> tuple[int, Any]:
        if not _RUTA_PERMITIDA.fullmatch(ruta):
            raise ValueError("Ruta de administración no permitida.")
        try:
            cabeceras = {
                "X-Serverless-Authorization": f"Bearer {self._id_token()}",
                CABECERA_SESION_REENVIADA: sesion,
                "Accept": "application/json",
            }
            if csrf:
                cabeceras[CABECERA_CSRF] = csrf
            datos = None
            if cuerpo is not None:
                datos = json.dumps(cuerpo).encode()
                cabeceras["Content-Type"] = "application/json"
            peticion = urllib.request.Request(self.url + ruta, data=datos, method=metodo, headers=cabeceras)
            try:
                with self._abridor.open(peticion, timeout=TIEMPO_ESPERA_SEGUNDOS) as respuesta:
                    return respuesta.status, json.loads(respuesta.read() or b"null")
            except urllib.error.HTTPError as error:
                if error.code in (301, 302, 303, 307, 308) or error.code >= 500 and error.code != 503:
                    raise AdministracionNoDisponible() from None
                return error.code, json.loads(error.read() or b"null")
        except AdministracionNoDisponible:
            raise
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            # Incluye 401/403 de Cloud Run con cuerpo no JSON: nunca se reenvían detalles.
            raise AdministracionNoDisponible() from None
