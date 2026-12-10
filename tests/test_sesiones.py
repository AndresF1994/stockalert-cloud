"""Fase 3, C6: sesiones de servidor revocables, inactividad de 15 minutos y CSRF.

Verificador simulado (C3) inyectado explícitamente; la verificación criptográfica
real y la revocación en Identity Platform se prueban en
test_verificador_identity_platform.py.
"""

import hashlib
import logging
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

from app.api.deps import CABECERA_CSRF, COOKIE_CSRF, COOKIE_SESION
from app.main import create_app
from app.models import Sesion, Usuario
from app.services import sesiones
from app.services.sesiones import SesionInvalida
from tests.conftest import Datos
from tests.sesiones_ayuda import URL_BASE, abrir_sesion, identidad, sin_csrf
from tests.test_autenticacion_bearer import _entorno_limpio, settings_ip  # noqa: F401
from tests.verificador_simulado import VerificadorSimulado

T_ADMIN, T_OP_CENTRO, T_OP_NORTE = "t.admin", "t.op.centro", "t.op.norte"


@pytest.fixture
def verificador(datos: Datos) -> VerificadorSimulado:
    return VerificadorSimulado({
        T_ADMIN: identidad(datos.admin.uid),
        T_OP_CENTRO: identidad(datos.op_centro.uid),
        T_OP_NORTE: identidad(datos.op_norte.uid),
        "t.antiguo": identidad(datos.admin.uid, autenticado_en=datetime.now(UTC) - timedelta(minutes=6)),
        "t.casi.antiguo": identidad(datos.admin.uid, autenticado_en=datetime.now(UTC) - timedelta(minutes=4)),
        "t.sin.auth.time": identidad(datos.admin.uid, autenticado_en=None),
    })


@pytest.fixture
def cliente(settings, engine, verificador):
    app = create_app(settings_ip(settings), verificador=verificador)
    with TestClient(app, base_url=URL_BASE) as c:
        yield c
    app.state.engine.dispose()


def sesion_bd(factory, sesion_id: int) -> Sesion:  # type: ignore[no-untyped-def]
    with factory() as session:
        return session.get(Sesion, sesion_id)


def id_actual(cliente, cabeceras) -> int:  # type: ignore[no-untyped-def]
    return next(s["id"] for s in cliente.get("/sesiones", headers=cabeceras).json() if s["actual"])


def envejecer(factory, sesion_id: int, **intervalos: str) -> None:  # type: ignore[no-untyped-def]
    """Desplaza instantes de la sesión hacia el pasado con el reloj de la BD."""
    asignaciones = ", ".join(f"{col} = now() - interval '{iv}'" for col, iv in intervalos.items())
    with factory() as session, session.begin():
        session.execute(text(f"UPDATE sesion SET {asignaciones} WHERE id = :id"), {"id": sesion_id})


def assert_sesion_invalida(r) -> None:  # type: ignore[no-untyped-def]
    assert r.status_code == 401, r.text
    assert r.json() == {"codigo": "SESION_INVALIDA",
                        "mensaje": "Sesión ausente, vencida o revocada. Inicie sesión de nuevo.", "detalle": {}}


# ----------------------------------------------------------------- creación


def test_creacion_cookies_seguras_y_secretos_solo_como_hash(cliente, factory):
    r = cliente.post("/sesiones", headers={"Authorization": f"Bearer {T_ADMIN}", "User-Agent": "Equipo caja 1"})
    assert r.status_code == 201, r.text
    assert r.headers["cache-control"] == "no-store"
    cookies = {c.split("=", 1)[0]: c.lower() for c in r.headers.get_list("set-cookie")}
    for nombre in (COOKIE_SESION, COOKIE_CSRF):
        assert nombre.startswith("__Host-")
        atributos = cookies[nombre]
        assert "; secure" in atributos and "; path=/" in atributos and "samesite=strict" in atributos
        assert "domain=" not in atributos and "max-age=43200" in atributos
    assert "; httponly" in cookies[COOKIE_SESION]
    assert "httponly" not in cookies[COOKIE_CSRF]  # el frontend la lee para enviarla en X-CSRF-Token
    cuerpo = r.json()
    secreto, csrf = r.cookies[COOKIE_SESION], cuerpo["csrf_token"]
    assert r.cookies[COOKIE_CSRF] == csrf and len(secreto) == 43 and secreto != csrf
    assert cuerpo["inactividad_maxima_segundos"] == 900 and cuerpo["duracion_maxima_segundos"] == 43200
    assert cuerpo["sesion"]["actual"] is True and cuerpo["sesion"]["dispositivo"] == "Equipo caja 1"
    assert secreto not in r.text
    fila = sesion_bd(factory, cuerpo["sesion"]["id"])
    assert fila.hash_identificador == hashlib.sha256(secreto.encode()).digest()
    assert fila.hash_csrf == hashlib.sha256(csrf.encode()).digest()
    assert fila.segundo_factor == "totp" and fila.uid_externo == "t-admin" and fila.revocada_en is None
    with factory() as session:
        volcado = session.execute(text("SELECT row_to_json(s)::text FROM sesion s")).scalar_one()
    assert secreto not in volcado and csrf not in volcado


def test_secretos_aleatorios_distintos_por_sesion(cliente):
    valores = set()
    for _ in range(5):
        r = cliente.post("/sesiones", headers={"Authorization": f"Bearer {T_ADMIN}"})
        valores |= {r.cookies[COOKIE_SESION], r.json()["csrf_token"]}
        cliente.cookies.clear()
    assert len(valores) == 10


@pytest.mark.parametrize("token,esperado", [("t.antiguo", 401), ("t.sin.auth.time", 401), ("t.casi.antiguo", 201)])
def test_autenticacion_reciente_para_crear_sesion(cliente, factory, token, esperado):
    r = cliente.post("/sesiones", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == esperado, r.text
    if esperado == 401:
        assert r.json()["codigo"] == "AUTENTICACION_RECIENTE_REQUERIDA"
        assert r.headers["www-authenticate"] == 'Bearer error="invalid_token"'
        with factory() as session:
            assert session.scalars(select(Sesion)).all() == []


def test_sesion_ligada_al_uid_del_token(cliente, datos: Datos, factory):
    cab = abrir_sesion(cliente, T_OP_CENTRO)
    assert cliente.get("/sedes", headers=cab).status_code == 200
    with factory() as session, session.begin():
        session.execute(update(Usuario).where(Usuario.id == datos.op_centro.usuario_id).values(uid_externo="otro-uid"))
    assert cliente.get("/sedes", headers=cab).status_code == 401


def test_la_bd_solo_admite_sesiones_con_totp(factory, datos: Datos):
    with pytest.raises(IntegrityError), factory() as session, session.begin():
        session.add(Sesion(usuario_id=datos.admin.usuario_id, uid_externo="t-admin", hash_identificador=b"x" * 32,
                           hash_csrf=b"y" * 32, segundo_factor="phone", autenticado_en=datetime.now(UTC),
                           expira_en=datetime.now(UTC) + timedelta(hours=1)))


# ----------------------------------------------------------------- inactividad y duración máxima


def test_inactividad_maxima_de_15_minutos_sin_renovacion(cliente, factory):
    cab = abrir_sesion(cliente, T_ADMIN)
    sid = id_actual(cliente, cab)
    envejecer(factory, sid, creada_en="20 minutes", ultima_actividad_en="14 minutes")
    assert cliente.get("/sedes", headers=cab).status_code == 200  # actividad renovada
    assert (datetime.now(UTC) - sesion_bd(factory, sid).ultima_actividad_en) < timedelta(minutes=1)
    envejecer(factory, sid, ultima_actividad_en="15 minutes 1 second")
    antes = sesion_bd(factory, sid).ultima_actividad_en
    for _ in range(2):  # sigue inválida: ningún intento la reactiva
        assert_sesion_invalida(cliente.get("/sedes", headers=cab))
        assert_sesion_invalida(cliente.post("/fabricantes", json={"nombre": "x"}, headers=cab))
    assert sesion_bd(factory, sid).ultima_actividad_en == antes


def test_duracion_maxima_absoluta(cliente, factory):
    cab = abrir_sesion(cliente, T_ADMIN)
    sid = id_actual(cliente, cab)
    envejecer(factory, sid, creada_en="13 hours", expira_en="1 second")
    assert_sesion_invalida(cliente.get("/sedes", headers=cab))


def test_sesion_vencida_requiere_nuevo_inicio_de_sesion(cliente, factory):
    cab = abrir_sesion(cliente, T_ADMIN)
    envejecer(factory, id_actual(cliente, cab), ultima_actividad_en="16 minutes")
    assert_sesion_invalida(cliente.get("/sedes", headers=cab))
    nueva = abrir_sesion(cliente, T_ADMIN)  # nuevo ID token reciente con TOTP
    assert cliente.get("/sedes", headers=nueva).status_code == 200
    assert_sesion_invalida(cliente.get("/sedes", headers=cab))


# ----------------------------------------------------------------- dispositivos y revocación


def test_sesiones_independientes_por_dispositivo(cliente):
    movil = abrir_sesion(cliente, T_ADMIN, dispositivo="Movil")
    equipo = abrir_sesion(cliente, T_ADMIN, dispositivo="Equipo")
    lista = cliente.get("/sesiones", headers=equipo).json()
    assert [(s["dispositivo"], s["actual"]) for s in lista] == [("Movil", False), ("Equipo", True)]
    assert all(set(s) == {"id", "creada_en", "ultima_actividad_en", "expira_en", "dispositivo", "actual"}
               for s in lista)
    # Revocación individual desde otro dispositivo.
    assert cliente.delete(f"/sesiones/{lista[0]['id']}", headers=equipo).status_code == 204
    assert_sesion_invalida(cliente.get("/sedes", headers=movil))
    assert cliente.get("/sedes", headers=equipo).status_code == 200
    assert cliente.delete(f"/sesiones/{lista[0]['id']}", headers=equipo).status_code == 404  # ya revocada


def test_cierre_de_la_sesion_actual_y_reutilizacion(cliente, factory):
    cab = abrir_sesion(cliente, T_ADMIN)
    otra = abrir_sesion(cliente, T_ADMIN)
    sid = id_actual(cliente, cab)
    r = cliente.delete("/sesiones/actual", headers=cab)
    assert r.status_code == 204
    borradas = " ".join(r.headers.get_list("set-cookie")).lower()
    assert f"{COOKIE_SESION.lower()}=" in borradas and f"{COOKIE_CSRF.lower()}=" in borradas
    assert "max-age=0" in borradas
    for _ in range(3):  # reutilizar la cookie cerrada nunca vuelve a funcionar
        assert_sesion_invalida(cliente.get("/sedes", headers=cab))
    fila = sesion_bd(factory, sid)
    assert fila.motivo_revocacion == "CIERRE" and fila.revocada_en is not None
    assert cliente.get("/sedes", headers=otra).status_code == 200


def test_revocacion_de_todas_las_sesiones(cliente, datos: Datos):
    propias = [abrir_sesion(cliente, T_OP_CENTRO) for _ in range(3)]
    ajena = abrir_sesion(cliente, T_OP_NORTE)
    r = cliente.delete("/sesiones", headers=propias[0])
    assert r.status_code == 200 and r.json() == {"revocadas": 3}
    for cab in propias:
        assert_sesion_invalida(cliente.get("/sedes", headers=cab))
    assert cliente.get("/sedes", headers=ajena).status_code == 200  # no afecta a otros usuarios


def test_no_se_revocan_ni_listan_sesiones_ajenas(cliente):
    admin = abrir_sesion(cliente, T_ADMIN)
    op = abrir_sesion(cliente, T_OP_CENTRO)
    sid_op = id_actual(cliente, op)
    # Ni siquiera el administrador revoca aquí sesiones de otros (eso será C9).
    r = cliente.delete(f"/sesiones/{sid_op}", headers=admin)
    assert r.status_code == 404 and r.json()["codigo"] == "NO_ENCONTRADO"
    assert cliente.get("/sedes", headers=op).status_code == 200
    assert sid_op not in {s["id"] for s in cliente.get("/sesiones", headers=admin).json()}


def test_nuevo_inicio_en_el_mismo_navegador_reemplaza_la_sesion(cliente, factory):
    r1 = cliente.post("/sesiones", headers={"Authorization": f"Bearer {T_ADMIN}"})
    viejo = r1.cookies[COOKIE_SESION]
    # El almacén de cookies conserva la anterior y la envía con el nuevo inicio.
    r2 = cliente.post("/sesiones", headers={"Authorization": f"Bearer {T_ADMIN}"})
    assert r2.status_code == 201
    cliente.cookies.clear()
    assert_sesion_invalida(cliente.get("/sedes", headers={"Cookie": f"{COOKIE_SESION}={viejo}"}))
    assert sesion_bd(factory, r1.json()["sesion"]["id"]).motivo_revocacion == "REEMPLAZADA"


# ----------------------------------------------------------------- cookie inválida y Bearer


@pytest.mark.parametrize("valor", ["", "x", "a" * 42, "a" * 44, "a" * 42 + "!", "a" * 43])
def test_cookie_mal_formada_o_desconocida(cliente, valor):
    assert_sesion_invalida(cliente.get("/sedes", headers={"Cookie": f"{COOKIE_SESION}={valor}"}))


def test_cookie_csrf_sola_no_autentica(cliente):
    cab = abrir_sesion(cliente, T_ADMIN)
    csrf = cab[CABECERA_CSRF]
    assert_sesion_invalida(cliente.get("/sedes", headers={"Cookie": f"{COOKIE_CSRF}={csrf}", CABECERA_CSRF: csrf}))
    assert_sesion_invalida(cliente.get("/sedes", headers={"Cookie": f"{COOKIE_SESION}={csrf}"}))


# ----------------------------------------------------------------- CSRF


def test_csrf_obligatorio_en_metodos_no_seguros(cliente, datos: Datos, factory):
    cab = abrir_sesion(cliente, T_ADMIN)
    otra = abrir_sesion(cliente, T_ADMIN)
    assert cliente.get("/sedes", headers=sin_csrf(cab)).status_code == 200  # lectura sin CSRF
    for csrf in (None, "", "x" * 43, otra[CABECERA_CSRF], cab[CABECERA_CSRF] + "a"):
        cabeceras = sin_csrf(cab) if csrf is None else {**sin_csrf(cab), CABECERA_CSRF: csrf}
        r = cliente.post("/fabricantes", json={"nombre": f"CSRF {csrf!r}"}, headers=cabeceras)
        assert r.status_code == 403 and r.json()["codigo"] == "CSRF_INVALIDO", r.text
        assert cliente.delete("/sesiones", headers=cabeceras).status_code == 403
        r = cliente.post(f"/sedes/{datos.centro}/entradas", json={"lineas": []},
                         headers={**cabeceras, "Idempotency-Key": uuid.uuid4().hex})
        assert r.status_code == 403 and r.json()["codigo"] == "CSRF_INVALIDO"
    fabricantes = cliente.get("/fabricantes", headers=cab).json()
    assert not any(f["nombre"].startswith("CSRF") for f in fabricantes)
    assert cliente.get("/sedes", headers=cab).status_code == 200  # ninguna sesión revocada
    assert cliente.post("/fabricantes", json={"nombre": "Con CSRF"}, headers=cab).status_code == 201


# ----------------------------------------------------------------- concurrencia


def test_revocacion_concurrente_prevalece_sobre_la_validacion(factory, datos: Datos, cliente):
    """La validación espera el bloqueo de la fila; tras confirmarse la
    revocación, READ COMMITTED reevalúa la condición y la rechaza."""
    cab = abrir_sesion(cliente, T_ADMIN)
    secreto = cab["Cookie"].split("=", 1)[1]
    sid = id_actual(cliente, cab)
    revocando = factory()
    revocando.begin()
    revocando.execute(update(Sesion).where(Sesion.id == sid).values(
        revocada_en=datetime.now(UTC), motivo_revocacion="REVOCACION_INDIVIDUAL"))
    resultado: list[object] = []

    def validar() -> None:
        with factory() as session, session.begin():
            try:
                resultado.append(sesiones.validar_sesion(session, secreto, exigir_csrf=False, csrf=None))
            except SesionInvalida as error:
                resultado.append(error)

    hilo = threading.Thread(target=validar)
    hilo.start()
    time.sleep(0.5)
    assert hilo.is_alive()  # bloqueada por la revocación en curso
    revocando.commit()
    revocando.close()
    hilo.join(10)
    assert len(resultado) == 1 and isinstance(resultado[0], SesionInvalida)


def test_uso_concurrente_de_la_misma_sesion(cliente):
    cab = abrir_sesion(cliente, T_ADMIN)
    codigos: list[int] = []

    def pedir() -> None:
        codigos.append(cliente.get("/sedes", headers=cab).status_code)

    hilos = [threading.Thread(target=pedir) for _ in range(8)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(30)
    assert codigos == [200] * 8


# ----------------------------------------------------------------- superficie y secretos


def test_sesiones_no_existen_en_modo_dev(client, datos: Datos):
    assert client.post("/sesiones").status_code == 404
    assert client.get("/sesiones", headers={"X-Usuario-Uid": datos.admin.uid}).status_code == 404


def test_secretos_fuera_de_registros_y_respuestas(cliente, caplog):
    caplog.set_level(logging.DEBUG)
    r = cliente.post("/sesiones", headers={"Authorization": f"Bearer {T_ADMIN}"})
    secreto, csrf = r.cookies[COOKIE_SESION], r.json()["csrf_token"]
    cliente.cookies.clear()
    cab = {"Cookie": f"{COOKIE_SESION}={secreto}", CABECERA_CSRF: csrf}
    textos = [cliente.get("/sesiones", headers=cab).text, cliente.delete("/sesiones/actual", headers=cab).text,
              cliente.get("/sedes", headers=cab).text]
    for texto in textos:
        assert secreto not in texto and csrf not in texto
    assert secreto not in caplog.text and csrf not in caplog.text and T_ADMIN not in caplog.text
