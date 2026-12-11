"""Carga del inventario ficticio con un administrador real (demo en GCP).

Se ejecuta contra el PostgreSQL de pruebas; no prueba Cloud SQL real."""

import runpy
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError

from app.models import (
    AsignacionRol,
    BloqueoExistencia,
    Existencia,
    Lote,
    Medicamento,
    Movimiento,
    Presentacion,
    Sede,
    StockMinimo,
    Usuario,
)
from app.models.seguridad import ROL_ADMINISTRADOR, ROL_OPERADOR
from app.models.soporte import OperacionAuditoria
from app.db.session import crear_engine, crear_session_factory
from app.models import Base
from app.services.transaccion import ejecutar_transaccion
import scripts.cargar_datos_simulados as carga
from scripts.cargar_datos_simulados import (
    ESTADO_ALTERADA,
    ESTADO_COMPLETA,
    ESTADO_CONFLICTO,
    ESTADO_PARCIAL,
    ESTADO_VACIA,
    CargaRechazada,
    cargar,
    diagnosticar,
)
from tests.test_roles_produccion import fijar_rol, privilegio

ADMIN_UID = "uid-admin-real-ficticio"


def _crear_usuario(factory, uid=ADMIN_UID, rol=ROL_ADMINISTRADOR, activo=True, sede_id=None) -> int:
    with factory() as s:
        usuario = Usuario(uid_externo=uid, nombre_visible="Administración", activo=activo)
        s.add(usuario)
        s.flush()
        s.add(AsignacionRol(usuario_id=usuario.id, rol=rol, sede_id=sede_id))
        s.commit()
        return usuario.id


def _conteos(factory) -> dict[str, int]:
    with factory() as s:
        return {m.__tablename__: s.execute(select(func.count()).select_from(m)).scalar_one()
                for m in (Sede, Medicamento, Presentacion, Lote, Existencia, Movimiento, Usuario, StockMinimo)}


def _cargar(factory, settings, admin_uid=ADMIN_UID):
    return ejecutar_transaccion(factory, lambda s: cargar(s, settings.chain_timezone, admin_uid=admin_uid))


def test_carga_con_admin_real_conserva_el_inventario_sin_usuarios_dev(factory, settings):
    admin_id = _crear_usuario(factory)
    resumen = _cargar(factory, settings)
    assert (resumen.creado, resumen.sedes, resumen.lotes, resumen.existencias) == (True, 3, 10, 17)

    conteos = _conteos(factory)
    assert (conteos["sede"], conteos["medicamento"], conteos["presentacion"], conteos["lote"],
            conteos["existencia"]) == (3, 7, 7, 10, 17)
    assert conteos["usuario"] == 1  # solo el administrador real
    assert conteos["stock_minimo"] == 0  # en modo real no se inventan umbrales
    with factory() as s:
        assert not s.execute(select(Usuario).where(Usuario.uid_externo.startswith("dev-"))).first()
        assert set(s.execute(select(Movimiento.usuario_id)).scalars()) == {admin_id}
        assert s.execute(select(BloqueoExistencia.usuario_id)).scalars().all() == [admin_id]
        auditoria = s.execute(select(OperacionAuditoria)
                              .where(OperacionAuditoria.operacion == "CARGA_DATOS_SIMULADOS")).scalar_one()
        assert auditoria.usuario_id == admin_id and auditoria.detalle["existencias"] == 17
        por_sede = dict(s.execute(select(Sede.codigo, func.count(Existencia.id))
                                  .join(Existencia, Existencia.sede_id == Sede.id).group_by(Sede.codigo)).all())
    assert por_sede == {"CENTRO": 8, "NORTE": 4, "SUR": 5}
    with factory() as s:
        assert diagnosticar(s, ADMIN_UID).estado == ESTADO_COMPLETA


def test_la_carga_es_idempotente(factory, settings):
    _crear_usuario(factory)
    assert _cargar(factory, settings).creado
    antes = _conteos(factory)
    assert not _cargar(factory, settings).creado
    assert _conteos(factory) == antes


def test_dos_cargas_simultaneas_no_duplican(factory, settings):
    _crear_usuario(factory)
    barrera = threading.Barrier(2)

    def lanzar(_):
        barrera.wait()
        return _cargar(factory, settings).creado

    with ThreadPoolExecutor(max_workers=2) as pool:
        resultados = sorted(pool.map(lanzar, range(2)))
    assert resultados == [False, True]
    assert _conteos(factory)["existencia"] == 17


@pytest.mark.parametrize("caso", ["inexistente", "inactivo", "operador", "uid_dev"])
def test_rechaza_un_administrador_no_valido_sin_escribir(factory, settings, caso):
    uid = ADMIN_UID
    if caso == "inactivo":
        _crear_usuario(factory, activo=False)
    elif caso == "operador":
        with factory() as s:
            sede = Sede(codigo="TMP", nombre="Temporal")
            s.add(sede)
            s.commit()
            sede_id = sede.id
        _crear_usuario(factory, rol=ROL_OPERADOR, sede_id=sede_id)
    elif caso == "uid_dev":
        uid = "dev-admin"
        _crear_usuario(factory, uid=uid)
    antes = _conteos(factory)
    with pytest.raises(CargaRechazada):
        _cargar(factory, settings, admin_uid=uid)
    assert _conteos(factory) == antes


def test_detecta_una_carga_parcial_y_no_escribe(factory, settings):
    _crear_usuario(factory)
    with factory() as s:
        s.add(Sede(codigo="CENTRO", nombre="Droguería Centro"))
        s.commit()
    with factory() as s:
        diagnostico = diagnosticar(s, ADMIN_UID)
    assert diagnostico.estado == ESTADO_PARCIAL and not diagnostico.puede_cargar
    antes = _conteos(factory)
    with pytest.raises(CargaRechazada, match="parcial"):
        _cargar(factory, settings)
    assert _conteos(factory) == antes


def test_un_inventario_completo_alterado_se_considera_parcial(factory, settings):
    _crear_usuario(factory)
    _cargar(factory, settings)
    with factory() as s:
        s.add(Sede(codigo="OESTE", nombre="Droguería Oeste"))
        s.commit()
    with factory() as s:
        assert diagnosticar(s, ADMIN_UID).estado == ESTADO_PARCIAL
    with pytest.raises(CargaRechazada):
        _cargar(factory, settings)


def test_no_mezcla_con_datos_ajenos(factory, settings):
    _crear_usuario(factory)
    with factory() as s:
        s.add(Sede(codigo="OTRA", nombre="Sede real"))
        s.commit()
    with factory() as s:
        assert diagnosticar(s, ADMIN_UID).estado == ESTADO_CONFLICTO
    with pytest.raises(CargaRechazada, match="no son los ficticios"):
        _cargar(factory, settings)


def test_modo_local_sigue_creando_usuarios_dev(factory, settings):
    with factory() as s:
        assert diagnosticar(s).estado == ESTADO_VACIA
    assert ejecutar_transaccion(factory, lambda s: cargar(s, settings.chain_timezone)).creado
    with factory() as s:
        uids = set(s.execute(select(Usuario.uid_externo)).scalars())
    assert uids == {"dev-admin", "dev-op-centro", "dev-op-norte", "dev-op-sur"}
    assert _conteos(factory)["stock_minimo"] == 3


def test_diagnostico_por_linea_de_comandos_no_escribe(factory, settings, monkeypatch, capsys):
    _crear_usuario(factory)
    monkeypatch.setattr(carga, "get_settings", lambda: settings)
    antes = _conteos(factory)
    assert carga.main(["--admin-uid", ADMIN_UID, "--diagnostico"]) == 0
    salida = capsys.readouterr().out
    assert "VACIA" in salida and "apto para cargar" in salida
    assert _conteos(factory) == antes

    assert carga.main(["--admin-uid", "uid-que-no-existe", "--diagnostico"]) == 2
    assert _conteos(factory) == antes


def test_en_cloud_exige_admin_real(factory, settings, monkeypatch, capsys):
    monkeypatch.setattr(carga, "get_settings", lambda: settings)
    monkeypatch.setattr(carga, "es_entorno_cloud", lambda _s: True)
    antes = _conteos(factory)
    assert carga.main([]) == 2
    assert "--admin-uid" in capsys.readouterr().err
    assert _conteos(factory) == antes


def test_linea_de_comandos_carga_con_admin_real(factory, settings, monkeypatch, capsys):
    _crear_usuario(factory)
    monkeypatch.setattr(carga, "get_settings", lambda: settings)
    monkeypatch.setattr(carga, "es_entorno_cloud", lambda _s: True)
    assert carga.main(["--admin-uid", ADMIN_UID]) == 2  # en cloud falta --confirmar-carga
    assert "--confirmar-carga" in capsys.readouterr().err
    assert _conteos(factory)["existencia"] == 0
    assert carga.main(["--admin-uid", ADMIN_UID, "--confirmar-carga"]) == 0
    assert carga.main(["--admin-uid", ADMIN_UID, "--confirmar-carga"]) == 0
    assert "ya estaban cargados" in capsys.readouterr().out
    assert _conteos(factory)["existencia"] == 17


# --------------------------------------------------------------- COMPLETA exige contenido íntegro

def _existencia(s, sede, lote):
    return s.execute(select(Existencia.id).join(Sede, Sede.id == Existencia.sede_id)
                     .join(Lote, Lote.id == Existencia.lote_id)
                     .where(Sede.codigo == sede, Lote.numero == lote)).scalar_one()


def _cambiar_existencia(sede, lote, **valores):
    return lambda s: s.execute(update(Existencia).where(Existencia.id == _existencia(s, sede, lote)).values(**valores))


def _cambiar_presentacion(registro, **valores):
    return lambda s: s.execute(update(Presentacion).where(Presentacion.registro_sanitario == registro)
                               .values(**valores))


ALTERACIONES = {
    "cantidad_fisica": _cambiar_existencia("CENTRO", "ACE-A1", cantidad_fisica=119),
    "cantidad_reservada": _cambiar_existencia("NORTE", "ACE-A1", cantidad_reservada=1),
    "bloqueo": _cambiar_existencia("CENTRO", "LOR-B1", bloqueada=True),
    "desbloqueo": _cambiar_existencia("SUR", "LOR-B2", bloqueada=False),
    "vencimiento": lambda s: s.execute(update(Lote).where(Lote.numero == "ACE-V0")
                                       .values(fecha_vencimiento=Lote.fecha_vencimiento + timedelta(days=30))),
    "presentacion_inactiva": _cambiar_presentacion("SIM-IBU-0001", activa=False),
    "bandera_regulatoria": _cambiar_presentacion("SIM-CLZ-0001", control_especial=False),
    "cadena_frio": _cambiar_presentacion("SIM-INS-0001", cadena_frio=False),
    "sede_inactiva": lambda s: s.execute(update(Sede).where(Sede.codigo == "NORTE").values(activa=False)),
}


@pytest.mark.parametrize("alteracion", sorted(ALTERACIONES))
def test_conteos_iguales_con_contenido_alterado_no_es_completa(factory, settings, alteracion):
    _crear_usuario(factory)
    _cargar(factory, settings)
    with factory() as s:
        ALTERACIONES[alteracion](s)
        s.commit()
    with factory() as s:
        diagnostico = diagnosticar(s, ADMIN_UID)
    assert diagnostico.estado == ESTADO_ALTERADA and diagnostico.diferencias
    assert not diagnostico.completa and not diagnostico.puede_cargar
    antes = _conteos(factory)
    with pytest.raises(CargaRechazada, match="no coinciden"):
        _cargar(factory, settings)
    assert _conteos(factory) == antes


def test_un_movimiento_posterior_a_la_carga_no_es_completa(factory, settings):
    admin_id = _crear_usuario(factory)
    _cargar(factory, settings)
    with factory() as s:
        sede_id = s.execute(select(Sede.id).where(Sede.codigo == "CENTRO")).scalar_one()
        s.add(Movimiento(tipo_codigo="SALIDA", sede_id=sede_id, usuario_id=admin_id,
                         observacion="Uso de la demo"))
        s.commit()
    with factory() as s:
        diagnostico = diagnosticar(s, ADMIN_UID)
    assert diagnostico.estado == ESTADO_ALTERADA
    assert any("posteriores" in d for d in diagnostico.diferencias)


def test_la_carga_sigue_completa_otro_dia(factory, settings):
    """Los vencimientos dependen del día de la carga: se compara su desfase."""
    _crear_usuario(factory)
    _cargar(factory, settings)
    with factory() as s:
        s.execute(update(Lote).values(fecha_vencimiento=Lote.fecha_vencimiento - timedelta(days=3)))
        s.commit()
    with factory() as s:
        assert diagnosticar(s, ADMIN_UID).completa
    assert not _cargar(factory, settings).creado


def test_aviso_si_la_carga_es_de_otro_administrador(factory, settings):
    _crear_usuario(factory)
    _cargar(factory, settings)
    _crear_usuario(factory, uid="uid-otro-admin")
    with factory() as s:
        diagnostico = diagnosticar(s, "uid-otro-admin")
    assert diagnostico.completa and diagnostico.avisos


# --------------------------------------------------------------- rol PostgreSQL mínimo de la carga

ROL = "stockalert_carga_demo"
SCRIPT_ROL = Path(__file__).resolve().parent.parent / "scripts" / "sql" / "rol_carga_demo.sql"


@pytest.fixture
def rol_carga(engine):
    sql = SCRIPT_ROL.read_text(encoding="utf-8")
    for _ in range(2):  # idempotente
        with engine.begin() as conexion:
            conexion.exec_driver_sql(sql)
    return engine


def test_la_carga_funciona_solo_con_el_rol_minimo(rol_carga, factory, settings):
    admin_id = _crear_usuario(factory)
    motor = crear_engine(settings)
    fijar_rol(motor, ROL)
    try:
        fabrica_rol = crear_session_factory(motor)
        with fabrica_rol() as s:
            s.execute(text("SET TRANSACTION READ ONLY"))
            assert diagnosticar(s, ADMIN_UID).puede_cargar
        resumen = ejecutar_transaccion(fabrica_rol, lambda s: cargar(s, settings.chain_timezone, admin_uid=ADMIN_UID))
        assert resumen.creado and resumen.existencias == 17
        repetida = ejecutar_transaccion(fabrica_rol, lambda s: cargar(s, settings.chain_timezone, admin_uid=ADMIN_UID))
        assert not repetida.creado
        with fabrica_rol() as s:
            assert diagnosticar(s, ADMIN_UID).completa
    finally:
        motor.dispose()
    with factory() as s:
        assert set(s.execute(select(Movimiento.usuario_id)).scalars()) == {admin_id}


def test_matriz_del_rol_de_carga(rol_carga):
    escritura = {"sede", "fabricante", "medicamento", "presentacion", "lote", "existencia", "movimiento",
                 "movimiento_detalle", "bloqueo_existencia", "operacion_auditoria"}
    with rol_carga.connect() as c:
        for tabla in Base.metadata.tables:
            assert privilegio(c, ROL, tabla, "INSERT") == (tabla in escritura), tabla
            assert not privilegio(c, ROL, tabla, "UPDATE"), tabla  # solo columnas de existencia
            for permiso in ("DELETE", "TRUNCATE", "TRIGGER", "REFERENCES"):
                assert not privilegio(c, ROL, tabla, permiso), (tabla, permiso)
        columnas = list(c.execute(text("SELECT column_name FROM information_schema.columns "
                                       "WHERE table_schema = 'public' AND table_name = 'existencia'")).scalars())
        actualizables = {col for col in columnas if c.execute(text(
            "SELECT has_column_privilege(:r, 'public.existencia', :c, 'UPDATE')"), {"r": ROL, "c": col}).scalar_one()}
        assert actualizables == {"cantidad_fisica", "bloqueada", "actualizada_en"}
        assert not privilegio(c, ROL, "operacion_auditoria", "SELECT")  # solo id y registrado_en (RETURNING)
        assert not c.execute(text("SELECT has_schema_privilege(:r, 'public', 'CREATE')"), {"r": ROL}).scalar_one()
        assert not c.execute(text("SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls OR rolcanlogin "
                                  "FROM pg_roles WHERE rolname = :r"), {"r": ROL}).scalar_one()


@pytest.mark.parametrize("sentencia", [
    "INSERT INTO usuario (uid_externo, nombre_visible) VALUES ('dev-admin', 'x')",
    "INSERT INTO asignacion_rol (usuario_id, rol) VALUES (1, 'ADMINISTRADOR')",
    "INSERT INTO stock_minimo (sede_id, presentacion_id, cantidad_minima) VALUES (1, 1, 1)",
    "DELETE FROM existencia",
    "UPDATE movimiento SET observacion = 'x'",
    "UPDATE existencia SET cantidad_reservada = 1",
    "SELECT detalle FROM operacion_auditoria",
    "CREATE TABLE intrusa (id int)",
])
def test_el_rol_de_carga_no_crea_usuarios_ni_borra(rol_carga, settings, sentencia):
    motor = crear_engine(settings)
    fijar_rol(motor, ROL)
    try:
        with pytest.raises(DBAPIError) as error, motor.begin() as c:
            c.execute(text(sentencia))
        assert "permission denied" in str(error.value.orig).lower()
    finally:
        motor.dispose()


# --------------------------------------------------------------- punto de entrada del Cloud Run Job

def test_punto_de_entrada_del_job_nunca_usa_el_modo_local(factory, settings, monkeypatch, capsys):
    monkeypatch.setattr(carga, "get_settings", lambda: settings)
    monkeypatch.setattr(sys, "argv", ["carga_demo", "--diagnostico"])
    with pytest.raises(SystemExit) as salida:
        runpy.run_module("scripts.carga_demo", run_name="__main__")
    assert salida.value.code == 2  # sin --admin-uid, aunque el entorno no sea cloud
    assert "--admin-uid" in capsys.readouterr().err
    assert _conteos(factory)["usuario"] == 0


def test_punto_de_entrada_del_job_diagnostica_y_carga(factory, settings, monkeypatch):
    _crear_usuario(factory)
    monkeypatch.setattr(carga, "get_settings", lambda: settings)
    monkeypatch.setattr(carga, "es_entorno_cloud", lambda _s: True)
    for argumentos, codigo, existencias in [(["--diagnostico"], 0, 0), ([], 2, 0), (["--confirmar-carga"], 0, 17)]:
        monkeypatch.setattr(sys, "argv", ["carga_demo", "--admin-uid", ADMIN_UID, *argumentos])
        with pytest.raises(SystemExit) as salida:
            runpy.run_module("scripts.carga_demo", run_name="__main__")
        assert salida.value.code == codigo, argumentos
        assert _conteos(factory)["existencia"] == existencias
