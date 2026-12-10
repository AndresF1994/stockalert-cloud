"""Fase 4, F4-6: adaptadores de transporte Pub/Sub (preparados, SIN desplegar).

Sin dependencias nuevas: la API REST oficial de Pub/Sub
(`POST https://pubsub.googleapis.com/v1/projects/{p}/topics/{t}:publish`) con
`urllib` y Application Default Credentials (`google-auth`, ya instalado por
firebase-admin). Las pruebas sustituyen el abridor HTTP y las credenciales: no
hay llamadas reales a GCP.

- `PublicadorPubSub` implementa `PublicadorEventos` (F4-2): devuelve solo
  cuando Pub/Sub confirma el mensaje (respuesta con `messageIds`); cualquier
  otra cosa lanza una excepción y el evento queda pendiente.
- `respuesta_push` traduce un mensaje push de Pub/Sub al consumidor (F4-3) y
  decide el código HTTP: 2xx confirma el mensaje; cualquier otro código hace que
  Pub/Sub lo reintente y, agotados los intentos de la suscripción, lo envíe al
  tema de mensajes fallidos.
- No se publica ningún endpoint: la modalidad (push a Cloud Run con OIDC o
  pull) sigue pendiente de PT-03. La autenticación del remitente (token OIDC
  de la suscripción push validado por Cloud Run IAM) no se simula aquí como
  si estuviera validada.
"""

import base64
import binascii
import json
import logging
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.services.consumidor_eventos import EventoInvalido, decodificar, procesar_evento
from app.services.publicador_outbox import MensajeEvento

registro = logging.getLogger("stockalert.pubsub")

URL_PUBLICAR = "https://pubsub.googleapis.com/v1/projects/{proyecto}/topics/{tema}:publish"
ALCANCE_PUBSUB = "https://www.googleapis.com/auth/pubsub"
TIEMPO_ESPERA_SEGUNDOS = 10
_NOMBRE = re.compile(r"^[A-Za-z][A-Za-z0-9._~%+-]{2,254}$")
_PROYECTO = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")


class ErrorPublicacion(RuntimeError):
    """Pub/Sub no confirmó el mensaje (el evento queda pendiente)."""


class _SinRedirecciones(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return None


def _token_adc() -> str:
    import google.auth
    import google.auth.transport.requests

    credenciales, _ = google.auth.default(scopes=[ALCANCE_PUBSUB])
    credenciales.refresh(google.auth.transport.requests.Request())
    return credenciales.token


class PublicadorPubSub:
    def __init__(self, proyecto: str, tema: str, *, obtener_token: Callable[[], str] = _token_adc,
                 abridor: Any = None) -> None:
        if not _PROYECTO.match(proyecto or "") or proyecto.startswith("demo-"):
            raise ValueError("Proyecto de GCP no válido para Pub/Sub.")
        if not _NOMBRE.match(tema or "") or tema.lower().startswith("goog"):
            raise ValueError("Nombre de tema de Pub/Sub no válido.")
        self.url = URL_PUBLICAR.format(proyecto=proyecto, tema=tema)
        self._obtener_token = obtener_token
        self._abridor = abridor or urllib.request.build_opener(_SinRedirecciones())

    def publicar(self, mensaje: MensajeEvento) -> None:
        cuerpo = {"messages": [{
            "data": base64.b64encode(json.dumps(mensaje.como_dict()).encode()).decode(),
            # Sin orderingKey: no se promete orden (F4-2).
            "attributes": {"evento_id": mensaje.id, "tipo_evento": mensaje.tipo_evento},
        }]}
        peticion = urllib.request.Request(
            self.url, data=json.dumps(cuerpo).encode(), method="POST",
            headers={"Authorization": f"Bearer {self._obtener_token()}", "Content-Type": "application/json"})
        try:
            with self._abridor.open(peticion, timeout=TIEMPO_ESPERA_SEGUNDOS) as respuesta:
                datos = json.loads(respuesta.read() or b"{}")
                if respuesta.status != 200 or not datos.get("messageIds"):
                    raise ErrorPublicacion("Pub/Sub no confirmó el mensaje.")
        except urllib.error.HTTPError as error:
            raise ErrorPublicacion(f"Pub/Sub respondió {error.code}.") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise ErrorPublicacion("Pub/Sub no está disponible.") from None


def mensaje_de_push(envoltura: Any) -> dict[str, Any]:
    """Extrae el evento de la envoltura push de Pub/Sub (`{"message": {"data": …}}`)."""
    if not isinstance(envoltura, dict) or not isinstance(envoltura.get("message"), dict):
        raise EventoInvalido("Envoltura push de Pub/Sub no válida.")
    datos = envoltura["message"].get("data")
    if not isinstance(datos, str):
        raise EventoInvalido("El mensaje push no tiene datos.")
    try:
        crudo = base64.b64decode(datos, validate=True)
    except (binascii.Error, ValueError):
        raise EventoInvalido("Datos del mensaje push no válidos.") from None
    return decodificar(crudo)


def respuesta_push(factory: sessionmaker[Session], zona: str, envoltura: Any) -> int:
    """Código HTTP para un mensaje push:
    - 204: procesado, duplicado o ignorado (se confirma).
    - 400: mensaje inválido (no se confirma; tras los intentos configurados en la
      suscripción va al tema de mensajes fallidos para revisión; nunca se pierde
      en silencio).
    - 503: fallo transitorio (Pub/Sub reintenta con espera)."""
    try:
        procesar_evento(factory, zona, mensaje_de_push(envoltura))
    except EventoInvalido as error:
        registro.error("Mensaje push inválido: %s", error)
        return 400
    except Exception as error:  # noqa: BLE001
        registro.warning("Fallo transitorio al procesar un mensaje push: %s", type(error).__name__)
        return 503
    return 204
