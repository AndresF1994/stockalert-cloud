"""Fase 4 (PT-03): consumidor push privado y Job del publicador, sin GCP.

El verificador OIDC se simula SOLO para probar la segunda barrera de la
aplicación; no demuestra la configuración IAM/OIDC real de Cloud Run.
"""

import base64
import json
import threading
import uuid

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.eventos import pubsub
from app.models import EventoProcesado
from app.services import consumidor_eventos
from app.services.publicador_outbox import MensajeEvento
from app.services.registro import registrar_evento
from app.worker import main as worker
from app.worker.main import (
    RUTA_PUSH,
    ConsumidorNoDisponible,
    TokenPushInvalido,
    VerificadorOidcGoogle,
    create_worker_app,
    validar_claims,
)
from scripts import publicar_outbox
from tests.conftest import Datos
from tests.test_alertas_stock_minimo import alertas, umbral

AUDIENCIA = "https://stockalert-worker-ejemplo.a.run.app/pubsub/push"
CUENTA = "sa-pubsub-push@stockalert-prueba.iam.gserviceaccount.com"


class VerificadorSimulado:
    es_simulado = True

    def verificar(self, token: str) -> None:
        if token != "oidc-valido":
            raise TokenPushInvalido("no")


@pytest.fixture
def cliente(settings, engine):
    app = create_worker_app(settings, verificador_push=VerificadorSimulado())
    with TestClient(app) as c:
        yield c
    app.state.engine.dispose()


AUT = {"Authorization": "Bearer oidc-valido"}


def evento(datos: Datos, id_: str | None = None) -> dict:
    return {"id": id_ or str(uuid.uuid4()), "tipo_evento": "INVENTARIO_ACTUALIZADO", "agregado": "sede",
            "agregado_id": str(datos.norte), "payload": {"presentaciones": [datos.acetaminofen]}}


def envoltura(ev: dict) -> dict:
    return {"message": {"data": base64.b64encode(json.dumps(ev).encode()).decode(), "messageId": "m1"},
            "subscription": "projects/p/subscriptions/s"}


def procesados(factory) -> int:  # type: ignore[no-untyped-def]
    with factory() as s:
        return s.query(EventoProcesado).count()


# ----------------------------------------------------------------- autenticación


@pytest.mark.parametrize("cabeceras", [
    {},
    {"Authorization": "Basic abc"},
    {"Authorization": "Bearer"},
    {"X-Serverless-Authorization": "Bearer oidc-valido"},
    {"X-Goog-Authenticated-User-Email": CUENTA, "X-Cloud-Trace-Context": "x"},
])
def test_sin_bearer_responde_401_y_no_procesa(cliente, factory, datos: Datos, cabeceras):
    assert cliente.post(RUTA_PUSH, json=envoltura(evento(datos)), headers=cabeceras).status_code == 401
    assert procesados(factory) == 0


def test_token_no_valido_responde_403(cliente, factory, datos: Datos):
    r = cliente.post(RUTA_PUSH, json=envoltura(evento(datos)), headers={"Authorization": "Bearer otro"})
    assert r.status_code == 403 and procesados(factory) == 0


@pytest.mark.parametrize("cambio", [{"iss": "https://evil.example"}, {"aud": "https://otra.run.app"},
                                    {"email": "otra@stockalert-prueba.iam.gserviceaccount.com"},
                                    {"email_verified": False}, {"email_verified": "true"}])
def test_validacion_de_claims(cambio):
    claims = {"iss": "https://accounts.google.com", "aud": AUDIENCIA, "email": CUENTA, "email_verified": True}
    validar_claims(claims, AUDIENCIA, CUENTA)
    with pytest.raises(TokenPushInvalido):
        validar_claims({**claims, **cambio}, AUDIENCIA, CUENTA)


def test_verificador_real_delega_en_google_auth(monkeypatch):
    from google.oauth2 import id_token

    recibido = {}

    def verificar(token, peticion, audience):  # type: ignore[no-untyped-def]
        recibido.update(token=token, audience=audience)
        if token == "roto":
            raise ValueError("firma")
        return {"iss": "accounts.google.com", "aud": audience, "email": CUENTA, "email_verified": True}

    monkeypatch.setattr(id_token, "verify_oauth2_token", verificar)
    v = VerificadorOidcGoogle(AUDIENCIA, CUENTA)
    v.verificar("tok")
    assert recibido == {"token": "tok", "audience": AUDIENCIA}
    with pytest.raises(TokenPushInvalido):
        v.verificar("roto")
    with pytest.raises(TokenPushInvalido):
        VerificadorOidcGoogle(AUDIENCIA, "otra@stockalert-prueba.iam.gserviceaccount.com").verificar("tok")


def test_falla_cerrada_sin_configuracion(settings, monkeypatch):
    with pytest.raises(ConsumidorNoDisponible):
        create_worker_app(settings)  # sin audiencia ni cuenta
    with pytest.raises(ConsumidorNoDisponible):
        create_worker_app(settings.model_copy(update={"pubsub_push_audiencia": AUDIENCIA}))
    with pytest.raises(ConsumidorNoDisponible):
        create_worker_app(settings.model_copy(update={"environment": "local"}), verificador_push=VerificadorSimulado())
    monkeypatch.setenv("K_SERVICE", "stockalert-worker")
    with pytest.raises(ConsumidorNoDisponible):
        create_worker_app(settings, verificador_push=VerificadorSimulado())
    monkeypatch.delenv("K_SERVICE")

    class SinMarca:
        def verificar(self, token: str) -> None:
            return None

    with pytest.raises(ConsumidorNoDisponible):
        create_worker_app(settings, verificador_push=SinMarca())  # type: ignore[arg-type]


def test_con_configuracion_usa_el_verificador_real(settings):
    s = settings.model_copy(update={"pubsub_push_audiencia": AUDIENCIA, "pubsub_push_cuenta_servicio": CUENTA})
    app = create_worker_app(s)
    assert app.state.engine is not None
    app.state.engine.dispose()


@pytest.mark.parametrize("campo,valor", [("pubsub_push_audiencia", "http://worker.run.app"),
                                         ("pubsub_push_audiencia", "https://u:p@worker.run.app"),
                                         ("pubsub_push_cuenta_servicio", "persona@gmail.com"),
                                         ("pubsub_push_cuenta_servicio", "sa@proyecto.iam.gserviceaccount.com.evil")])
def test_configuracion_invalida(campo, valor):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="postgresql+psycopg://u:p@h:1/x", **{campo: valor})  # type: ignore[call-arg]


def test_sin_documentacion_publica(cliente):
    for ruta in ("/docs", "/openapi.json", "/redoc", "/sedes", "/sesiones"):
        assert cliente.get(ruta).status_code == 404, ruta
    assert cliente.get("/salud").status_code == 200


# ----------------------------------------------------------------- procesamiento, ACK y reintentos


def test_entrega_valida_confirma_tras_el_commit_y_desduplica(cliente, factory, datos: Datos):
    umbral(factory, datos.norte, datos.acetaminofen, 1)
    cuerpo = envoltura(evento(datos))
    assert cliente.post(RUTA_PUSH, json=cuerpo, headers=AUT).status_code == 204
    assert procesados(factory) == 1 and len(alertas(factory)) == 1  # ya confirmado al responder
    assert cliente.post(RUTA_PUSH, json=cuerpo, headers=AUT).status_code == 204  # reentrega
    assert procesados(factory) == 1 and len(alertas(factory)) == 1


@pytest.mark.parametrize("cuerpo", [b"no json", b"[]", json.dumps({"message": {}}).encode(),
                                    json.dumps({"message": {"data": "%%"}}).encode()])
def test_mensaje_malformado_no_se_confirma(cliente, factory, datos: Datos, cuerpo):
    r = cliente.post(RUTA_PUSH, content=cuerpo, headers={**AUT, "Content-Type": "application/json"})
    assert r.status_code == 400 and procesados(factory) == 0  # Pub/Sub reintenta y luego dead letter


def test_cuerpo_demasiado_grande(cliente, datos: Datos):
    r = cliente.post(RUTA_PUSH, content=b"x" * (worker.TAMANO_MAXIMO_BYTES + 1), headers=AUT)
    assert r.status_code == 413


def test_fallo_antes_del_commit_pide_reintento_sin_efectos(cliente, factory, datos: Datos, monkeypatch):
    umbral(factory, datos.norte, datos.acetaminofen, 1)
    original = consumidor_eventos.evaluar_stock_minimo

    def falla(*a, **k):  # type: ignore[no-untyped-def]
        raise ConnectionError

    monkeypatch.setattr(consumidor_eventos, "evaluar_stock_minimo", falla)
    cuerpo = envoltura(evento(datos))
    assert cliente.post(RUTA_PUSH, json=cuerpo, headers=AUT).status_code == 503
    assert procesados(factory) == 0 and alertas(factory) == []
    monkeypatch.setattr(consumidor_eventos, "evaluar_stock_minimo", original)
    assert cliente.post(RUTA_PUSH, json=cuerpo, headers=AUT).status_code == 204
    assert len(alertas(factory)) == 1


def test_fallo_despues_del_commit_reentrega_sin_duplicar(cliente, factory, datos: Datos, monkeypatch):
    """Si la respuesta se pierde tras el commit, Pub/Sub reentrega y el
    consumidor la reconoce como duplicada."""
    umbral(factory, datos.norte, datos.acetaminofen, 1)
    original = pubsub.procesar_evento

    def confirma_y_cae(*a, **k):  # type: ignore[no-untyped-def]
        original(*a, **k)
        raise ConnectionError("respuesta perdida")

    monkeypatch.setattr(pubsub, "procesar_evento", confirma_y_cae)
    cuerpo = envoltura(evento(datos))
    assert cliente.post(RUTA_PUSH, json=cuerpo, headers=AUT).status_code == 503
    monkeypatch.setattr(pubsub, "procesar_evento", original)
    assert cliente.post(RUTA_PUSH, json=cuerpo, headers=AUT).status_code == 204
    assert procesados(factory) == 1 and len(alertas(factory)) == 1


def test_entregas_concurrentes_del_mismo_mensaje(cliente, factory, datos: Datos):
    umbral(factory, datos.norte, datos.acetaminofen, 1)
    cuerpo = envoltura(evento(datos))
    n = 8
    barrera = threading.Barrier(n)
    estados: list[int] = []

    def tarea() -> None:
        barrera.wait()
        estados.append(cliente.post(RUTA_PUSH, json=cuerpo, headers=AUT).status_code)

    hilos = [threading.Thread(target=tarea) for _ in range(n)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(60)
    assert estados == [204] * n
    assert procesados(factory) == 1 and len(alertas(factory)) == 1


# ----------------------------------------------------------------- Job del publicador


class Memoria:
    def __init__(self, fallar: bool = False) -> None:
        self.mensajes: list[MensajeEvento] = []
        self.fallar = fallar

    def publicar(self, m: MensajeEvento) -> None:
        if self.fallar:
            raise ConnectionError
        self.mensajes.append(m)


def test_job_del_publicador_vacia_el_outbox(settings, factory, datos: Datos):
    with factory() as s, s.begin():
        for i in range(7):
            registrar_evento(s, tipo_evento="INVENTARIO_ACTUALIZADO", agregado="sede", agregado_id=i, payload={})
    m = Memoria()
    assert publicar_outbox.ejecutar(settings, publicador=m, lote=3) == (7, 0)
    assert len(m.mensajes) == 7
    assert publicar_outbox.ejecutar(settings, publicador=m) == (0, 0)


def test_job_con_fallos_termina_sin_bucle_y_deja_pendientes(settings, factory, datos: Datos):
    with factory() as s, s.begin():
        registrar_evento(s, tipo_evento="X", agregado="sede", agregado_id=1, payload={})
    assert publicar_outbox.ejecutar(settings, publicador=Memoria(fallar=True), max_segundos=30) == (0, 1)


def test_job_exige_configuracion(settings):
    with pytest.raises(publicar_outbox.ConfiguracionIncompleta):
        publicar_outbox.ejecutar(settings)
    with pytest.raises(publicar_outbox.ConfiguracionIncompleta):
        publicar_outbox.ejecutar(settings.model_copy(update={"gcp_project_id": "stockalert-prueba"}))


def test_separacion_de_servicios():
    from pathlib import Path

    raiz = Path(__file__).resolve().parent.parent / "app"
    for ruta in [raiz / "main.py", *(raiz / "api").rglob("*.py"), *(raiz / "admin").rglob("*.py")]:
        contenido = ruta.read_text(encoding="utf-8")
        assert "app.worker" not in contenido and "app.eventos" not in contenido, ruta
    worker_src = (raiz / "worker" / "main.py").read_text(encoding="utf-8")
    assert "app.api" not in worker_src and "app.admin" not in worker_src
