"""Integridad del modelo relacional y de las migraciones."""

from datetime import timedelta

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.models import (
    Alerta,
    AsignacionRol,
    Existencia,
    Lote,
    Movimiento,
    MovimientoDetalle,
    Reserva,
    Usuario,
)
from app.models.seguridad import ROL_ADMINISTRADOR, ROL_OPERADOR
from tests.conftest import Datos, alembic_config, crear_existencia, dias

TABLAS_ESPERADAS = {
    "sede", "medicamento", "presentacion", "fabricante", "lote", "existencia", "usuario",
    "asignacion_rol", "tipo_movimiento", "motivo_ajuste", "movimiento", "movimiento_detalle",
    "bloqueo_existencia", "reserva", "reserva_asignacion", "reserva_historial",
    "operacion_auditoria", "idempotencia", "outbox_evento", "stock_minimo", "alerta",
    "precio_venta", "precio_competidor",
}


def test_migracion_crea_todas_las_tablas_y_catalogos(engine: Engine):
    tablas = set(inspect(engine).get_table_names())
    assert TABLAS_ESPERADAS <= tablas
    with engine.connect() as c:
        tipos = set(c.execute(text("SELECT codigo FROM tipo_movimiento")).scalars())
        motivos = set(c.execute(text("SELECT codigo FROM motivo_ajuste")).scalars())
    assert tipos == {"ENTRADA", "SALIDA", "AJUSTE_POSITIVO", "AJUSTE_NEGATIVO", "SALIDA_RESERVA"}
    assert motivos == {"CONTEO_FISICO", "DANO_ROTURA", "VENCIMIENTO_DESTRUCCION", "ERROR_REGISTRO", "OTRO"}


def test_migracion_reversible_y_sin_diferencias_con_los_modelos(engine: Engine, settings):
    config = alembic_config(settings.database_url)
    engine.dispose()
    command.downgrade(config, "base")
    assert "existencia" not in inspect(engine).get_table_names()
    command.upgrade(config, "head")
    command.check(config)  # falla si los modelos y la migración difieren


def test_no_hay_columnas_de_contrasena(engine: Engine):
    inspector = inspect(engine)
    for tabla in inspector.get_table_names():
        for columna in inspector.get_columns(tabla):
            nombre = columna["name"].lower()
            assert "password" not in nombre and "contrasena" not in nombre, (tabla, nombre)
    columnas_usuario = {c["name"] for c in inspector.get_columns("usuario")}
    assert columnas_usuario == {"id", "uid_externo", "nombre_visible", "activo", "creado_en"}


def _falla(factory: sessionmaker[Session], *objetos, restriccion: str | None = None):
    with factory() as session:
        with pytest.raises((IntegrityError, DBAPIError)) as error:
            session.add_all(objetos)
            session.flush()
        session.rollback()
    if restriccion:
        assert restriccion in str(error.value)


def test_cantidades_no_negativas_y_reservado_no_supera_fisico(factory, datos: Datos, reloj):
    _, existencia_id = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                        fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 100), fisica=5)
    for cambios, restriccion in [
        ({"cantidad_fisica": -1}, "fisica_no_negativa"),
        ({"cantidad_reservada": -1}, "reservada_no_negativa"),
        ({"cantidad_reservada": 6}, "reservada_no_supera_fisica"),
    ]:
        with factory() as session:
            with pytest.raises(IntegrityError) as error:
                session.execute(
                    text(f"UPDATE existencia SET {', '.join(f'{k} = {v}' for k, v in cambios.items())} "
                         "WHERE id = :id"), {"id": existencia_id})
            assert restriccion in str(error.value)


def test_unicidad_de_lote_por_presentacion_fabricante_numero(factory, datos: Datos, reloj):
    vence = dias(reloj, 100)
    with factory() as session, session.begin():
        session.add(Lote(presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa, numero="X1",
                         fecha_vencimiento=vence))
    # Mismo número con otro fabricante: es otro lote (PN-07).
    with factory() as session, session.begin():
        session.add(Lote(presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_beta, numero="X1",
                         fecha_vencimiento=vence))
    _falla(factory, Lote(presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa, numero="X1",
                         fecha_vencimiento=dias(reloj, 200)),
           restriccion="uq_lote_presentacion_id_fabricante_id_numero")


def test_existencia_unica_por_sede_y_lote(factory, datos: Datos, reloj):
    lote_id, _ = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                  fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 100), fisica=5)
    # El mismo lote puede existir en otra sede...
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen,
                     fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 100), fisica=2)
    # ...pero no dos veces en la misma.
    _falla(factory, Existencia(sede_id=datos.centro, lote_id=lote_id),
           restriccion="uq_existencia_sede_id_lote_id")


def test_asignacion_de_rol_coherente_con_sede(factory, datos: Datos):
    with factory() as session, session.begin():
        u1, u2 = Usuario(uid_externo="u1", nombre_visible="u1"), Usuario(uid_externo="u2", nombre_visible="u2")
        session.add_all([u1, u2])
    _falla(factory, AsignacionRol(usuario_id=u1.id, rol=ROL_ADMINISTRADOR, sede_id=datos.centro),
           restriccion="sede_segun_rol")
    _falla(factory, AsignacionRol(usuario_id=u2.id, rol=ROL_OPERADOR, sede_id=None),
           restriccion="sede_segun_rol")
    # Un único rol por usuario en el MVP.
    _falla(factory, AsignacionRol(usuario_id=datos.op_centro.usuario_id, rol=ROL_OPERADOR, sede_id=datos.norte),
           restriccion="uq_asignacion_rol_usuario_id")


def test_reserva_entre_sedes_distintas_y_estados_validos(factory, datos: Datos, reloj):
    base = dict(presentacion_id=datos.acetaminofen, cantidad=1, creada_por=datos.op_centro.usuario_id,
                creada_en=reloj.ahora, expira_en=dias_hora(reloj, 24))
    _falla(factory, Reserva(codigo="R-1", sede_solicitante_id=datos.centro, sede_recogida_id=datos.centro, **base),
           restriccion="sedes_distintas")
    _falla(factory, Reserva(codigo="R-2", sede_solicitante_id=datos.centro, sede_recogida_id=datos.norte,
                            estado="PERDIDA", cerrada_en=reloj.ahora, motivo_cierre="X", **base),
           restriccion="estado_valido")
    _falla(factory, Reserva(codigo="R-3", sede_solicitante_id=datos.centro, sede_recogida_id=datos.norte,
                            estado="COMPLETADA", cerrada_en=reloj.ahora, motivo_cierre="ENTREGA", **base),
           restriccion="completada_con_salida")


def dias_hora(reloj, horas: int):
    return reloj.ahora + timedelta(hours=horas)


def test_movimientos_son_inmutables(factory, datos: Datos, reloj):
    _, existencia_id = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                                        fabricante_id=datos.fab_alfa, numero="L1", vence=dias(reloj, 100), fisica=5)
    with factory() as session, session.begin():
        movimiento = Movimiento(tipo_codigo="ENTRADA", sede_id=datos.centro, usuario_id=datos.admin.usuario_id)
        session.add(movimiento)
        session.flush()
        session.add(MovimientoDetalle(movimiento_id=movimiento.id, existencia_id=existencia_id, cantidad=5,
                                      fisica_resultante=5))
    for sentencia in ["UPDATE movimiento SET observacion = 'x'", "DELETE FROM movimiento_detalle",
                      "DELETE FROM movimiento"]:
        with factory() as session:
            with pytest.raises(DBAPIError) as error:
                session.execute(text(sentencia))
            assert "inmutable" in str(error.value)


def test_ajuste_exige_motivo_y_salida_reserva_exige_reserva(factory, datos: Datos):
    _falla(factory, Movimiento(tipo_codigo="AJUSTE_NEGATIVO", sede_id=datos.centro,
                               usuario_id=datos.admin.usuario_id), restriccion="motivo_solo_en_ajustes")
    _falla(factory, Movimiento(tipo_codigo="SALIDA_RESERVA", sede_id=datos.centro,
                               usuario_id=datos.admin.usuario_id), restriccion="reserva_solo_en_salida_reserva")


def test_una_sola_alerta_abierta_por_objeto(factory, datos: Datos):
    with factory() as session, session.begin():
        session.add(Alerta(tipo="STOCK_MINIMO", sede_id=datos.centro, presentacion_id=datos.acetaminofen))
    _falla(factory, Alerta(tipo="STOCK_MINIMO", sede_id=datos.centro, presentacion_id=datos.acetaminofen),
           restriccion="uq_alerta_abierta_por_objeto")
    # En otra sede sí puede abrirse.
    with factory() as session, session.begin():
        session.add(Alerta(tipo="STOCK_MINIMO", sede_id=datos.norte, presentacion_id=datos.acetaminofen))
