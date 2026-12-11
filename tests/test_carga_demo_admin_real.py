"""Carga del inventario ficticio con un administrador real (demo en GCP).

Se ejecuta contra el PostgreSQL de pruebas; no prueba Cloud SQL real."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select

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
from app.services.transaccion import ejecutar_transaccion
import scripts.cargar_datos_simulados as carga
from scripts.cargar_datos_simulados import (
    ESTADO_COMPLETA,
    ESTADO_CONFLICTO,
    ESTADO_PARCIAL,
    ESTADO_VACIA,
    CargaRechazada,
    cargar,
    diagnosticar,
)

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
    assert "VACIA" in salida and "apto" in salida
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
    assert carga.main(["--admin-uid", ADMIN_UID]) == 0
    assert carga.main(["--admin-uid", ADMIN_UID]) == 0
    assert "ya estaban cargados" in capsys.readouterr().out
    assert _conteos(factory)["existencia"] == 17
