"""Fase 4, F4-2: publicador del outbox con adaptadores simulados (sin GCP)."""

import threading
import uuid

import pytest
from sqlalchemy import select, text, update

from app.models import OutboxEvento
from app.services.publicador_outbox import (
    MensajeEvento,
    espera_segundos,
    pendientes,
    publicar_pendientes,
)
from app.services.registro import registrar_evento


class PublicadorMemoria:
    def __init__(self, fallar: set[str] | None = None, retardo: threading.Event | None = None) -> None:
        self.mensajes: list[MensajeEvento] = []
        self.fallar = fallar or set()
        self._cerrojo = threading.Lock()

    def publicar(self, mensaje: MensajeEvento) -> None:
        if mensaje.tipo_evento in self.fallar or mensaje.agregado_id in self.fallar:
            raise ConnectionError("detalle interno 9f3a con secreto=xyz")
        with self._cerrojo:
            self.mensajes.append(mensaje)


def crear_eventos(factory, n: int, tipo: str = "INVENTARIO_ACTUALIZADO") -> list[str]:  # type: ignore[no-untyped-def]
    with factory() as s, s.begin():
        for i in range(n):
            registrar_evento(s, tipo_evento=tipo, agregado="sede", agregado_id=i, payload={"i": i})
    with factory() as s:
        return [str(x) for x in s.scalars(select(OutboxEvento.id).order_by(OutboxEvento.creado_en, OutboxEvento.id))]


def evento(factory, id_: str) -> OutboxEvento:  # type: ignore[no-untyped-def]
    with factory() as s:
        return s.get_one(OutboxEvento, uuid.UUID(id_))


def vencer_esperas(factory) -> None:  # type: ignore[no-untyped-def]
    with factory() as s, s.begin():
        s.execute(update(OutboxEvento).values(siguiente_intento_en=text("clock_timestamp() - interval '1 second'"))
                  .where(OutboxEvento.siguiente_intento_en.is_not(None)))


def test_publica_y_marca(factory, datos):
    ids = crear_eventos(factory, 3)
    p = PublicadorMemoria()
    assert publicar_pendientes(factory, p) == (3, 0)
    assert [m.id for m in p.mensajes] == ids
    # Eventos de una misma transacción comparten creado_en: entre ellos no hay orden de negocio.
    m = next(x for x in p.mensajes if x.agregado_id == "0")
    assert (m.tipo_evento, m.agregado, m.payload) == ("INVENTARIO_ACTUALIZADO", "sede", {"i": 0})
    assert m.como_dict()["id"] == m.id and m.como_dict()["payload"] == {"i": 0}
    assert all(evento(factory, i).publicado_en is not None for i in ids)
    assert publicar_pendientes(factory, p) == (0, 0)  # no republica lo confirmado
    assert len(p.mensajes) == 3


def test_respeta_el_tamano_de_lote(factory, datos):
    crear_eventos(factory, 5)
    p = PublicadorMemoria()
    assert publicar_pendientes(factory, p, lote=2) == (2, 0)
    assert publicar_pendientes(factory, p, lote=10) == (3, 0)
    with pytest.raises(ValueError):
        publicar_pendientes(factory, p, lote=0)


def test_fallo_reintenta_con_espera_sin_perder_el_evento(factory, datos, caplog):
    crear_eventos(factory, 3)
    with factory() as s:
        id_fallido = str(s.scalar(select(OutboxEvento.id).where(OutboxEvento.agregado_id == "1")))
    p = PublicadorMemoria(fallar={"1"})
    assert publicar_pendientes(factory, p) == (2, 1)  # el fallo no bloquea el resto
    fallido = evento(factory, id_fallido)
    assert fallido.publicado_en is None and fallido.intentos == 1
    assert fallido.ultimo_error == "ConnectionError" and fallido.siguiente_intento_en is not None
    assert "secreto" not in caplog.text and "9f3a" not in caplog.text  # solo el tipo de error
    assert publicar_pendientes(factory, p) == (0, 0)  # aún en espera
    vencer_esperas(factory)
    assert publicar_pendientes(factory, p) == (0, 1)
    assert evento(factory, id_fallido).intentos == 2
    p.fallar.clear()
    vencer_esperas(factory)
    assert publicar_pendientes(factory, p) == (1, 0)
    publicado = evento(factory, id_fallido)
    assert publicado.publicado_en is not None and publicado.ultimo_error is None
    assert publicado.siguiente_intento_en is None and publicado.intentos == 2


def test_no_hay_limite_de_intentos(factory, datos):
    (id_,) = crear_eventos(factory, 1)
    p = PublicadorMemoria(fallar={"0"})
    for _ in range(12):
        vencer_esperas(factory)
        publicar_pendientes(factory, p)
    e = evento(factory, id_)
    assert e.intentos == 12 and e.publicado_en is None  # sigue pendiente, nunca descartado
    with factory() as s:
        assert pendientes(s)["pendientes"] == 1 and pendientes(s)["max_intentos"] == 12


def test_espera_exponencial_acotada():
    assert [espera_segundos(n) for n in (1, 2, 3, 4)] == [30, 60, 120, 240]
    assert espera_segundos(50) == 3600 and espera_segundos(0) == 30


def test_fallo_tras_publicar_produce_duplicado_no_perdida(factory, datos):
    """Si la transacción no confirma después de publicar (caída del proceso o de
    la BD), el evento queda pendiente y se vuelve a publicar."""
    (id_,) = crear_eventos(factory, 1)

    class PublicaYCae(PublicadorMemoria):
        def publicar(self, mensaje: MensajeEvento) -> None:
            super().publicar(mensaje)
            raise SystemExit("caída simulada tras publicar")

    p = PublicaYCae()
    with pytest.raises(SystemExit):
        publicar_pendientes(factory, p)
    assert evento(factory, id_).publicado_en is None
    normal = PublicadorMemoria()
    assert publicar_pendientes(factory, normal) == (1, 0)
    assert [m.id for m in p.mensajes + normal.mensajes] == [id_, id_]  # duplicado, mismo id


def test_publicadores_concurrentes_no_publican_dos_veces(factory, datos):
    ids = crear_eventos(factory, 60)
    p = PublicadorMemoria()
    n = 6
    barrera = threading.Barrier(n)
    errores: list[BaseException] = []

    def tarea() -> None:
        try:
            barrera.wait()
            while publicar_pendientes(factory, p, lote=7).publicados:
                pass
        except BaseException as e:  # noqa: BLE001
            errores.append(e)

    hilos = [threading.Thread(target=tarea) for _ in range(n)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(60)
    assert errores == []
    assert sorted(m.id for m in p.mensajes) == sorted(ids)  # cada evento exactamente una vez
    with factory() as s:
        assert pendientes(s)["pendientes"] == 0


def test_evento_reclamado_no_lo_toma_otra_instancia(factory, datos):
    """Mientras una instancia publica (fila bloqueada), otra no lo reclama."""
    crear_eventos(factory, 1)
    dentro, liberar = threading.Event(), threading.Event()

    class Lento(PublicadorMemoria):
        def publicar(self, mensaje: MensajeEvento) -> None:
            dentro.set()
            liberar.wait(10)
            super().publicar(mensaje)

    lento = Lento()
    hilo = threading.Thread(target=lambda: publicar_pendientes(factory, lento))
    hilo.start()
    assert dentro.wait(10)
    otro = PublicadorMemoria()
    assert publicar_pendientes(factory, otro) == (0, 0)
    liberar.set()
    hilo.join(10)
    assert len(lento.mensajes) == 1 and otro.mensajes == []


def test_solo_eventos_confirmados_se_publican(factory, datos):
    with factory() as s, s.begin():
        registrar_evento(s, tipo_evento="X", agregado="sede", agregado_id=1, payload={})
        s.rollback()
    assert publicar_pendientes(factory, PublicadorMemoria()) == (0, 0)
