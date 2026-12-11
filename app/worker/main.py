"""Fase 4 (PT-03, APROBADO 2026-12-10): servicio consumidor PRIVADO de Pub/Sub push.

Despliegue previsto: Cloud Run con `--no-allow-unauthenticated`; la
suscripción push firma cada entrega con un token OIDC de la cuenta de servicio
configurada y Cloud Run exige `roles/run.invoker` (primera barrera, IAM).

Segunda barrera, en la aplicación (no confía en cabeceras declaradas por el
emisor): el token `Authorization: Bearer` debe ser un ID token de Google
válido (firma, emisor, caducidad), con la audiencia configurada y emitido para
la cuenta de servicio de la suscripción con correo verificado.

- Falla cerrada: sin audiencia y cuenta de servicio configuradas no arranca
  (en ningún entorno); un verificador simulado solo se acepta con
  ENVIRONMENT=test fuera de Cloud Run.
- ACK solo tras el commit: `procesar_evento` confirma la transacción antes de
  devolver; únicamente entonces se responde 204.
- Sin pérdida silenciosa: un mensaje inválido o un fallo devuelven un código
  no 2xx; Pub/Sub lo reintenta y, agotados los intentos de la suscripción, lo
  envía al tema de mensajes fallidos (dead letter) para revisión.
- Sin OpenAPI ni documentación pública. Usa el rol de BD `stockalert_consumidor`.

Ejecución: `uvicorn app.worker.main:create_worker_app --factory`.
"""

import json
import logging
from typing import Any, Protocol

from fastapi import FastAPI, Request, Response
from sqlalchemy import text

from app.core.config import Settings, es_entorno_cloud, get_settings
from app.db.session import crear_engine, crear_session_factory
from app.eventos.pubsub import respuesta_push

registro = logging.getLogger("stockalert.worker")

RUTA_PUSH = "/pubsub/push"
EMISORES_GOOGLE = ("accounts.google.com", "https://accounts.google.com")
TAMANO_MAXIMO_BYTES = 1_048_576


class ConsumidorNoDisponible(RuntimeError):
    """Configuración insuficiente para proteger el endpoint push: no se arranca."""


class TokenPushInvalido(Exception):
    pass


class VerificadorPush(Protocol):
    def verificar(self, token: str) -> None:
        """Lanza TokenPushInvalido si el token no autoriza la entrega."""
        ...


class VerificadorOidcGoogle:
    """Verifica el ID token OIDC de la suscripción push con `google-auth`."""

    es_simulado = False

    def __init__(self, audiencia: str, cuenta_servicio: str) -> None:
        self.audiencia, self.cuenta_servicio = audiencia, cuenta_servicio
        import google.auth.transport.requests

        self._peticion = google.auth.transport.requests.Request()

    def verificar(self, token: str) -> None:
        from google.oauth2 import id_token

        try:
            datos = id_token.verify_oauth2_token(token, self._peticion, audience=self.audiencia)
        except Exception:  # noqa: BLE001 - firma, caducidad, audiencia o red: siempre rechazo
            raise TokenPushInvalido("Token OIDC no válido.") from None
        validar_claims(datos, self.audiencia, self.cuenta_servicio)


def validar_claims(datos: dict[str, Any], audiencia: str, cuenta_servicio: str) -> None:
    if datos.get("iss") not in EMISORES_GOOGLE:
        raise TokenPushInvalido("Emisor no admitido.")
    if datos.get("aud") != audiencia:
        raise TokenPushInvalido("Audiencia no admitida.")
    if datos.get("email") != cuenta_servicio or datos.get("email_verified") is not True:
        raise TokenPushInvalido("Cuenta de servicio no autorizada.")


def exigir_verificador(settings: Settings, verificador: VerificadorPush | None) -> VerificadorPush:
    if verificador is None:
        if not settings.pubsub_push_audiencia or not settings.pubsub_push_cuenta_servicio:
            raise ConsumidorNoDisponible(
                "El consumidor push exige PUBSUB_PUSH_AUDIENCIA y PUBSUB_PUSH_CUENTA_SERVICIO.")
        return VerificadorOidcGoogle(settings.pubsub_push_audiencia, settings.pubsub_push_cuenta_servicio)
    if type(verificador) is VerificadorOidcGoogle:
        return verificador
    if (getattr(verificador, "es_simulado", False) is True and settings.environment == "test"
            and not es_entorno_cloud(settings)):
        return verificador
    raise ConsumidorNoDisponible("Solo se admite el verificador OIDC real o, en pruebas aisladas, uno simulado.")


def _token_bearer(request: Request) -> str | None:
    cabecera = request.headers.get("authorization", "")
    esquema, _, token = cabecera.partition(" ")
    if esquema.lower() != "bearer" or not token.strip() or " " in token.strip():
        return None
    return token.strip()


def create_worker_app(settings: Settings | None = None, *, verificador_push: VerificadorPush | None = None) -> FastAPI:
    settings = settings or get_settings()
    verificador = exigir_verificador(settings, verificador_push)
    app = FastAPI(title="StockAlert Cloud — consumidor de eventos", version="0.1.0",
                  docs_url=None, redoc_url=None, openapi_url=None)
    engine = crear_engine(settings)
    factory = crear_session_factory(engine)
    app.state.settings, app.state.engine, app.state.session_factory = settings, engine, factory

    @app.get("/salud")
    def salud() -> dict[str, str]:
        with engine.connect() as conexion:
            conexion.execute(text("SELECT 1"))
        return {"estado": "ok"}

    @app.post(RUTA_PUSH)
    async def recibir_push(request: Request) -> Response:
        token = _token_bearer(request)
        if token is None:
            return Response(status_code=401)
        try:
            verificador.verificar(token)
        except TokenPushInvalido:
            registro.warning("Entrega push rechazada: token no válido.")
            return Response(status_code=403)
        cuerpo = await request.body()
        if len(cuerpo) > TAMANO_MAXIMO_BYTES:
            return Response(status_code=413)
        try:
            envoltura = json.loads(cuerpo)
        except ValueError:
            envoltura = None
        # Síncrono a propósito: la respuesta sale después del commit.
        estado = await _en_hilo(respuesta_push, factory, settings.chain_timezone, envoltura)
        return Response(status_code=estado)

    return app


async def _en_hilo(funcion, *args):  # type: ignore[no-untyped-def]
    from starlette.concurrency import run_in_threadpool

    return await run_in_threadpool(funcion, *args)
