"""Fase 4, F4-3: consumidor idempotente (sin transporte real ni GCP)."""

import json
import threading
import uuid

import pytest
from sqlalchemy import func, select

from app.models import Alerta, EventoProcesado, OutboxEvento
from app.services import consumidor_eventos
from app.services.alertas import ABIERTA, SIN_CAMBIO
from app.services.consumidor_eventos import (
    DUPLICADO,
    IGNORADO,
    PROCESADO,
    EventoInvalido,
    decodificar,
    procesar_evento,
    procesar_lote,
)
from app.services.inventario import bloquear_lote_en_sede, desbloquear_lote_en_sede
from app.services.publicador_outbox import MensajeEvento, publicar_pendientes
from app.services.registro import registrar_evento
from tests.conftest import Datos, crear_existencia, dias
from tests.test_alertas_stock_minimo import alertas, fijar, umbral


def mensaje(tipo: str, agregado_id: str = "1", payload: dict | None = None, id_: str | None = None) -> dict:
    return {"id": id_ or str(uuid.uuid4()), "tipo_evento": tipo, "agregado": "x", "agregado_id": agregado_id,
            "payload": payload or {}, "creado_en": "2026-12-10T00:00:00+00:00"}


def contar(factory, modelo, *condiciones) -> int:  # type: ignore[no-untyped-def]
    with factory() as s:
        return s.scalar(select(func.count()).select_from(modelo).where(*condiciones))


@pytest.fixture
def zona(settings) -> str:
    return settings.chain_timezone


def test_inventario_actualizado_abre_alerta_y_el_duplicado_no_repite(factory, zona, datos: Datos):
    umbral(factory, datos.norte, datos.acetaminofen, 5)
    umbral(factory, datos.norte, datos.ibuprofeno, 5)
    m = mensaje("INVENTARIO_ACTUALIZADO", str(datos.norte), {"presentaciones": [datos.ibuprofeno, datos.acetaminofen]})
    r = procesar_evento(factory, zona, m)
    assert r.resultado == PROCESADO and [e.resultado for e in r.evaluaciones] == [ABIERTA, ABIERTA]
    assert procesar_evento(factory, zona, m).resultado == DUPLICADO
    assert len(alertas(factory)) == 2 and contar(factory, EventoProcesado) == 1


def test_eventos_de_reserva_reevaluan_la_sede_de_recogida(factory, zona, reloj, datos: Datos):
    _, eid = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                              fabricante_id=datos.fab_alfa, numero="R1", vence=dias(reloj, 90), fisica=10)
    umbral(factory, datos.norte, datos.acetaminofen, 7)
    carga = {"sede_recogida_id": datos.norte, "sede_solicitante_id": datos.centro, "presentacion_id": datos.acetaminofen}
    fijar(factory, eid, cantidad_reservada=3)
    r = procesar_evento(factory, zona, mensaje("RESERVA_ACTIVA", "9", carga))
    assert [(e.sede_id, e.disponible, e.resultado) for e in r.evaluaciones] == [(datos.norte, 7, ABIERTA)]
    fijar(factory, eid, cantidad_reservada=0)
    r = procesar_evento(factory, zona, mensaje("RESERVA_CANCELADA", "9", carga))
    assert r.evaluaciones[0].resultado == "CERRADA"
    assert alertas(factory, datos.centro) == []


def test_bloqueo_y_desbloqueo_emiten_y_se_consumen(factory, zona, reloj, datos: Datos):
    lote, _ = crear_existencia(factory, sede_id=datos.sur, presentacion_id=datos.ibuprofeno,
                               fabricante_id=datos.fab_alfa, numero="B1", vence=dias(reloj, 90), fisica=20)
    umbral(factory, datos.sur, datos.ibuprofeno, 5)
    with factory() as s, s.begin():
        bloquear_lote_en_sede(s, datos.admin, reloj, datos.sur, lote, "Retiro sanitario")
    with factory() as s, s.begin():
        desbloquear_lote_en_sede(s, datos.admin, datos.sur, lote, "Liberado")

    class Memoria:
        mensajes: list[MensajeEvento] = []

        def publicar(self, m: MensajeEvento) -> None:
            self.mensajes.append(m)

    p = Memoria()
    publicar_pendientes(factory, p)
    por_tipo = {m.tipo_evento: m for m in p.mensajes}
    assert {"LOTE_BLOQUEADO", "LOTE_DESBLOQUEADO"} <= set(por_tipo)
    # Transporte simulado: serialización JSON de ida y vuelta.
    bloqueo = procesar_evento(factory, zona, decodificar(json.dumps(por_tipo["LOTE_BLOQUEADO"].como_dict()).encode()))
    assert [(e.disponible, e.resultado) for e in bloqueo.evaluaciones] == [(20, SIN_CAMBIO)]  # ya desbloqueado
    assert procesar_evento(factory, zona, por_tipo["LOTE_DESBLOQUEADO"].como_dict()).resultado == PROCESADO


def test_tipo_no_admitido_se_ignora_una_vez(factory, zona, datos: Datos):
    m = mensaje("CATALOGO_RENOMBRADO", "1", {"x": 1})
    assert procesar_evento(factory, zona, m).resultado == IGNORADO
    assert procesar_evento(factory, zona, m).resultado == DUPLICADO
    with factory() as s:
        assert s.scalar(select(EventoProcesado.resultado)) == "IGNORADO"
    assert alertas(factory) == []


@pytest.mark.parametrize("m", [
    {},
    {"id": "no-uuid", "tipo_evento": "INVENTARIO_ACTUALIZADO", "agregado_id": "1", "payload": {}},
    mensaje("", "1"),
    mensaje("INVENTARIO_ACTUALIZADO", "abc", {"presentaciones": [1]}),
    mensaje("INVENTARIO_ACTUALIZADO", "1", {"presentaciones": "1"}),
    mensaje("INVENTARIO_ACTUALIZADO", "1", {"presentaciones": [True]}),
    mensaje("RESERVA_ACTIVA", "1", {"sede_recogida_id": 1}),
    mensaje("LOTE_BLOQUEADO", "1", {"sede_id": 1, "lote_id": 999999}),
    {**mensaje("RESERVA_ACTIVA"), "payload": [1]},
])
def test_mensajes_invalidos_no_se_registran(factory, zona, datos: Datos, m):
    with pytest.raises(EventoInvalido):
        procesar_evento(factory, zona, m)
    assert contar(factory, EventoProcesado) == 0


@pytest.mark.parametrize("datos_brutos", [b"no json", b"[1, 2]", b"\xff\xfe"])
def test_decodificar_rechaza_mensajes_mal_formados(datos_brutos):
    with pytest.raises(EventoInvalido):
        decodificar(datos_brutos)


def test_fallo_al_procesar_permite_el_reintento(factory, zona, datos: Datos, monkeypatch):
    umbral(factory, datos.centro, datos.ibuprofeno, 5)
    m = mensaje("INVENTARIO_ACTUALIZADO", str(datos.centro), {"presentaciones": [datos.ibuprofeno]})
    original = consumidor_eventos.evaluar_stock_minimo

    def falla(*a, **k):  # type: ignore[no-untyped-def]
        raise ConnectionError("BD caída")

    monkeypatch.setattr(consumidor_eventos, "evaluar_stock_minimo", falla)
    with pytest.raises(ConnectionError):
        procesar_evento(factory, zona, m)
    assert contar(factory, EventoProcesado) == 0 and alertas(factory) == []  # todo deshecho
    monkeypatch.setattr(consumidor_eventos, "evaluar_stock_minimo", original)
    assert procesar_evento(factory, zona, m).resultado == PROCESADO
    assert len(alertas(factory)) == 1


def test_copias_concurrentes_del_mismo_evento(factory, zona, datos: Datos):
    umbral(factory, datos.norte, datos.acetaminofen, 5)
    m = mensaje("INVENTARIO_ACTUALIZADO", str(datos.norte), {"presentaciones": [datos.acetaminofen]})
    n = 8
    barrera = threading.Barrier(n)
    resultados: list[str] = []
    errores: list[BaseException] = []

    def tarea() -> None:
        try:
            barrera.wait()
            resultados.append(procesar_evento(factory, zona, m).resultado)
        except BaseException as e:  # noqa: BLE001
            errores.append(e)

    hilos = [threading.Thread(target=tarea) for _ in range(n)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(30)
    assert errores == []
    assert sorted(resultados) == sorted([PROCESADO] + [DUPLICADO] * (n - 1))
    assert len(alertas(factory)) == 1


def test_eventos_distintos_concurrentes_sobre_varios_pares(factory, zona, datos: Datos):
    for sede in (datos.centro, datos.norte):
        for pres in (datos.acetaminofen, datos.ibuprofeno):
            umbral(factory, sede, pres, 1)
    # Pares en orden distinto en cada mensaje: el orden fijo de bloqueos evita interbloqueos.
    pares = [datos.acetaminofen, datos.ibuprofeno]
    mensajes = [mensaje("INVENTARIO_ACTUALIZADO", str(sede), {"presentaciones": pares if i % 2 else pares[::-1]})
                for i in range(10) for sede in (datos.centro, datos.norte)]
    errores: list[BaseException] = []
    barrera = threading.Barrier(len(mensajes))

    def tarea(m: dict) -> None:
        try:
            barrera.wait()
            procesar_evento(factory, zona, m)
        except BaseException as e:  # noqa: BLE001
            errores.append(e)

    hilos = [threading.Thread(target=tarea, args=(m,)) for m in mensajes]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(60)
    assert errores == []
    assert len(alertas(factory)) == 4 and contar(factory, EventoProcesado) == len(mensajes)
    with factory() as s:
        assert s.scalar(select(func.count()).select_from(Alerta).where(Alerta.estado == "ABIERTA")) == 4


def test_procesar_lote_aisla_fallos(factory, zona, datos: Datos):
    umbral(factory, datos.sur, datos.acetaminofen, 2)
    buenos = mensaje("INVENTARIO_ACTUALIZADO", str(datos.sur), {"presentaciones": [datos.acetaminofen]})
    resultados = procesar_lote(factory, zona, [mensaje("RESERVA_ACTIVA", "1", {}), buenos, buenos])
    assert isinstance(resultados[0], EventoInvalido)
    assert [r.resultado for r in resultados[1:]] == [PROCESADO, DUPLICADO]


def test_extremo_a_extremo_outbox_publicador_consumidor(factory, zona, datos: Datos):
    umbral(factory, datos.centro, datos.acetaminofen, 0)
    with factory() as s, s.begin():
        registrar_evento(s, tipo_evento="INVENTARIO_ACTUALIZADO", agregado="sede", agregado_id=datos.centro,
                         payload={"movimiento_id": 1, "tipo": "SALIDA", "presentaciones": [datos.acetaminofen]})
    entregados: list[bytes] = []

    class Transporte:
        def publicar(self, m: MensajeEvento) -> None:
            entregados.append(json.dumps(m.como_dict()).encode())

    publicar_pendientes(factory, Transporte())
    entregados.append(entregados[0])  # entrega duplicada (at-least-once)
    resultados = [procesar_evento(factory, zona, decodificar(d)).resultado for d in entregados]
    assert resultados == [PROCESADO, DUPLICADO]
    assert len(alertas(factory)) == 1
    assert contar(factory, OutboxEvento, OutboxEvento.publicado_en.is_(None)) == 0
