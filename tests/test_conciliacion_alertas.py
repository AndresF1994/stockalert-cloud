"""Fase 4, F4-4: alertas de vencimiento y conciliación (sin GCP)."""

import threading

import pytest
from sqlalchemy import update

from app.models import Existencia
from app.services import conciliacion
from app.services.alertas import (
    ABIERTA,
    CERRADA,
    SIN_CAMBIO,
    AnticipacionNoConfigurada,
    evaluar_vencimiento,
)
from app.services.conciliacion import conciliar_stock_minimo, conciliar_vencimientos
from scripts import conciliar_alertas
from tests.conftest import Datos, crear_existencia, dias
from tests.test_alertas_stock_minimo import alertas, fijar, umbral

D = 10  # valor SOLO de prueba; PN-03.P1 sigue pendiente


@pytest.fixture
def zona(settings) -> str:
    return settings.chain_timezone


def evaluar(factory, reloj, sede, lote, anticipacion=D):  # type: ignore[no-untyped-def]
    with factory() as s, s.begin():
        return evaluar_vencimiento(s, reloj, anticipacion, sede, lote)


def lote_en(factory, reloj, datos, dias_para_vencer, numero="V", fisica=5, bloqueada=False, sede=None):  # type: ignore[no-untyped-def]
    return crear_existencia(factory, sede_id=sede or datos.norte, presentacion_id=datos.acetaminofen,
                            fabricante_id=datos.fab_alfa, numero=numero, vence=dias(reloj, dias_para_vencer),
                            fisica=fisica, bloqueada=bloqueada)


@pytest.mark.parametrize("restantes,esperado", [(D + 1, SIN_CAMBIO), (D, ABIERTA), (1, ABIERTA), (0, ABIERTA),
                                                (-3, ABIERTA)])
def test_limites_de_la_ventana(factory, reloj, datos: Datos, restantes, esperado):
    lote, _ = lote_en(factory, reloj, datos, restantes)
    r = evaluar(factory, reloj, datos.norte, lote)
    assert (r.resultado, r.dias_restantes) == (esperado, restantes)


def test_anticipacion_cero_solo_avisa_lo_vencido(factory, reloj, datos: Datos):
    hoy, _ = lote_en(factory, reloj, datos, 0, numero="HOY")
    manana, _ = lote_en(factory, reloj, datos, 1, numero="MAN")
    assert evaluar(factory, reloj, datos.norte, hoy, 0).resultado == ABIERTA  # vencido desde las 00:00 (PN-06)
    assert evaluar(factory, reloj, datos.norte, manana, 0).resultado == SIN_CAMBIO


def test_anticipacion_obligatoria(factory, reloj, zona, datos: Datos):
    lote, _ = lote_en(factory, reloj, datos, 1)
    with pytest.raises(AnticipacionNoConfigurada):
        evaluar(factory, reloj, datos.norte, lote, None)
    with pytest.raises(AnticipacionNoConfigurada):
        conciliar_vencimientos(factory, zona, None)
    for invalido in (-1, True, "10"):
        with pytest.raises(ValueError):
            evaluar(factory, reloj, datos.norte, lote, invalido)
    assert alertas(factory) == []


def test_bloqueados_y_reservados_cuentan_y_se_cierra_sin_existencias(factory, reloj, datos: Datos):
    lote, eid = lote_en(factory, reloj, datos, 3, bloqueada=True)
    fijar(factory, eid, cantidad_reservada=5)
    r = evaluar(factory, reloj, datos.norte, lote)
    assert (r.resultado, r.cantidad_fisica) == (ABIERTA, 5)
    assert evaluar(factory, reloj, datos.norte, lote).resultado == SIN_CAMBIO  # repetida: sin duplicado
    (alerta,) = alertas(factory)
    assert (alerta.tipo, alerta.lote_id, alerta.presentacion_id) == ("VENCIMIENTO", lote, datos.acetaminofen)
    assert alerta.detalle["dias_restantes"] == 3 and alerta.detalle["anticipacion_dias"] == D
    fijar(factory, eid, cantidad_reservada=0, cantidad_fisica=0)
    assert evaluar(factory, reloj, datos.norte, lote).resultado == CERRADA
    assert evaluar(factory, reloj, datos.norte, lote).resultado == SIN_CAMBIO


def test_cambiar_la_anticipacion_cierra_fuera_de_ventana(factory, reloj, datos: Datos):
    lote, _ = lote_en(factory, reloj, datos, 8)
    assert evaluar(factory, reloj, datos.norte, lote, 10).resultado == ABIERTA
    assert evaluar(factory, reloj, datos.norte, lote, 5).resultado == CERRADA


def test_por_sede(factory, reloj, datos: Datos):
    lote, _ = lote_en(factory, reloj, datos, 2)
    lote_en(factory, reloj, datos, 2, sede=datos.sur)  # mismo lote en otra sede
    assert evaluar(factory, reloj, datos.norte, lote).resultado == ABIERTA
    assert alertas(factory, datos.sur) == []
    assert evaluar(factory, reloj, datos.sur, lote).resultado == ABIERTA
    assert len(alertas(factory)) == 2


def test_conciliacion_sin_eventos(factory, reloj, zona, datos: Datos):
    """Estados creados directamente en la BD (sin outbox): la conciliación los detecta."""
    cerca, _ = lote_en(factory, reloj, datos, 4, numero="CERCA", fisica=2)
    lejos, _ = lote_en(factory, reloj, datos, 200, numero="LEJOS", fisica=50)
    _, vacia = lote_en(factory, reloj, datos, 1, numero="VACIA", fisica=0)
    umbral(factory, datos.norte, datos.acetaminofen, 60)  # disponible 52 (el de 4 días cuenta: no vencido)
    umbral(factory, datos.sur, datos.ibuprofeno, 0)
    r_stock = conciliar_stock_minimo(factory, zona)
    r_venc = conciliar_vencimientos(factory, zona, D)
    assert (r_stock.evaluados, r_stock.abiertas, r_stock.errores) == (2, 2, [])
    assert (r_venc.evaluados, r_venc.abiertas, r_venc.errores) == (1, 1, [])
    assert {a.lote_id for a in alertas(factory) if a.tipo == "VENCIMIENTO"} == {cerca}
    # Repetir no cambia nada.
    assert conciliar_stock_minimo(factory, zona).abiertas == 0
    assert conciliar_vencimientos(factory, zona, D).abiertas == 0
    # Desaparecen las condiciones: la conciliación cierra.
    umbral(factory, datos.sur, datos.ibuprofeno, None)
    umbral(factory, datos.norte, datos.acetaminofen, 1)
    with factory() as s, s.begin():
        s.execute(update(Existencia).where(Existencia.lote_id == cerca).values(cantidad_fisica=0))
    assert conciliar_stock_minimo(factory, zona).cerradas == 2
    assert conciliar_vencimientos(factory, zona, D).cerradas == 1
    assert all(a.estado == "CERRADA" for a in alertas(factory))
    assert {a.lote_id for a in alertas(factory)} == {None, cerca}  # nunca hubo alerta de LEJOS ni de VACIA
    del lejos, vacia


def test_un_fallo_no_detiene_la_conciliacion(factory, zona, datos: Datos, monkeypatch):
    umbral(factory, datos.norte, datos.acetaminofen, 5)
    umbral(factory, datos.sur, datos.acetaminofen, 5)
    original = conciliacion.evaluar_stock_minimo

    def falla_en_norte(session, reloj, sede, presentacion):  # type: ignore[no-untyped-def]
        resultado = original(session, reloj, sede, presentacion)  # escribe y luego falla: debe deshacerse
        if sede == datos.norte:
            raise ConnectionError("caída")
        return resultado

    monkeypatch.setattr(conciliacion, "evaluar_stock_minimo", falla_en_norte)
    r = conciliar_stock_minimo(factory, zona)
    assert r.abiertas == 1 and r.errores == [f"STOCK_MINIMO:{datos.norte}:{datos.acetaminofen}:ConnectionError"]
    assert [a.sede_id for a in alertas(factory)] == [datos.sur]  # la de norte se deshizo


def test_conciliaciones_concurrentes_no_duplican(factory, reloj, zona, datos: Datos):
    for i, sede in enumerate((datos.centro, datos.norte, datos.sur)):
        umbral(factory, sede, datos.acetaminofen, 5)  # disponible 5 <= 5
        lote_en(factory, reloj, datos, 2, numero=f"C{i}", sede=sede)
    n = 5
    barrera = threading.Barrier(n)
    errores: list[BaseException] = []

    def tarea() -> None:
        try:
            barrera.wait()
            for r in (conciliar_stock_minimo(factory, zona), conciliar_vencimientos(factory, zona, D)):
                assert r.errores == []
        except BaseException as e:  # noqa: BLE001
            errores.append(e)

    hilos = [threading.Thread(target=tarea) for _ in range(n)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(60)
    assert errores == []
    abiertas = [a for a in alertas(factory) if a.estado == "ABIERTA"]
    assert sorted(a.tipo for a in abiertas) == ["STOCK_MINIMO"] * 3 + ["VENCIMIENTO"] * 3
    assert len(alertas(factory)) == 6


def test_comando_exige_la_anticipacion(settings, datos: Datos, capsys):
    assert settings.alerta_vencimiento_dias is None
    with pytest.raises(AnticipacionNoConfigurada):
        conciliar_alertas.ejecutar(settings)
    r = conciliar_alertas.ejecutar(settings, solo_stock=True)
    assert set(r) == {"stock_minimo"}
    r = conciliar_alertas.ejecutar(settings.model_copy(update={"alerta_vencimiento_dias": D}))
    assert set(r) == {"stock_minimo", "vencimiento"}
