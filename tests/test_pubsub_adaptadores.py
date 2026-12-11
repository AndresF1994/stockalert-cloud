"""Fase 4, F4-6: adaptadores Pub/Sub sin red ni GCP (abridor y token simulados).

Comprueban el formato de las peticiones y el manejo de errores; NO demuestran
la configuración real de Pub/Sub, IAM ni OIDC.
"""

import base64
import io
import json
import urllib.error
import uuid
from datetime import UTC, datetime

import pytest

from app.eventos import pubsub
from app.eventos.pubsub import ErrorPublicacion, PublicadorPubSub, respuesta_push
from app.models import EventoProcesado, OutboxEvento
from app.services.publicador_outbox import MensajeEvento, publicar_pendientes
from app.services.registro import registrar_evento
from tests.conftest import Datos
from tests.test_alertas_stock_minimo import alertas, umbral


class _Respuesta:
    def __init__(self, estado: int, cuerpo: bytes) -> None:
        self.status, self._cuerpo = estado, cuerpo

    def read(self) -> bytes:
        return self._cuerpo

    def __enter__(self):  # type: ignore[no-untyped-def]
        return self

    def __exit__(self, *a) -> None:  # type: ignore[no-untyped-def]
        return None


class Abridor:
    def __init__(self, *respuestas) -> None:  # type: ignore[no-untyped-def]
        self.respuestas, self.peticiones = list(respuestas), []

    def open(self, peticion, timeout=None):  # type: ignore[no-untyped-def]
        self.peticiones.append((peticion, timeout))
        r = self.respuestas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def mensaje() -> MensajeEvento:
    return MensajeEvento(id=str(uuid.uuid4()), tipo_evento="INVENTARIO_ACTUALIZADO", agregado="sede",
                         agregado_id="1", payload={"presentaciones": [1]}, creado_en=datetime.now(UTC))


def publicador(abridor: Abridor) -> PublicadorPubSub:
    return PublicadorPubSub("stockalert-prueba", "stockalert-eventos", obtener_token=lambda: "tok-falso",
                            abridor=abridor)


def test_publica_con_el_formato_de_la_api_rest():
    abridor = Abridor(_Respuesta(200, b'{"messageIds": ["123"]}'))
    m = mensaje()
    publicador(abridor).publicar(m)
    ((peticion, timeout),) = abridor.peticiones
    assert peticion.full_url == "https://pubsub.googleapis.com/v1/projects/stockalert-prueba/topics/stockalert-eventos:publish"
    assert peticion.get_method() == "POST" and timeout == pubsub.TIEMPO_ESPERA_SEGUNDOS
    assert peticion.get_header("Authorization") == "Bearer tok-falso"
    (enviado,) = json.loads(peticion.data)["messages"]
    assert "orderingKey" not in enviado
    assert enviado["attributes"] == {"evento_id": m.id, "tipo_evento": "INVENTARIO_ACTUALIZADO"}
    assert json.loads(base64.b64decode(enviado["data"])) == m.como_dict()


@pytest.mark.parametrize("respuesta", [
    _Respuesta(200, b"{}"),
    _Respuesta(200, b"no json"),
    urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b"")),
    urllib.error.HTTPError("u", 500, "x", {}, io.BytesIO(b"")),
    urllib.error.URLError("sin red"),
    TimeoutError(),
])
def test_sin_confirmacion_lanza_error(respuesta):
    with pytest.raises(ErrorPublicacion):
        publicador(Abridor(respuesta)).publicar(mensaje())


@pytest.mark.parametrize("proyecto,tema", [("", "t-ok"), ("demo-proyecto", "eventos"), ("Mayus", "eventos"),
                                           ("stockalert-prueba", "goog-tema"), ("stockalert-prueba", "a/b"),
                                           ("stockalert-prueba", "")])
def test_nombres_validados(proyecto, tema):
    with pytest.raises(ValueError):
        PublicadorPubSub(proyecto, tema, obtener_token=lambda: "x", abridor=Abridor())


def test_con_el_publicador_del_outbox_un_fallo_deja_el_evento_pendiente(factory, datos: Datos):
    with factory() as s, s.begin():
        registrar_evento(s, tipo_evento="INVENTARIO_ACTUALIZADO", agregado="sede", agregado_id=1, payload={})
    caido = publicador(Abridor(urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(b""))))
    assert publicar_pendientes(factory, caido) == (0, 1)
    with factory() as s:
        evento = s.query(OutboxEvento).one()
        assert evento.publicado_en is None and evento.ultimo_error == "ErrorPublicacion"


def envoltura(evento: dict) -> dict:
    return {"message": {"data": base64.b64encode(json.dumps(evento).encode()).decode(), "messageId": "1"},
            "subscription": "projects/p/subscriptions/s"}


def test_push_procesa_confirma_y_desduplica(factory, settings, datos: Datos):
    umbral(factory, datos.norte, datos.acetaminofen, 1)
    evento = {"id": str(uuid.uuid4()), "tipo_evento": "INVENTARIO_ACTUALIZADO", "agregado": "sede",
              "agregado_id": str(datos.norte), "payload": {"presentaciones": [datos.acetaminofen]}}
    assert respuesta_push(factory, settings.chain_timezone, envoltura(evento)) == 204
    assert respuesta_push(factory, settings.chain_timezone, envoltura(evento)) == 204  # reentrega
    assert len(alertas(factory)) == 1
    with factory() as s:
        assert s.query(EventoProcesado).count() == 1


@pytest.mark.parametrize("cuerpo", [None, [], {}, {"message": "x"}, {"message": {}}, {"message": {"data": "%%%"}},
                                    {"message": {"data": base64.b64encode(b"no json").decode()}},
                                    envoltura({"id": "x"})])
def test_push_invalido_no_se_confirma(factory, settings, datos: Datos, cuerpo):
    assert respuesta_push(factory, settings.chain_timezone, cuerpo) == 400
    with factory() as s:
        assert s.query(EventoProcesado).count() == 0


def test_push_con_fallo_transitorio_pide_reintento(factory, settings, datos: Datos, monkeypatch):
    def caida(*a, **k):  # type: ignore[no-untyped-def]
        raise ConnectionError

    monkeypatch.setattr(pubsub, "procesar_evento", caida)
    evento = {"id": str(uuid.uuid4()), "tipo_evento": "INVENTARIO_ACTUALIZADO", "agregado_id": "1",
              "payload": {"presentaciones": [1]}}
    assert respuesta_push(factory, settings.chain_timezone, envoltura(evento)) == 503


def test_el_servicio_publico_no_expone_el_consumidor(client):
    rutas = client.get("/openapi.json").json()["paths"]
    assert not any("pubsub" in r or "eventos" in r or "push" in r for r in rutas)
