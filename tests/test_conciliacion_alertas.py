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


def test_comando_usa_la_anticipacion_aprobada(settings, datos: Datos):
    assert settings.alerta_vencimiento_dias == 30  # PN-03.P1 APROBADO 2026-12-10
    assert set(conciliar_alertas.ejecutar(settings)) == {"stock_minimo", "vencimiento"}
    assert set(conciliar_alertas.ejecutar(settings, solo_stock=True)) == {"stock_minimo"}


@pytest.mark.parametrize("restantes,abre", [(31, False), (30, True), (29, True), (0, True), (-1, True), (-400, True)])
def test_regla_aprobada_30_dias(factory, reloj, settings, datos: Datos, restantes, abre):
    lote, _ = lote_en(factory, reloj, datos, restantes)
    r = evaluar(factory, reloj, datos.norte, lote, settings.alerta_vencimiento_dias)
    assert r.resultado == (ABIERTA if abre else SIN_CAMBIO)


def test_regla_aprobada_cierra_solo_sin_unidades_fisicas(factory, reloj, settings, datos: Datos):
    lote, eid = lote_en(factory, reloj, datos, -5, fisica=4)  # vencido
    d = settings.alerta_vencimiento_dias
    assert evaluar(factory, reloj, datos.norte, lote, d).resultado == ABIERTA
    fijar(factory, eid, cantidad_reservada=4)  # todo reservado: sigue con unidades físicas
    assert evaluar(factory, reloj, datos.norte, lote, d).resultado == SIN_CAMBIO
    fijar(factory, eid, bloqueada=True)
    assert evaluar(factory, reloj, datos.norte, lote, d).resultado == SIN_CAMBIO
    fijar(factory, eid, cantidad_reservada=0, cantidad_fisica=0)
    assert evaluar(factory, reloj, datos.norte, lote, d).resultado == CERRADA


def test_lote_sin_existencia_en_la_sede_no_abre(factory, reloj, settings, datos: Datos):
    lote, _ = lote_en(factory, reloj, datos, 3, sede=datos.sur)
    r = evaluar(factory, reloj, datos.norte, lote, settings.alerta_vencimiento_dias)  # en norte no existe
    assert (r.resultado, r.cantidad_fisica, r.dias_restantes) == (SIN_CAMBIO, 0, None)


def test_zona_horaria_aprobada_america_bogota(settings):
    from datetime import UTC, date, datetime
    from zoneinfo import ZoneInfo

    from app.core.config import Settings
    from app.services.reloj import Reloj

    assert Settings.model_fields["chain_timezone"].default == "America/Bogota"  # PN-06.P1 APROBADO
    reloj = Reloj(ahora=datetime(2026, 12, 11, 4, 30, tzinfo=UTC), zona=ZoneInfo("America/Bogota"))
    assert reloj.hoy == date(2026, 12, 10)  # 23:30 del 10 en Bogotá (UTC−5)
    assert not reloj.esta_vencido(date(2026, 12, 11))  # en UTC ya sería el 11
    assert reloj.esta_vencido(date(2026, 12, 10))


def test_correccion_auditada_de_fecha_cierra_en_la_conciliacion(factory, reloj, zona, settings, datos: Datos):
    """Regla APROBADA 2026-12-10: una corrección auditada (PN-07) que saca el lote
    de la ventana cierra la alerta en la siguiente conciliación; historial conservado."""
    from sqlalchemy import select

    from app.models import Alerta, OperacionAuditoria
    from app.schemas.catalogo import LoteCorregirVencimiento
    from app.services.catalogo import corregir_vencimiento

    lote, _ = lote_en(factory, reloj, datos, 5, fisica=3)
    d = settings.alerta_vencimiento_dias
    assert conciliar_vencimientos(factory, zona, d).abiertas == 1
    with factory() as s, s.begin():
        corregir_vencimiento(s, datos.admin, reloj, lote,
                             LoteCorregirVencimiento(fecha_vencimiento=dias(reloj, d + 60), motivo="Etiqueta mal leída"))
    with factory() as s:
        assert s.scalar(select(Alerta.estado)) == "ABIERTA"  # la corrección sola no cierra (sin evento)
    assert conciliar_vencimientos(factory, zona, d).cerradas == 1
    with factory() as s:
        (alerta,) = s.scalars(select(Alerta)).all()  # conservada, no borrada
        assert alerta.estado == "CERRADA" and alerta.detalle["cierre"]["cantidad_fisica"] == 3
        assert alerta.detalle["dias_restantes"] == 5 and alerta.detalle["cierre"]["dias_restantes"] == d + 60
        assert s.scalar(select(OperacionAuditoria.operacion).where(
            OperacionAuditoria.operacion == "CORREGIR_VENCIMIENTO_LOTE")) is not None
