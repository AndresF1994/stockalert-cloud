"""Fase 3, C7: auditoría de eventos de autenticación, sesiones y autorización.

Reutiliza `operacion_auditoria` (inmutable por trigger). Ningún token, cookie,
secreto CSRF ni secreto TOTP llega a la auditoría ni a los registros.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.api.deps import CABECERA_CSRF, COOKIE_SESION
from app.main import create_app
from app.models import OperacionAuditoria, Sesion
from app.services import registro, sesiones
from app.services.registro import DetalleSensible, auditar
from tests.conftest import Datos, cabeceras
from tests.sesiones_ayuda import URL_BASE, abrir_sesion, identidad, sin_csrf
from tests.test_autenticacion_bearer import _entorno_limpio, settings_ip  # noqa: F401
from tests.verificador_simulado import VerificadorSimulado

T_ADMIN, T_OP_CENTRO = "t.admin", "t.op.centro"


@pytest.fixture
def cliente(settings, engine, datos: Datos):
    verificador = VerificadorSimulado({
        T_ADMIN: identidad(datos.admin.uid),
        T_OP_CENTRO: identidad(datos.op_centro.uid),
        "t.sin.mfa": identidad(datos.op_centro.uid, segundo_factor=None),
        "t.antiguo": identidad(datos.admin.uid, autenticado_en=datetime.now(UTC) - timedelta(minutes=10)),
        "t.desconocido": identidad("uid-sin-usuario"),
    })
    app = create_app(settings_ip(settings), verificador=verificador)
    with TestClient(app, base_url=URL_BASE) as c:
        yield c
    app.state.engine.dispose()


def eventos(factory, operacion: str | None = None) -> list[OperacionAuditoria]:  # type: ignore[no-untyped-def]
    with factory() as session:
        consulta = select(OperacionAuditoria).order_by(OperacionAuditoria.id)
        if operacion:
            consulta = consulta.where(OperacionAuditoria.operacion == operacion)
        return list(session.scalars(consulta))


def volcado(factory) -> str:  # type: ignore[no-untyped-def]
    with factory() as session:
        return " ".join(session.execute(text("SELECT row_to_json(a)::text FROM operacion_auditoria a")).scalars())


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ----------------------------------------------------------------- ciclo de vida de sesiones


def test_eventos_del_ciclo_de_vida_de_sesiones(cliente, factory, datos: Datos):
    r = cliente.post("/sesiones", headers=bearer(T_OP_CENTRO))
    secreto, csrf = r.cookies[COOKIE_SESION], r.json()["csrf_token"]
    sid1 = r.json()["sesion"]["id"]
    r2 = cliente.post("/sesiones", headers=bearer(T_OP_CENTRO))  # reemplaza la anterior (misma cookie)
    cliente.cookies.clear()
    actual = {"Cookie": f"{COOKIE_SESION}={r2.cookies[COOKIE_SESION]}", CABECERA_CSRF: r2.json()["csrf_token"]}
    otra = abrir_sesion(cliente, T_OP_CENTRO)
    tercera = abrir_sesion(cliente, T_OP_CENTRO)
    sid_otra = next(s["id"] for s in cliente.get("/sesiones", headers=otra).json() if s["actual"])
    assert cliente.delete(f"/sesiones/{sid_otra}", headers=actual).status_code == 204
    assert cliente.delete("/sesiones/actual", headers=tercera).status_code == 204
    assert cliente.delete("/sesiones", headers=actual).json() == {"revocadas": 1}

    creadas = eventos(factory, "SESION_CREADA")
    assert len(creadas) == 4 and all(e.resultado == "EXITO" for e in creadas)
    assert all(e.usuario_id == datos.op_centro.usuario_id and e.sede_id == datos.centro for e in creadas)
    assert creadas[0].entidad == "sesion" and creadas[0].entidad_id == str(sid1)
    assert [e.detalle["reemplaza_sesion_anterior"] for e in creadas] == [False, True, False, False]
    assert all(e.detalle["segundo_factor"] == "totp" for e in creadas)
    (revocada,) = eventos(factory, "SESION_REVOCADA")
    assert (revocada.entidad_id, revocada.detalle) == (str(sid_otra), {"motivo": "REVOCACION_INDIVIDUAL"})
    (cerrada,) = eventos(factory, "SESION_CERRADA")
    assert cerrada.detalle == {"motivo": "CIERRE"}
    (todas,) = eventos(factory, "SESIONES_REVOCADAS")
    assert todas.detalle == {"motivo": "REVOCACION_TOTAL", "revocadas": 1}
    assert todas.entidad_id == str(datos.op_centro.usuario_id)
    texto = volcado(factory)
    assert secreto not in texto and csrf not in texto and T_OP_CENTRO not in texto


# ----------------------------------------------------------------- rechazos de autenticación


@pytest.mark.parametrize("token,motivo,uid", [
    ("t.sin.mfa", "MFA_REQUERIDO", "t-op-centro"),
    ("t.antiguo", "AUTENTICACION_RECIENTE_REQUERIDA", "t-admin"),
    ("t.desconocido", "USUARIO_NO_HABILITADO", "uid-sin-usuario"),
])
def test_rechazo_de_identidad_verificada_queda_auditado(cliente, factory, token, motivo, uid):
    r = cliente.post("/sesiones", headers=bearer(token))
    assert r.status_code in (401, 403)
    (evento,) = eventos(factory)
    assert (evento.operacion, evento.resultado, evento.entidad) == ("INICIO_SESION_RECHAZADO", "RECHAZO",
                                                                    "autenticacion")
    assert evento.detalle == {"motivo": motivo, "uid": uid} and evento.usuario_id is None
    assert token not in volcado(factory)


def test_token_no_verificado_solo_en_log_y_sin_el_token(cliente, factory, caplog):
    caplog.set_level(logging.DEBUG)
    secreto = "eyJ0ZXN0.bm8tdmVyaWZpY2Fkbw.firma-no-valida"
    for cabecera in (bearer(secreto), {"Authorization": "Basic abc"}, {}):
        assert cliente.post("/sesiones", headers=cabecera).status_code == 401
    assert eventos(factory) == []  # no se escribe en BD por peticiones anónimas
    assert "credenciales Bearer no válidas" in caplog.text
    assert secreto not in caplog.text


# ----------------------------------------------------------------- CSRF y autorización


def test_csrf_rechazado_queda_auditado(cliente, factory, datos: Datos):
    cab = abrir_sesion(cliente, T_ADMIN)
    sid = next(s["id"] for s in cliente.get("/sesiones", headers=cab).json() if s["actual"])
    r = cliente.post("/fabricantes", json={"nombre": "x"}, headers={**sin_csrf(cab), CABECERA_CSRF: "a" * 43})
    assert r.status_code == 403 and r.json()["codigo"] == "CSRF_INVALIDO"
    (evento,) = eventos(factory, "CSRF_RECHAZADO")
    assert (evento.usuario_id, evento.entidad, evento.entidad_id, evento.resultado) == (
        datos.admin.usuario_id, "sesion", str(sid), "RECHAZO")
    assert evento.detalle == {"metodo": "POST", "ruta": "/fabricantes"}
    assert "a" * 43 not in volcado(factory) and cab[CABECERA_CSRF] not in volcado(factory)


def test_escritura_denegada_queda_auditada_y_lectura_no(cliente, factory, datos: Datos):
    op = abrir_sesion(cliente, T_OP_CENTRO)
    r = cliente.post("/fabricantes", json={"nombre": "No permitido"}, headers=op)
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO"
    r = cliente.post(f"/sedes/{datos.norte}/entradas", json={"lineas": [
        {"presentacion_id": datos.acetaminofen, "fabricante_id": datos.fab_alfa, "numero_lote": "C7",
         "fecha_vencimiento": "2099-01-01", "cantidad": 1}]}, headers={**op, "Idempotency-Key": uuid.uuid4().hex})
    assert r.status_code == 403
    # Lectura denegada: sin auditoría (PN-11 pendiente).
    assert cliente.get(f"/sedes/{datos.norte}/inventario", headers=op).status_code == 403
    denegadas = eventos(factory, "AUTORIZACION_DENEGADA")
    assert [(e.detalle["metodo"], e.detalle["ruta"], e.detalle["codigo"]) for e in denegadas] == [
        ("POST", "/fabricantes", "PERMISO_DENEGADO"), ("POST", f"/sedes/{datos.norte}/entradas", "PERMISO_DENEGADO")]
    assert all(e.usuario_id == datos.op_centro.usuario_id and e.sede_id == datos.centro for e in denegadas)


def test_escritura_denegada_auditada_tambien_en_modo_dev(client, factory, datos: Datos):
    r = client.post("/fabricantes", json={"nombre": "x"}, headers=cabeceras(datos.op_norte))
    assert r.status_code == 403
    (evento,) = eventos(factory, "AUTORIZACION_DENEGADA")
    assert evento.usuario_id == datos.op_norte.usuario_id


# ----------------------------------------------------------------- secretos, integridad y fallos


@pytest.mark.parametrize("detalle", [
    {"token": "x"}, {"id_token": "x"}, {"Cookie": "x"}, {"csrf": "x"}, {"secreto": "x"}, {"password": "x"},
    {"contraseña": "x"}, {"totp_secret": "x"}, {"Authorization": "x"}, {"datos": {"anidado": {"token": "x"}}},
    {"lista": [{"csrf_token": "x"}]},
])
def test_auditar_rechaza_datos_sensibles(factory, detalle):
    with pytest.raises(DetalleSensible), factory() as session, session.begin():
        auditar(session, actor=None, operacion="PRUEBA", entidad="prueba", detalle=detalle)
    assert eventos(factory) == []


def test_eventos_de_seguridad_inmutables(cliente, factory):
    abrir_sesion(cliente, T_ADMIN)
    (evento,) = eventos(factory, "SESION_CREADA")
    for sentencia in ("UPDATE operacion_auditoria SET resultado = 'RECHAZO' WHERE id = :id",
                      "DELETE FROM operacion_auditoria WHERE id = :id"):
        with pytest.raises(DBAPIError), factory() as session, session.begin():
            session.execute(text(sentencia), {"id": evento.id})


def test_si_falla_la_auditoria_no_se_crea_la_sesion(cliente, factory, monkeypatch):
    def fallar(*_a, **_k):
        raise RuntimeError("auditoría no disponible")

    monkeypatch.setattr(sesiones, "auditar", fallar)
    with pytest.raises(RuntimeError):
        cliente.post("/sesiones", headers=bearer(T_ADMIN))
    with factory() as session:
        assert session.scalars(select(Sesion)).all() == []


def test_fallo_al_auditar_un_rechazo_no_cambia_la_respuesta(cliente, factory, monkeypatch, caplog):
    cab = abrir_sesion(cliente, T_ADMIN)
    original = registro.auditar

    def fallar(session, **campos):  # type: ignore[no-untyped-def]
        if campos.get("operacion") == "CSRF_RECHAZADO":
            raise RuntimeError(f"fallo con datos {cab[CABECERA_CSRF]}")
        return original(session, **campos)

    monkeypatch.setattr(registro, "auditar", fallar)
    caplog.set_level(logging.DEBUG)
    r = cliente.post("/fabricantes", json={"nombre": "x"}, headers=sin_csrf(cab))
    assert r.status_code == 403 and r.json()["codigo"] == "CSRF_INVALIDO"
    assert "No se pudo registrar la auditoría de CSRF_RECHAZADO (RuntimeError)" in caplog.text
    assert cab[CABECERA_CSRF] not in caplog.text
