"""Fase 4, F4-1: evaluación idempotente de alertas de stock mínimo."""

import threading

from sqlalchemy import select, update

from app.models import Alerta, Existencia, StockMinimo
from app.services.alertas import ABIERTA, CERRADA, SIN_CAMBIO, evaluar_stock_minimo
from tests.conftest import Datos, crear_existencia, dias


def umbral(factory, sede: int, presentacion: int, minimo: int | None) -> None:  # type: ignore[no-untyped-def]
    with factory() as s, s.begin():
        fila = s.get(StockMinimo, (sede, presentacion))
        if minimo is None:
            if fila is not None:
                s.delete(fila)
        elif fila is None:
            s.add(StockMinimo(sede_id=sede, presentacion_id=presentacion, cantidad_minima=minimo))
        else:
            fila.cantidad_minima = minimo


def evaluar(factory, reloj, sede: int, presentacion: int):  # type: ignore[no-untyped-def]
    with factory() as s, s.begin():
        return evaluar_stock_minimo(s, reloj, sede, presentacion)


def alertas(factory, sede: int | None = None) -> list[Alerta]:  # type: ignore[no-untyped-def]
    with factory() as s:
        consulta = select(Alerta).order_by(Alerta.id)
        if sede is not None:
            consulta = consulta.where(Alerta.sede_id == sede)
        return list(s.scalars(consulta))


def fijar(factory, existencia_id: int, **valores) -> None:  # type: ignore[no-untyped-def]
    with factory() as s, s.begin():
        s.execute(update(Existencia).where(Existencia.id == existencia_id).values(**valores))


def test_sin_umbral_no_hay_alerta(factory, reloj, datos: Datos):
    r = evaluar(factory, reloj, datos.norte, datos.acetaminofen)
    assert (r.resultado, r.minimo, r.disponible) == (SIN_CAMBIO, None, 0)
    assert alertas(factory) == []


def test_abre_con_igual_o_menor_y_cierra_con_mayor(factory, reloj, datos: Datos):
    _, eid = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                              fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=10)
    umbral(factory, datos.norte, datos.acetaminofen, 10)
    r = evaluar(factory, reloj, datos.norte, datos.acetaminofen)
    assert (r.resultado, r.disponible, r.minimo) == (ABIERTA, 10, 10)  # igual al mínimo
    assert evaluar(factory, reloj, datos.norte, datos.acetaminofen).resultado == SIN_CAMBIO  # idempotente
    (alerta,) = alertas(factory)
    assert (alerta.estado, alerta.lote_id, alerta.detalle) == ("ABIERTA", None, {"disponible": 10, "minimo": 10})
    fijar(factory, eid, cantidad_fisica=11)
    assert evaluar(factory, reloj, datos.norte, datos.acetaminofen).resultado == CERRADA
    assert evaluar(factory, reloj, datos.norte, datos.acetaminofen).resultado == SIN_CAMBIO
    (alerta,) = alertas(factory)
    assert alerta.estado == "CERRADA" and alerta.cerrada_en is not None
    assert alerta.detalle["cierre"] == {"disponible": 11, "minimo": 10}
    fijar(factory, eid, cantidad_fisica=3)
    assert evaluar(factory, reloj, datos.norte, datos.acetaminofen).resultado == ABIERTA
    assert [a.estado for a in alertas(factory)] == ["CERRADA", "ABIERTA"]  # una nueva, sin reabrir la anterior


def test_cuenta_solo_lo_disponible_vendible(factory, reloj, datos: Datos):
    _, vigente = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                  fabricante_id=datos.fab_alfa, numero="V", vence=dias(reloj, 90), fisica=10)
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="VENCIDO", vence=dias(reloj, 0), fisica=50)  # vence hoy: vencido (PN-06)
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_beta,
                     numero="BLQ", vence=dias(reloj, 90), fisica=50, bloqueada=True)
    crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="V", vence=dias(reloj, 90), fisica=50)  # otra sede
    fijar(factory, vigente, cantidad_reservada=4)
    umbral(factory, datos.norte, datos.acetaminofen, 6)
    r = evaluar(factory, reloj, datos.norte, datos.acetaminofen)
    assert (r.disponible, r.resultado) == (6, ABIERTA)
    assert alertas(factory, datos.centro) == []


def test_presentacion_no_vendible_cuenta_cero(factory, reloj, datos: Datos):
    crear_existencia(factory, sede_id=datos.sur, presentacion_id=datos.clonazepam, fabricante_id=datos.fab_alfa,
                     numero="C1", vence=dias(reloj, 90), fisica=100)
    umbral(factory, datos.sur, datos.clonazepam, 0)
    r = evaluar(factory, reloj, datos.sur, datos.clonazepam)
    assert (r.disponible, r.resultado) == (0, ABIERTA)


def test_quitar_el_umbral_cierra_la_alerta(factory, reloj, datos: Datos):
    umbral(factory, datos.sur, datos.ibuprofeno, 5)
    assert evaluar(factory, reloj, datos.sur, datos.ibuprofeno).resultado == ABIERTA
    umbral(factory, datos.sur, datos.ibuprofeno, None)
    assert evaluar(factory, reloj, datos.sur, datos.ibuprofeno).resultado == CERRADA


def test_no_modifica_inventario(factory, reloj, datos: Datos):
    _, eid = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.ibuprofeno,
                              fabricante_id=datos.fab_alfa, numero="I1", vence=dias(reloj, 90), fisica=4)
    fijar(factory, eid, cantidad_reservada=1)
    umbral(factory, datos.norte, datos.ibuprofeno, 5)
    evaluar(factory, reloj, datos.norte, datos.ibuprofeno)
    with factory() as s:
        e = s.get_one(Existencia, eid)
        assert (e.cantidad_fisica, e.cantidad_reservada, e.bloqueada) == (4, 1, False)


def test_evaluaciones_concurrentes_no_duplican(factory, reloj, datos: Datos):
    umbral(factory, datos.centro, datos.acetaminofen, 3)
    n = 8
    barrera = threading.Barrier(n)
    resultados: list[str] = []
    errores: list[BaseException] = []

    def tarea() -> None:
        try:
            barrera.wait()
            resultados.append(evaluar(factory, reloj, datos.centro, datos.acetaminofen).resultado)
        except BaseException as e:  # noqa: BLE001
            errores.append(e)

    hilos = [threading.Thread(target=tarea) for _ in range(n)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(30)
    assert errores == []
    assert sorted(resultados) == sorted([ABIERTA] + [SIN_CAMBIO] * (n - 1))
    assert len(alertas(factory)) == 1
