"""Concurrencia real: varios hilos con conexiones propias contra PostgreSQL.

Se usa una barrera para que las operaciones arranquen a la vez. Los reintentos
ante interbloqueo se desactivan (reintentos=0) donde se quiere demostrar que el
orden de bloqueo de PT-02 evita los interbloqueos, no que los oculta.
"""

import json
import threading
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select

from app.models import Movimiento, Reserva, ReservaHistorial
from app.schemas.inventario import LineaSalida, SalidaCrear
from app.services import inventario, reservas
from app.services.errores import ErrorDominio
from app.services.idempotencia import ejecutar_idempotente
from tests.ayudas_reservas import ejecutar, forzar_vencimiento, reservar, verificar_conciliacion
from tests.conftest import Datos, crear_existencia, dias, leer_existencia

pytestmark = pytest.mark.concurrencia


def en_paralelo(n: int, tarea) -> list:
    """Ejecuta tarea(i) en n hilos que arrancan a la vez. Devuelve resultados o excepciones."""
    barrera = threading.Barrier(n)

    def envolver(i):
        barrera.wait()
        try:
            return tarea(i)
        except Exception as error:  # se devuelven para inspección
            return error

    with ThreadPoolExecutor(max_workers=n) as pool:
        return list(pool.map(envolver, range(n)))


def clasificar(resultados) -> Counter:
    return Counter(type(r).__name__ if isinstance(r, Exception) else "OK" for r in resultados)


def test_salidas_concurrentes_no_dejan_saldo_negativo(factory, settings, datos: Datos, reloj):
    lote_id, existencia_id = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                              fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=10)
    datos_salida = SalidaCrear(lineas=[LineaSalida(lote_id=lote_id, cantidad=1)])
    resultados = en_paralelo(20, lambda _i: ejecutar(
        factory, settings, lambda s, r: inventario.registrar_salida(s, datos.op_centro, r, datos.centro, datos_salida)))
    assert clasificar(resultados) == Counter({"OK": 10, "ReglaNegocio": 10})
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 0
    with factory() as session:
        assert session.execute(select(func.count()).select_from(Movimiento)).scalar_one() == 10


def test_reservas_concurrentes_no_sobreasignan(factory, settings, datos: Datos, reloj):
    """R3: con D = 5, dos reservas simultáneas de 4 => exactamente una."""
    _, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                        fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=5)
    resultados = en_paralelo(2, lambda _i: reservar(factory, settings, datos.op_centro, datos.norte,
                                                    datos.acetaminofen, 4))
    assert clasificar(resultados) == Counter({"OK": 1, "ReglaNegocio": 1})
    assert leer_existencia(factory, existencia_id).cantidad_reservada == 4
    verificar_conciliacion(factory)


def test_veinte_reservas_de_una_unidad_sobre_diez_disponibles(factory, settings, datos: Datos, reloj):
    """R3: con D = 10 y 20 peticiones de 1 => exactamente 10 reservas."""
    comunes = dict(sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa)
    crear_existencia(factory, numero="A", vence=dias(reloj, 60), fisica=4, **comunes)
    crear_existencia(factory, numero="B", vence=dias(reloj, 90), fisica=6, **comunes)
    resultados = en_paralelo(20, lambda _i: reservar(factory, settings, datos.op_centro, datos.norte,
                                                     datos.acetaminofen, 1))
    assert clasificar(resultados) == Counter({"OK": 10, "ReglaNegocio": 10})
    with factory() as session:
        assert session.execute(select(func.count()).select_from(Reserva)).scalar_one() == 10
    verificar_conciliacion(factory)


def test_orden_de_bloqueo_evita_interbloqueos(factory, settings, datos: Datos, reloj):
    """Salidas de varias líneas pedidas en órdenes opuestos (A,B) y (B,A), sin
    reintentos: con el bloqueo ordenado por id no aparece ningún interbloqueo."""
    lote_a, ex_a = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                    fabricante_id=datos.fab_alfa, numero="A", vence=dias(reloj, 90), fisica=100)
    lote_b, ex_b = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.ibuprofeno,
                                    fabricante_id=datos.fab_alfa, numero="B", vence=dias(reloj, 90), fisica=100)

    def tarea(i):
        orden = [lote_a, lote_b] if i % 2 == 0 else [lote_b, lote_a]
        cuerpo = SalidaCrear(lineas=[LineaSalida(lote_id=l, cantidad=1) for l in orden])
        return ejecutar(factory, settings,
                        lambda s, r: inventario.registrar_salida(s, datos.op_centro, r, datos.centro, cuerpo),
                        reintentos=0)

    resultados = en_paralelo(16, tarea)
    assert clasificar(resultados) == Counter({"OK": 16})
    assert leer_existencia(factory, ex_a).cantidad_fisica == 84
    assert leer_existencia(factory, ex_b).cantidad_fisica == 84


def test_misma_clave_de_idempotencia_en_paralelo_aplica_una_sola_vez(factory, settings, datos: Datos, reloj):
    lote_id, existencia_id = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                              fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=10)
    clave = uuid.uuid4().hex
    cuerpo = SalidaCrear(lineas=[LineaSalida(lote_id=lote_id, cantidad=3)])
    payload = {"sede_id": datos.centro, **cuerpo.model_dump(mode="json")}

    def tarea(_i):
        return ejecutar(factory, settings, lambda s, r: ejecutar_idempotente(
            s, actor=datos.op_centro, operacion="SALIDA", clave=clave, payload=payload,
            ejecutar=lambda: (201, inventario.registrar_salida(s, datos.op_centro, r, datos.centro, cuerpo)
                              .model_dump(mode="json"))))

    resultados = en_paralelo(8, tarea)
    assert all(not isinstance(r, Exception) for r in resultados), resultados
    # JSONB normaliza el orden de las claves: se compara de forma canónica.
    respuestas = {json.dumps(cuerpo_resp, sort_keys=True) for (_, cuerpo_resp), _repetida in resultados}
    assert len(respuestas) == 1
    assert sum(1 for _, repetida in resultados if not repetida) == 1
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 7


def test_entrega_y_cancelacion_simultaneas_solo_una_gana(factory, settings, datos: Datos, reloj):
    _, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                        fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=5)
    for _ in range(5):
        reserva = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 1)
        operaciones = [
            lambda s, r: reservas.entregar_reserva(s, datos.op_norte, r, reserva.id),
            lambda s, r: reservas.cancelar_reserva(s, datos.op_centro, r, reserva.id),
        ]
        resultados = en_paralelo(2, lambda i: ejecutar(factory, settings, operaciones[i]))
        assert clasificar(resultados) == Counter({"OK": 1, "EstadoReservaInvalido": 1})
        verificar_conciliacion(factory)
    with factory() as session:
        finales = Counter(session.execute(select(Reserva.estado)).scalars())
    entregadas = finales["COMPLETADA"]
    assert entregadas + finales["CANCELADA"] == 5
    assert leer_existencia(factory, existencia_id).cantidad_fisica == 5 - entregadas


def test_expiracion_y_entrega_simultaneas_expiran_una_sola_vez(factory, settings, datos: Datos, reloj):
    _, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                        fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=5)
    reserva = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 3)
    forzar_vencimiento(factory, reserva.id)
    operaciones = [
        lambda: reservas.expirar_reservas_vencidas(factory, settings.chain_timezone),
        lambda: ejecutar(factory, settings, lambda s, r: reservas.entregar_reserva(s, datos.op_norte, r, reserva.id)),
    ]
    resultados = en_paralelo(2, lambda i: operaciones[i]())
    assert isinstance(resultados[1], ErrorDominio)  # nunca se entrega una reserva vencida
    with factory() as session:
        expiraciones = session.execute(
            select(func.count()).select_from(ReservaHistorial)
            .where(ReservaHistorial.reserva_id == reserva.id, ReservaHistorial.estado_nuevo == "EXPIRADA")
        ).scalar_one()
        assert session.get_one(Reserva, reserva.id).estado == "EXPIRADA"
    assert expiraciones == 1
    existencia = leer_existencia(factory, existencia_id)
    assert (existencia.cantidad_fisica, existencia.cantidad_reservada) == (5, 0)
    verificar_conciliacion(factory)
