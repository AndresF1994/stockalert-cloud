"""Fase 3, C5: MFA TOTP obligatorio en AUTH_MODE=identity_platform.

Tokens firmados localmente y verificados por el SDK oficial (material y dobles
de prueba de tests/test_verificador_identity_platform.py, sin red ni GCP). La
única evidencia de MFA es `firebase.sign_in_second_factor` del token verificado.
Desde C6 la política se aplica al crear la sesión (POST /sesiones): sin TOTP no
hay sesión y, por tanto, ningún endpoint protegido es accesible.
"""

import logging
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app.core.seguridad import IdentidadVerificada, MfaRequerido, exigir_mfa_totp
from app.main import create_app
from app.models import Sesion, Usuario
from app.services import sesiones
from tests.conftest import Datos, cabeceras, crear_existencia, dias
from tests.test_verificador_identity_platform import (  # noqa: F401  (fixtures reutilizadas)
    OTRO_PROYECTO,
    _entorno,
    bearer,
    certificados,
    claves,
    cliente_real,
    cuentas,
    emitir,
    settings_ip,
)
from tests.sesiones_ayuda import URL_BASE, abrir_sesion, identidad
from tests.verificador_simulado import VerificadorSimulado


def sin_mfa(**firebase) -> dict:
    return {"sign_in_provider": "password", **firebase}


def con_totp() -> dict:
    return {"sign_in_provider": "password", "sign_in_second_factor": "totp"}


def sesion(cliente, claves, uid: str) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return abrir_sesion(cliente, emitir(claves, sub=uid, firebase=con_totp()))


def crear(cliente, token: str, **kwargs):  # type: ignore[no-untyped-def]
    return cliente.post("/sesiones", headers={**bearer(token), **kwargs.pop("headers", {})}, **kwargs)


def sesiones_en_bd(factory) -> int:  # type: ignore[no-untyped-def]
    with factory() as session:
        return session.scalar(select(func.count()).select_from(Sesion))


def assert_mfa_requerido(r) -> None:
    assert r.status_code == 403, r.text
    assert r.json() == {"codigo": "MFA_REQUERIDO",
                        "mensaje": "Se requiere iniciar sesión con el segundo factor TOTP.", "detalle": {}}


# ----------------------------------------------------------------- con TOTP: permisos intactos


def test_administrador_con_totp_conserva_sus_permisos(cliente_real, claves, datos: Datos):
    admin = sesion(cliente_real, claves, datos.admin.uid)
    assert cliente_real.get("/sedes", headers=admin).status_code == 200
    for sede in (datos.centro, datos.norte, datos.sur):
        assert cliente_real.get(f"/sedes/{sede}/inventario", headers=admin).status_code == 200
    r = cliente_real.post("/fabricantes", json={"nombre": "Fabricante MFA"}, headers=admin)
    assert r.status_code == 201, r.text


def test_operador_con_totp_sigue_limitado_a_su_sede(cliente_real, claves, datos: Datos):
    op = sesion(cliente_real, claves, datos.op_centro.uid)
    assert cliente_real.get(f"/sedes/{datos.centro}/inventario", headers=op).status_code == 200
    r = cliente_real.get(f"/sedes/{datos.norte}/inventario", headers=op)
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO"
    r = cliente_real.post("/fabricantes", json={"nombre": "No permitido"}, headers=op)
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO"


def test_reglas_de_reservas_intactas_con_totp(cliente_real, claves, datos: Datos, factory, reloj):
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="MFA-1", vence=dias(reloj, 90), fisica=5)
    t = {n: sesion(cliente_real, claves, getattr(datos, n).uid) for n in ("admin", "op_centro", "op_norte", "op_sur")}
    cuerpo = {"sede_recogida_id": datos.norte, "presentacion_id": datos.acetaminofen, "cantidad": 2}
    # D2: el administrador no crea reservas; el operador de la sede solicitante sí.
    r = cliente_real.post("/reservas", json=cuerpo, headers={**t["admin"], "Idempotency-Key": uuid.uuid4().hex})
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO"
    r = cliente_real.post("/reservas", json=cuerpo,
                          headers={**t["op_centro"], "Idempotency-Key": uuid.uuid4().hex})
    assert r.status_code == 201, r.text
    reserva_id = r.json()["id"]
    # D1: consultan admin y las sedes solicitante y de recogida; una tercera sede no.
    for n in ("admin", "op_centro", "op_norte"):
        assert cliente_real.get(f"/reservas/{reserva_id}", headers=t[n]).status_code == 200
    r = cliente_real.get(f"/reservas/{reserva_id}", headers=t["op_sur"])
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO"
    # D3: entrega solo la sede de recogida.
    r = cliente_real.post(f"/reservas/{reserva_id}/entrega",
                          headers={**t["op_centro"], "Idempotency-Key": uuid.uuid4().hex})
    assert r.status_code == 403 and r.json()["codigo"] == "PERMISO_DENEGADO"


# ----------------------------------------------------------------- sin TOTP: 403 MFA_REQUERIDO


@pytest.mark.parametrize("firebase", [
    sin_mfa(),                                           # sin segundo factor
    sin_mfa(sign_in_second_factor="phone"),              # SMS
    sin_mfa(sign_in_second_factor=None),
    sin_mfa(sign_in_second_factor=""),
    sin_mfa(sign_in_second_factor="TOTP"),               # sin normalizar mayúsculas
    sin_mfa(sign_in_second_factor=" totp"),
    sin_mfa(sign_in_second_factor="totp "),
    sin_mfa(sign_in_second_factor="otp"),
    sin_mfa(sign_in_second_factor="totp,phone"),
    sin_mfa(sign_in_second_factor=["totp"]),
    sin_mfa(sign_in_second_factor={"factor": "totp"}),
    sin_mfa(sign_in_second_factor=1),
    sin_mfa(sign_in_second_factor=True),
    {},                                                  # claim firebase vacío
])
@pytest.mark.parametrize("rol", ["admin", "op_centro"])
def test_token_valido_sin_totp_responde_403(cliente_real, claves, datos: Datos, factory, firebase, rol):
    token = emitir(claves, sub=getattr(datos, rol).uid, firebase=firebase)
    assert_mfa_requerido(crear(cliente_real, token))
    assert sesiones_en_bd(factory) == 0


def test_sin_claim_firebase_responde_403(cliente_real, claves, datos: Datos):
    from tests.test_verificador_identity_platform import _OMITIR

    assert_mfa_requerido(crear(cliente_real, emitir(claves, sub=datos.admin.uid, firebase=_OMITIR)))


def test_totp_fuera_del_claim_firebase_no_cuenta(cliente_real, claves, datos: Datos):
    token = emitir(claves, sub=datos.admin.uid, firebase=sin_mfa(), sign_in_second_factor="totp", amr=["totp"])
    assert_mfa_requerido(crear(cliente_real, token))


def test_sin_totp_no_hay_acceso_a_lectura_escritura_ni_administracion(cliente_real, claves, datos: Datos, factory,
                                                                       reloj):
    """Sin TOTP no se obtiene sesión; con el token de un solo factor ningún
    endpoint protegido responde ni ejecuta nada."""
    lote, _ = crear_existencia(factory, sede_id=datos.centro, presentacion_id=datos.acetaminofen,
                               fabricante_id=datos.fab_alfa, numero="MFA-2", vence=dias(reloj, 90), fisica=5)
    t_admin = emitir(claves, sub=datos.admin.uid, firebase=sin_mfa())
    t_op = emitir(claves, sub=datos.op_centro.uid, firebase=sin_mfa())
    assert_mfa_requerido(crear(cliente_real, t_admin))
    assert_mfa_requerido(crear(cliente_real, t_op))
    admin, op = bearer(t_admin), bearer(t_op)
    clave = lambda: {"Idempotency-Key": uuid.uuid4().hex}  # noqa: E731
    peticiones = [
        ("GET", "/sedes", op, None), ("GET", f"/sedes/{datos.centro}/inventario", op, None),
        ("GET", f"/sedes/{datos.centro}/movimientos", op, None), ("GET", "/medicamentos", op, None),
        ("GET", "/disponibilidad?presentacion_id=%d" % datos.acetaminofen, op, None),
        ("GET", "/reservas/1", op, None), ("GET", "/reservas/codigo/ABC", op, None),
        ("POST", f"/sedes/{datos.centro}/salidas", {**op, **clave()}, {"lineas": [{"lote_id": lote, "cantidad": 1}]}),
        ("POST", "/reservas", {**op, **clave()},
         {"sede_recogida_id": datos.norte, "presentacion_id": datos.acetaminofen, "cantidad": 1}),
        ("POST", "/fabricantes", admin, {"nombre": "Sin MFA"}),
        ("POST", f"/sedes/{datos.centro}/lotes/{lote}/bloqueo", admin, {"motivo": "prueba sin MFA"}),
        ("PATCH", f"/lotes/{lote}/vencimiento", admin, {"fecha_vencimiento": "2099-01-01", "motivo": "x"}),
    ]
    for metodo, ruta, cabeceras_http, cuerpo in peticiones:
        r = cliente_real.request(metodo, ruta, headers=cabeceras_http, json=cuerpo)
        assert r.status_code == 401 and r.json()["codigo"] == "SESION_INVALIDA", (ruta, r.text)
    assert sesiones_en_bd(factory) == 0
    # Ninguna operación de negocio llegó a ejecutarse.
    admin_ok = sesion(cliente_real, claves, datos.admin.uid)
    inventario = cliente_real.get(f"/sedes/{datos.centro}/inventario", headers=admin_ok).json()
    assert [(f["cantidad_fisica"], f["estado"]) for f in inventario] == [(5, "VIGENTE")]
    fabricantes = cliente_real.get("/fabricantes", headers=admin_ok).json()
    assert "Sin MFA" not in {f["nombre"] for f in fabricantes}


def test_sin_totp_no_consulta_postgresql(cliente_real, claves, datos: Datos, monkeypatch):
    llamadas = []
    original = sesiones.resolver_actor
    monkeypatch.setattr(sesiones, "resolver_actor", lambda *a, **k: llamadas.append(1) or original(*a, **k))
    assert_mfa_requerido(crear(cliente_real, emitir(claves, sub=datos.admin.uid, firebase=sin_mfa())))
    # Un uid inexistente sin TOTP tampoco revela si existe: mismo 403 sin consultar.
    assert_mfa_requerido(crear(cliente_real, emitir(claves, sub="uid-sin-usuario", firebase=sin_mfa())))
    assert llamadas == []
    assert crear(cliente_real, emitir(claves, sub=datos.admin.uid)).status_code == 201
    assert llamadas == [1]


# ----------------------------------------------------------------- 401 se mantiene para tokens inválidos


def test_firma_invalida_que_declara_totp_responde_401(cliente_real, claves, datos: Datos):
    import time

    ahora = int(time.time())
    for token in (emitir(claves, sub=datos.admin.uid, firebase=con_totp(), clave="ajena"),
                  emitir(claves, sub=datos.admin.uid, firebase=con_totp(), aud=OTRO_PROYECTO),
                  emitir(claves, sub=datos.admin.uid, firebase=con_totp(), iat=ahora - 7200,
                         auth_time=ahora - 7200, exp=ahora - 60)):
        r = crear(cliente_real, token)
        assert r.status_code == 401 and r.headers["www-authenticate"] == 'Bearer error="invalid_token"'


def test_sin_token_sigue_siendo_401(cliente_real):
    assert cliente_real.get("/sedes").status_code == 401
    assert cliente_real.post("/sesiones").status_code == 401


def test_usuario_inactivo_con_totp_sigue_rechazado(cliente_real, claves, datos: Datos, factory):
    op = sesion(cliente_real, claves, datos.op_norte.uid)
    assert cliente_real.get("/sedes", headers=op).status_code == 200
    with factory() as session, session.begin():
        session.execute(update(Usuario).where(Usuario.uid_externo == datos.op_norte.uid).values(activo=False))
    r = cliente_real.get("/sedes", headers=op)
    assert r.status_code == 401 and r.json()["codigo"] == "NO_AUTENTICADO"


# ----------------------------------------------------------------- el cliente no puede declarar MFA


def test_declaraciones_del_cliente_no_cambian_la_decision(cliente_real, claves, datos: Datos, factory):
    token = emitir(claves, sub=datos.admin.uid, firebase=sin_mfa(sign_in_second_factor="phone"))
    falsos = {"X-MFA": "totp", "X-Segundo-Factor": "totp", "X-Sign-In-Second-Factor": "totp",
              "X-Firebase-Sign-In-Second-Factor": "totp", "X-MFA-Completado": "true",
              "X-Usuario-Uid": datos.admin.uid}
    assert_mfa_requerido(crear(cliente_real, token, headers=falsos))
    assert_mfa_requerido(cliente_real.post("/sesiones?sign_in_second_factor=totp&mfa=totp",
                                           headers={**bearer(token), **falsos}))
    assert_mfa_requerido(crear(cliente_real, token, headers=falsos,
                               json={"mfa": "totp", "sign_in_second_factor": "totp",
                                     "firebase": {"sign_in_second_factor": "totp"}}))
    assert sesiones_en_bd(factory) == 0


# ----------------------------------------------------------------- endpoints públicos y modo dev


def test_endpoints_publicos_sin_cambios(cliente_real):
    assert cliente_real.get("/salud").json() == {"estado": "ok"}
    assert cliente_real.get("/openapi.json").status_code == 200
    assert cliente_real.get("/docs").status_code == 200


def test_modo_dev_sin_cambios(client, datos: Datos):
    assert client.get("/sedes", headers=cabeceras(datos.op_centro)).status_code == 200
    assert client.get(f"/sedes/{datos.norte}/inventario", headers=cabeceras(datos.op_centro)).status_code == 403
    assert client.get("/sedes").status_code == 401


# ----------------------------------------------------------------- verificador simulado (contrato)


def test_politica_independiente_del_verificador(settings, engine, datos: Datos):
    verificador = VerificadorSimulado({
        "t.sin.mfa": identidad(datos.admin.uid, segundo_factor=None),
        "t.phone": identidad(datos.admin.uid, segundo_factor="phone"),
        "t.totp": identidad(datos.admin.uid),
    })
    app = create_app(settings_ip(settings), verificador=verificador)
    with TestClient(app, base_url=URL_BASE) as cliente:
        assert_mfa_requerido(crear(cliente, "t.sin.mfa"))
        assert_mfa_requerido(crear(cliente, "t.phone"))
        assert cliente.get("/sedes", headers=abrir_sesion(cliente, "t.totp")).status_code == 200
    app.state.engine.dispose()


@pytest.mark.parametrize("factor", [None, "", "phone", "TOTP", " totp", "totp\n", "tоtp"])  # 'о' cirílica
def test_exigir_mfa_totp_unitaria(factor):
    with pytest.raises(MfaRequerido):
        exigir_mfa_totp(IdentidadVerificada(uid="u", segundo_factor=factor))
    exigir_mfa_totp(IdentidadVerificada(uid="u", segundo_factor="totp"))


# ----------------------------------------------------------------- sin tokens ni datos en respuestas o registros


def test_sin_tokens_ni_uid_en_respuestas_ni_registros(cliente_real, claves, datos: Datos, caplog):
    caplog.set_level(logging.DEBUG)
    tokens = [emitir(claves, sub=datos.admin.uid, firebase=sin_mfa()),
              emitir(claves, sub=datos.op_centro.uid, firebase=sin_mfa(sign_in_second_factor="phone")),
              emitir(claves, sub=datos.admin.uid, firebase=con_totp(), clave="ajena")]
    for token in tokens:
        r = crear(cliente_real, token)
        assert r.status_code in (401, 403)
        assert token not in r.text and all(token not in v for v in r.headers.values())
        assert datos.admin.uid not in r.text and datos.op_centro.uid not in r.text
    for token in tokens:
        assert token not in caplog.text and token.split(".")[2] not in caplog.text
