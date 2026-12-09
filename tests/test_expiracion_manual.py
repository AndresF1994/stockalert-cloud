"""Comando manual de expiración (scripts/expirar_reservas.py), siempre sobre la
base de pruebas aislada de tests/conftest.py (nunca sobre la de desarrollo)."""

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from app.models import OperacionAuditoria, OutboxEvento, Reserva, ReservaHistorial
from scripts import expirar_reservas
from tests.ayudas_reservas import forzar_vencimiento, reservar, verificar_conciliacion
from tests.conftest import Datos, crear_existencia, dias, leer_existencia


def _contar(factory, modelo, *where) -> int:
    with factory() as session:
        return session.execute(select(func.count()).select_from(modelo).where(*where)).scalar_one()


@pytest.fixture
def dos_reservas(factory, settings, datos: Datos, reloj):
    """Una reserva vencida (3 u.) y otra vigente (2 u.) sobre la misma existencia."""
    _, existencia_id = crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                                        fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 90), fisica=10)
    vencida = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 3)
    vigente = reservar(factory, settings, datos.op_centro, datos.norte, datos.acetaminofen, 2)
    forzar_vencimiento(factory, vencida.id)
    return existencia_id, vencida.id, vigente.id


def test_sin_confirmar_solo_informa_y_no_modifica(factory, settings, dos_reservas):
    existencia_id, vencida_id, _ = dos_reservas
    eventos = _contar(factory, OutboxEvento)
    resultado = expirar_reservas.ejecutar(settings, confirmar=False)
    assert resultado == expirar_reservas.Resultado(pendientes_antes=1, expiradas=0, pendientes_despues=1)
    with factory() as session:
        assert session.get_one(Reserva, vencida_id).estado == "ACTIVA"
    assert leer_existencia(factory, existencia_id).cantidad_reservada == 5
    assert _contar(factory, OutboxEvento) == eventos


def test_confirmar_expira_con_trazabilidad_y_es_idempotente(factory, settings, dos_reservas):
    existencia_id, vencida_id, vigente_id = dos_reservas
    primera = expirar_reservas.ejecutar(settings, confirmar=True)
    assert primera == expirar_reservas.Resultado(pendientes_antes=1, expiradas=1, pendientes_despues=0)
    with factory() as session:
        expirada = session.get_one(Reserva, vencida_id)
        assert (expirada.estado, expirada.cierre_por_sistema, expirada.cerrada_por) == ("EXPIRADA", True, None)
        assert session.get_one(Reserva, vigente_id).estado == "ACTIVA"
    existencia = leer_existencia(factory, existencia_id)
    assert (existencia.cantidad_fisica, existencia.cantidad_reservada) == (10, 2)  # R - q, F sin cambios
    assert _contar(factory, ReservaHistorial, ReservaHistorial.estado_nuevo == "EXPIRADA",
                   ReservaHistorial.por_sistema.is_(True)) == 1
    assert _contar(factory, OutboxEvento, OutboxEvento.tipo_evento == "RESERVA_EXPIRADA") == 1
    assert _contar(factory, OperacionAuditoria, OperacionAuditoria.operacion == "RESERVA_EXPIRADA") == 1

    # Repetir no vuelve a expirar ni duplica la trazabilidad.
    assert expirar_reservas.ejecutar(settings, confirmar=True) == expirar_reservas.Resultado(0, 0, 0)
    assert _contar(factory, OutboxEvento, OutboxEvento.tipo_evento == "RESERVA_EXPIRADA") == 1
    assert _contar(factory, ReservaHistorial, ReservaHistorial.estado_nuevo == "EXPIRADA") == 1
    verificar_conciliacion(factory)


def test_respeta_el_limite_por_ejecucion(factory, settings, datos: Datos, reloj):
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="L1", vence=dias(reloj, 90), fisica=10)
    for _ in range(3):
        forzar_vencimiento(factory, reservar(factory, settings, datos.op_centro, datos.norte,
                                             datos.acetaminofen, 1).id)
    assert expirar_reservas.ejecutar(settings, confirmar=True, limite=2) == expirar_reservas.Resultado(3, 2, 1)
    assert expirar_reservas.ejecutar(settings, confirmar=True, limite=2) == expirar_reservas.Resultado(1, 1, 0)
    verificar_conciliacion(factory)


def test_linea_de_comandos_usa_la_configuracion_y_no_muestra_credenciales(factory, settings, dos_reservas,
                                                                           monkeypatch, capsys):
    # La configuración de la prueba apunta a la base aislada *_test.
    monkeypatch.setattr(expirar_reservas, "get_settings", lambda: settings)
    expirar_reservas.main([])
    salida = capsys.readouterr().out
    assert "No se modificó nada" in salida and "stockalert_test" in salida
    expirar_reservas.main(["--confirmar"])
    salida = capsys.readouterr().out
    assert "Reservas expiradas: 1" in salida
    clave_bd = make_url(settings.database_url).password
    if clave_bd:
        assert clave_bd not in salida
    with pytest.raises(SystemExit):
        expirar_reservas.main(["--limite", "0"])
