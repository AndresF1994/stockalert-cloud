"""Fase 3, C9: administración privada de identidades.

Servicio público (intermediario) + servicio privado en el mismo proceso, con
Identity Platform simulado. La comprobación IAM de Cloud Run (roles/run.invoker)
no se simula como prueba de seguridad: aquí se prueba la segunda capa, la
validación independiente de la sesión y del rol en el servicio privado.
"""

import threading
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.admin.main import AdministracionNoDisponible, create_admin_app
from app.api.cliente_admin import CABECERA_SESION_REENVIADA
from app.api.deps import CABECERA_CSRF, COOKIE_SESION
from app.main import create_app
from app.models import OperacionAuditoria, Usuario
from app.services import empleados
from app.services.empleados import UltimoAdministrador
from app.services.errores import Conflicto
from tests.conftest import Datos
from tests.gestor_simulado import ClienteAdministracionEnProceso, GestorSimulado
from tests.sesiones_ayuda import URL_BASE, abrir_sesion, identidad
from tests.test_autenticacion_bearer import _entorno_limpio, settings_ip  # noqa: F401
from tests.verificador_simulado import VerificadorSimulado

R = "/administracion/empleados"


class Entorno:
    def __init__(self, publico: TestClient, privado: TestClient, gestor: GestorSimulado,
                 cliente: ClienteAdministracionEnProceso, datos: Datos) -> None:
        self.publico, self.privado, self.gestor, self.cliente, self.datos = publico, privado, gestor, cliente, datos

    def sesion(self, token: str) -> dict[str, str]:
        return abrir_sesion(self.publico, token)


@pytest.fixture
def entorno(settings, engine, datos: Datos):
    gestor = GestorSimulado()
    for uid in ("t-admin", "t-op-centro", "t-op-norte", "t-op-sur"):
        gestor.cuentas[uid] = {"email": f"{uid}@ejemplo.test", "nombre": uid, "habilitada": True,
                               "factores": ["totp"], "contrasena_invalidada": False, "tokens_revocados": 0}
    app_privada = create_admin_app(settings_ip(settings), gestor=gestor)
    verificador = VerificadorSimulado({
        "t.admin": identidad(datos.admin.uid), "t.op.centro": identidad(datos.op_centro.uid),
        "t.op.norte": identidad(datos.op_norte.uid), "t.op.norte.sin.mfa": identidad(datos.op_norte.uid,
                                                                                     segundo_factor=None),
        "t.admin2": identidad("t-admin-2"),
    })
    with TestClient(app_privada, base_url=URL_BASE) as privado:
        cliente = ClienteAdministracionEnProceso(privado)
        app_publica = create_app(settings_ip(settings), verificador=verificador, cliente_admin=cliente)
        with TestClient(app_publica, base_url=URL_BASE) as publico:
            yield Entorno(publico, privado, gestor, cliente, datos)
        app_publica.state.engine.dispose()
    app_privada.state.engine.dispose()


def reenviadas(cab: dict[str, str]) -> dict[str, str]:
    """Cabeceras que el servicio público envía al privado para esta sesión."""
    return {CABECERA_SESION_REENVIADA: cab["Cookie"].split("=", 1)[1], CABECERA_CSRF: cab[CABECERA_CSRF]}


def eventos(factory, operacion: str) -> list[OperacionAuditoria]:  # type: ignore[no-untyped-def]
    with factory() as s:
        return list(s.scalars(select(OperacionAuditoria).where(OperacionAuditoria.operacion == operacion)
                              .order_by(OperacionAuditoria.id)))


def segundo_admin(e: Entorno) -> dict[str, str]:
    admin = e.sesion("t.admin")
    e.gestor.uid_forzado = "t-admin-2"
    r = e.publico.post(R, json={"email": "admin2@ejemplo.test", "nombre_visible": "Admin 2",
                                "rol": "ADMINISTRADOR"}, headers=admin)
    assert r.status_code == 201, r.text
    e.gestor.uid_forzado = None
    return e.sesion("t.admin2")


def assert_codigo(r, estado: int, codigo: str) -> None:  # type: ignore[no-untyped-def]
    assert r.status_code == estado and r.json()["codigo"] == codigo, r.text


# ----------------------------------------------------------------- creación


def test_admin_crea_operador_a_traves_del_servicio_publico(entorno: Entorno, factory):
    e = entorno
    admin = e.sesion("t.admin")
    r = e.publico.post(R, json={"email": "nuevo@ejemplo.test", "nombre_visible": "Nuevo",
                                "rol": "OPERADOR", "sede_id": e.datos.sur}, headers=admin)
    assert r.status_code == 201, r.text
    creado = r.json()
    assert (creado["rol"], creado["sede_id"], creado["activo"]) == ("OPERADOR", e.datos.sur, True)
    assert e.gestor.cuentas[creado["uid"]]["email"] == "nuevo@ejemplo.test"
    assert creado["uid"] in {x["uid"] for x in e.publico.get(R, headers=admin).json()}
    (evento,) = eventos(factory, "EMPLEADO_CREADO")
    assert evento.detalle == {"uid": creado["uid"], "rol": "OPERADOR", "sede_id": e.datos.sur}
    assert "nuevo@ejemplo.test" not in str(evento.detalle)  # el correo no se guarda en PostgreSQL
    assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("cuerpo,estado", [
    ({"email": "x@ejemplo.test", "nombre_visible": "X", "rol": "OPERADOR"}, 422),              # sin sede
    ({"email": "x@ejemplo.test", "nombre_visible": "X", "rol": "ADMINISTRADOR", "sede_id": 1}, 422),
    ({"email": "x@ejemplo.test", "nombre_visible": "X", "rol": "OPERADOR", "sede_id": 999}, 404),
    ({"email": "no-es-correo", "nombre_visible": "X", "rol": "OPERADOR", "sede_id": 1}, 422),
    ({"email": "x@ejemplo.test", "nombre_visible": "X", "rol": "SUPERADMIN"}, 422),
    ({"email": "x@ejemplo.test", "nombre_visible": "X", "rol": "OPERADOR", "sede_id": 1, "password": "a"}, 422),
])
def test_creacion_invalida_no_toca_identity_platform(entorno: Entorno, cuerpo, estado):
    r = entorno.publico.post(R, json=cuerpo, headers=entorno.sesion("t.admin"))
    assert r.status_code == estado, r.text
    assert entorno.gestor.llamadas == []


def test_correo_existente_en_identity_platform(entorno: Entorno, factory):
    r = entorno.publico.post(R, json={"email": "t-op-norte@ejemplo.test", "nombre_visible": "X", "rol": "OPERADOR",
                                      "sede_id": entorno.datos.norte}, headers=entorno.sesion("t.admin"))
    assert_codigo(r, 409, "IDENTIDAD_EXISTENTE")
    with factory() as s:
        assert s.scalar(select(text("count(*)")).select_from(Usuario)) == 4


def test_fallo_en_postgresql_compensa_la_cuenta_creada(entorno: Entorno, factory):
    e = entorno
    e.gestor.uid_forzado = "t-op-norte-duplicado"
    with factory() as s, s.begin():  # el uid ya existe en PostgreSQL: conflicto entre sistemas
        s.add(Usuario(uid_externo="t-op-norte-duplicado", nombre_visible="Previo"))
    r = e.publico.post(R, json={"email": "dup@ejemplo.test", "nombre_visible": "X", "rol": "OPERADOR",
                                "sede_id": e.datos.norte}, headers=e.sesion("t.admin"))
    assert_codigo(r, 409, "CONFLICTO")
    assert ("eliminar", "t-op-norte-duplicado") in e.gestor.llamadas
    assert "t-op-norte-duplicado" not in e.gestor.cuentas
    assert len(eventos(factory, "EMPLEADO_CREACION_REVERTIDA")) == 1


def test_fallo_de_la_compensacion_queda_auditado(entorno: Entorno, factory):
    e = entorno
    e.gestor.uid_forzado = "uid-colision"
    with factory() as s, s.begin():
        s.add(Usuario(uid_externo="uid-colision", nombre_visible="Previo"))
    e.gestor.caido("eliminar")
    r = e.publico.post(R, json={"email": "c@ejemplo.test", "nombre_visible": "X", "rol": "OPERADOR",
                                "sede_id": e.datos.norte}, headers=e.sesion("t.admin"))
    assert_codigo(r, 503, "IDENTIDAD_NO_SINCRONIZADA")
    (evento,) = eventos(factory, "EMPLEADO_CREACION_INCONSISTENTE")
    assert evento.detalle == {"uid": "uid-colision", "pendiente": "ELIMINAR_CUENTA_IDENTITY_PLATFORM"}


def test_identity_platform_caido_al_crear(entorno: Entorno, factory):
    entorno.gestor.caido("crear")
    r = entorno.publico.post(R, json={"email": "z@ejemplo.test", "nombre_visible": "Z", "rol": "OPERADOR",
                                      "sede_id": entorno.datos.sur}, headers=entorno.sesion("t.admin"))
    assert_codigo(r, 503, "IDENTIDAD_NO_DISPONIBLE")
    assert eventos(factory, "EMPLEADO_CREADO") == []


# ----------------------------------------------------------------- suplantación y elevación de privilegios


def test_operador_no_administra_empleados(entorno: Entorno, factory):
    e = entorno
    op = e.sesion("t.op.centro")
    oid = e.datos.op_centro.usuario_id
    peticiones = [("GET", R, None), ("POST", R, {"email": "a@ejemplo.test", "nombre_visible": "A",
                                                   "rol": "ADMINISTRADOR"}),
                  ("PUT", f"{R}/{oid}/rol", {"rol": "ADMINISTRADOR"}),
                  ("POST", f"{R}/{e.datos.admin.usuario_id}/desactivacion", None),
                  ("POST", f"{R}/{oid}/activacion", None),
                  ("POST", f"{R}/{e.datos.admin.usuario_id}/recuperacion-totp",
                   {"metodo": "PRESENCIAL", "referencia": "ACTA-1"})]
    for metodo, ruta, cuerpo in peticiones:
        assert_codigo(e.publico.request(metodo, ruta, headers=op, json=cuerpo), 403, "PERMISO_DENEGADO")
        # Aunque alcanzara el servicio privado con su sesión, también se rechaza.
        r = e.privado.request(metodo, ruta.removeprefix("/administracion"), headers=reenviadas(op), json=cuerpo)
        assert_codigo(r, 403, "PERMISO_DENEGADO")
    assert e.cliente.enviadas == [] and e.gestor.llamadas == []
    assert len(eventos(factory, "AUTORIZACION_DENEGADA")) == 2 * 5  # escrituras en ambos servicios


@pytest.mark.parametrize("falsas", [
    {},
    {"X-Usuario-Uid": "t-admin"},
    {"X-Admin": "true", "X-Rol": "ADMINISTRADOR", "X-Goog-Authenticated-User-Email": "admin@ejemplo.test"},
    {"Authorization": "Bearer t.admin"},
    {"X-Serverless-Authorization": "Bearer t.admin"},
])
def test_el_servicio_privado_no_acepta_identidades_declaradas(entorno: Entorno, falsas):
    assert_codigo(entorno.privado.get("/empleados", headers=falsas), 401, "SESION_INVALIDA")
    assert_codigo(entorno.privado.post(f"/empleados/{entorno.datos.op_norte.usuario_id}/desactivacion",
                                       headers=falsas), 401, "SESION_INVALIDA")


def test_el_servicio_privado_ignora_la_cookie_del_navegador(entorno: Entorno):
    admin = entorno.sesion("t.admin")
    assert_codigo(entorno.privado.get("/empleados", headers={"Cookie": admin["Cookie"]}), 401, "SESION_INVALIDA")
    assert entorno.privado.get("/empleados", headers=reenviadas(admin)).status_code == 200


def test_sesion_revocada_o_vencida_en_ambos_servicios(entorno: Entorno, factory):
    e = entorno
    admin = e.sesion("t.admin")
    assert e.publico.delete("/sesiones/actual", headers=admin).status_code == 204
    assert_codigo(e.publico.get(R, headers=admin), 401, "SESION_INVALIDA")
    assert_codigo(e.privado.get("/empleados", headers=reenviadas(admin)), 401, "SESION_INVALIDA")
    otra = e.sesion("t.admin")
    with factory() as s, s.begin():
        s.execute(text("UPDATE sesion SET ultima_actividad_en = now() - interval '16 minutes' "
                       "WHERE revocada_en IS NULL"))
    assert_codigo(e.privado.get("/empleados", headers=reenviadas(otra)), 401, "SESION_INVALIDA")
    assert e.cliente.enviadas == []


def test_csrf_exigido_en_ambos_servicios(entorno: Entorno):
    e = entorno
    admin = e.sesion("t.admin")
    sin = {k: v for k, v in admin.items() if k != CABECERA_CSRF}
    ruta = f"/empleados/{e.datos.op_norte.usuario_id}/desactivacion"
    assert_codigo(e.publico.post("/administracion" + ruta, headers=sin), 403, "CSRF_INVALIDO")
    privadas = {CABECERA_SESION_REENVIADA: reenviadas(admin)[CABECERA_SESION_REENVIADA]}
    assert_codigo(e.privado.post(ruta, headers=privadas), 403, "CSRF_INVALIDO")
    assert_codigo(e.privado.post(ruta, headers={**privadas, CABECERA_CSRF: "a" * 43}), 403, "CSRF_INVALIDO")
    assert e.gestor.llamadas == []


def test_el_publico_solo_reenvia_sesion_y_csrf(entorno: Entorno):
    admin = entorno.sesion("t.admin")
    r = entorno.publico.get(R, headers={**admin, "Authorization": "Bearer t.admin", "X-Usuario-Uid": "t-admin"})
    assert r.status_code == 200
    (envio,) = entorno.cliente.enviadas
    assert set(envio["cabeceras"]) == {CABECERA_SESION_REENVIADA, CABECERA_CSRF}
    assert envio["ruta"] == "/empleados"


# ----------------------------------------------------------------- roles y último administrador


def test_cambio_de_rol_revoca_las_sesiones_del_empleado(entorno: Entorno, factory):
    e = entorno
    admin, op = e.sesion("t.admin"), e.sesion("t.op.centro")
    r = e.publico.put(f"{R}/{e.datos.op_centro.usuario_id}/rol", json={"rol": "OPERADOR", "sede_id": e.datos.norte},
                      headers=admin)
    assert r.status_code == 200 and r.json()["sede_id"] == e.datos.norte
    assert_codigo(e.publico.get("/sedes", headers=op), 401, "SESION_INVALIDA")
    nueva = e.sesion("t.op.centro")
    assert e.publico.get(f"/sedes/{e.datos.norte}/inventario", headers=nueva).status_code == 200
    assert_codigo(e.publico.get(f"/sedes/{e.datos.centro}/inventario", headers=nueva), 403, "PERMISO_DENEGADO")
    (evento,) = eventos(factory, "EMPLEADO_ROL_CAMBIADO")
    assert evento.detalle["anterior"] == {"rol": "OPERADOR", "sede_id": e.datos.centro}
    assert evento.detalle["sesiones_revocadas"] == 1


def test_no_se_retira_el_ultimo_administrador(entorno: Entorno):
    e = entorno
    admin = e.sesion("t.admin")
    aid = e.datos.admin.usuario_id
    assert_codigo(e.publico.put(f"{R}/{aid}/rol", json={"rol": "OPERADOR", "sede_id": e.datos.centro},
                                headers=admin), 409, "ULTIMO_ADMINISTRADOR")
    assert_codigo(e.publico.post(f"{R}/{aid}/desactivacion", headers=admin), 409, "OPERACION_SOBRE_SI_MISMO")
    admin2 = segundo_admin(e)
    # Con dos administradores, uno puede degradar al otro, pero no al último restante.
    assert e.publico.put(f"{R}/{aid}/rol", json={"rol": "OPERADOR", "sede_id": e.datos.centro},
                         headers=admin2).status_code == 200
    with e.publico.app.state.session_factory() as s:
        aid2 = s.scalar(select(Usuario.id).where(Usuario.uid_externo == "t-admin-2"))
    assert_codigo(e.publico.put(f"{R}/{aid2}/rol", json={"rol": "OPERADOR", "sede_id": e.datos.centro},
                                headers=admin2), 409, "ULTIMO_ADMINISTRADOR")


def test_degradaciones_concurrentes_no_dejan_cero_administradores(entorno: Entorno, factory):
    e = entorno
    segundo_admin(e)
    with factory() as s:
        a1 = empleados.obtener(s, e.datos.admin.usuario_id)
        a2_id = s.scalar(select(Usuario.id).where(Usuario.uid_externo == "t-admin-2"))
    from app.services.autorizacion import Actor
    actores = {a1.id: Actor(usuario_id=a2_id, uid="t-admin-2", rol="ADMINISTRADOR", sede_id=None),
               a2_id: Actor(usuario_id=a1.id, uid="t-admin", rol="ADMINISTRADOR", sede_id=None)}
    resultados: list[object] = []
    barrera = threading.Barrier(2)

    def degradar(objetivo: int) -> None:
        barrera.wait()
        try:
            with factory() as s, s.begin():
                empleados.cambiar_asignacion(s, actores[objetivo], objetivo, rol="OPERADOR", sede_id=e.datos.sur)
            resultados.append("ok")
        except Conflicto as error:
            resultados.append(error)

    hilos = [threading.Thread(target=degradar, args=(x,)) for x in actores]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(30)
    assert sorted(map(type, resultados), key=str) == sorted([str, UltimoAdministrador], key=str)
    with factory() as s:
        assert empleados._administradores_activos(s) == 1


# ----------------------------------------------------------------- activación y desactivación


def test_desactivacion_bloquea_acceso_y_cuenta(entorno: Entorno, factory):
    e = entorno
    admin, op = e.sesion("t.admin"), e.sesion("t.op.norte")
    r = e.publico.post(f"{R}/{e.datos.op_norte.usuario_id}/desactivacion", headers=admin)
    assert r.status_code == 200 and r.json()["activo"] is False
    assert e.gestor.cuentas["t-op-norte"]["habilitada"] is False
    assert e.gestor.cuentas["t-op-norte"]["tokens_revocados"] == 1
    assert_codigo(e.publico.get("/sedes", headers=op), 401, "SESION_INVALIDA")
    assert e.publico.post("/sesiones", headers={"Authorization": "Bearer t.op.norte"}).status_code == 401
    r = e.publico.post(f"{R}/{e.datos.op_norte.usuario_id}/activacion", headers=admin)
    assert r.status_code == 200 and r.json()["activo"] is True
    assert e.gestor.llamadas[-1] == ("habilitar", "t-op-norte")
    assert e.publico.get("/sedes", headers=e.sesion("t.op.norte")).status_code == 200
    assert [ev.operacion for ev in eventos(factory, "EMPLEADO_DESACTIVADO")] == ["EMPLEADO_DESACTIVADO"]


def test_fallo_parcial_al_desactivar_deja_el_acceso_bloqueado(entorno: Entorno, factory):
    e = entorno
    admin = e.sesion("t.admin")
    e.gestor.caido("deshabilitar")
    r = e.publico.post(f"{R}/{e.datos.op_norte.usuario_id}/desactivacion", headers=admin)
    assert_codigo(r, 503, "IDENTIDAD_NO_SINCRONIZADA")
    assert e.publico.post("/sesiones", headers={"Authorization": "Bearer t.op.norte"}).status_code == 401
    (pendiente,) = eventos(factory, "IDENTIDAD_SINCRONIZACION_PENDIENTE")
    assert pendiente.detalle == {"uid": "t-op-norte", "operacion": "DESACTIVACION"}
    e.gestor.fallos.clear()  # reintento idempotente
    assert e.publico.post(f"{R}/{e.datos.op_norte.usuario_id}/desactivacion", headers=admin).status_code == 200
    assert e.gestor.cuentas["t-op-norte"]["habilitada"] is False


def test_fallo_de_identity_platform_al_activar_no_activa(entorno: Entorno):
    e = entorno
    admin = e.sesion("t.admin")
    assert e.publico.post(f"{R}/{e.datos.op_norte.usuario_id}/desactivacion", headers=admin).status_code == 200
    e.gestor.caido("habilitar")
    assert_codigo(e.publico.post(f"{R}/{e.datos.op_norte.usuario_id}/activacion", headers=admin), 503,
                  "IDENTIDAD_NO_DISPONIBLE")
    assert e.publico.post("/sesiones", headers={"Authorization": "Bearer t.op.norte"}).status_code == 401


# ----------------------------------------------------------------- recuperación de TOTP


def test_recuperacion_de_totp_controlada(entorno: Entorno, factory):
    e = entorno
    admin, op = e.sesion("t.admin"), e.sesion("t.op.norte")
    cuerpo = {"metodo": "PRESENCIAL", "referencia": "ACTA-2026-001"}
    r = e.publico.post(f"{R}/{e.datos.op_norte.usuario_id}/recuperacion-totp", json=cuerpo, headers=admin)
    assert r.status_code == 200, r.text
    assert [op_ for op_, uid in e.gestor.llamadas if uid == "t-op-norte"] == [
        "revocar_tokens", "invalidar_contrasena", "eliminar_factores"]
    cuenta = e.gestor.cuentas["t-op-norte"]
    assert cuenta["factores"] == [] and cuenta["contrasena_invalidada"] is True
    assert_codigo(e.publico.get("/sedes", headers=op), 401, "SESION_INVALIDA")
    # Sin bypass: un inicio de sesión sin TOTP sigue sin obtener sesión.
    assert_codigo(e.publico.post("/sesiones", headers={"Authorization": "Bearer t.op.norte.sin.mfa"}), 403,
                  "MFA_REQUERIDO")
    (inicio,) = eventos(factory, "RECUPERACION_TOTP_INICIADA")
    assert inicio.detalle["verificacion_metodo"] == "PRESENCIAL"
    assert inicio.detalle["verificacion_referencia"] == "ACTA-2026-001"
    assert inicio.usuario_id == e.datos.admin.usuario_id
    assert len(eventos(factory, "RECUPERACION_TOTP_COMPLETADA")) == 1


def test_recuperacion_de_totp_restricciones(entorno: Entorno):
    e = entorno
    admin = e.sesion("t.admin")
    ruta = f"{R}/{e.datos.admin.usuario_id}/recuperacion-totp"
    valido = {"metodo": "PRESENCIAL", "referencia": "ACTA-1"}
    assert_codigo(e.publico.post(ruta, json=valido, headers=admin), 409, "OPERACION_SOBRE_SI_MISMO")
    for cuerpo in ({}, {"metodo": "CORREO", "referencia": "x"}, {"metodo": "PRESENCIAL", "referencia": ""},
                   {"metodo": "PRESENCIAL", "referencia": "x", "codigo_totp": "123456"}):
        assert e.publico.post(f"{R}/{e.datos.op_norte.usuario_id}/recuperacion-totp", json=cuerpo,
                              headers=admin).status_code == 422
    assert e.gestor.llamadas == []


def test_fallo_parcial_en_la_recuperacion(entorno: Entorno, factory):
    e = entorno
    e.gestor.caido("eliminar_factores")
    r = e.publico.post(f"{R}/{e.datos.op_norte.usuario_id}/recuperacion-totp",
                       json={"metodo": "VIDEOLLAMADA_CON_DOCUMENTO", "referencia": "R-7"}, headers=e.sesion("t.admin"))
    assert_codigo(r, 503, "IDENTIDAD_NO_SINCRONIZADA")
    assert e.gestor.cuentas["t-op-norte"]["factores"] == ["totp"]  # sigue protegida por su TOTP
    assert eventos(factory, "RECUPERACION_TOTP_COMPLETADA") == []
    assert len(eventos(factory, "IDENTIDAD_SINCRONIZACION_PENDIENTE")) == 1


# ----------------------------------------------------------------- separación de servicios


def test_rutas_del_servicio_privado(entorno: Entorno):
    assert entorno.privado.get("/salud").status_code == 200
    assert_codigo(entorno.privado.get("/empleados"), 401, "SESION_INVALIDA")
    for ruta in ("/docs", "/openapi.json", "/redoc", "/sesiones", "/sedes", "/reservas"):
        assert entorno.privado.get(ruta).status_code == 404, ruta
    assert entorno.privado.post("/sesiones", headers={"Authorization": "Bearer t.admin"}).status_code == 404


def test_el_servicio_publico_no_gestiona_identity_platform():
    from pathlib import Path

    raiz = Path(__file__).resolve().parent.parent / "app"
    for ruta in [raiz / "main.py", *(raiz / "api").rglob("*.py"), *(raiz / "core").rglob("*.py")]:
        contenido = ruta.read_text(encoding="utf-8")
        assert "app.admin" not in contenido, ruta
        for prohibido in ("create_user", "update_user", "delete_user", "revoke_refresh_tokens", "accounts:update"):
            assert prohibido not in contenido, (ruta, prohibido)


def test_publico_sin_servicio_privado_configurado_responde_503(settings, engine, datos: Datos):
    app = create_app(settings_ip(settings), verificador=VerificadorSimulado({"t.admin": identidad("t-admin")}))
    with TestClient(app, base_url=URL_BASE) as c:
        assert c.get(R).status_code == 401  # primero la sesión
        r = c.get(R, headers=abrir_sesion(c, "t.admin"))
        assert_codigo(r, 503, "ADMINISTRACION_NO_DISPONIBLE")
    app.state.engine.dispose()


def test_seleccion_segura_del_gestor_y_del_cliente(settings, monkeypatch):
    with pytest.raises(AdministracionNoDisponible, match="identity_platform"):
        create_admin_app(settings, gestor=GestorSimulado())  # modo dev
    for entorno in ("local", "cloud"):
        with pytest.raises(AdministracionNoDisponible):
            create_admin_app(settings_ip(settings, environment=entorno), gestor=GestorSimulado())
    monkeypatch.setenv("K_SERVICE", "stockalert-admin")
    with pytest.raises(AdministracionNoDisponible):
        create_admin_app(settings_ip(settings), gestor=GestorSimulado())
    monkeypatch.delenv("K_SERVICE")
    from app.main import AutenticacionNoDisponible

    falso = ClienteAdministracionEnProceso(None)  # type: ignore[arg-type]
    with pytest.raises(AutenticacionNoDisponible):
        create_app(settings, cliente_admin=falso)  # dev
    with pytest.raises(AutenticacionNoDisponible):
        create_app(settings_ip(settings, environment="local"), verificador=VerificadorSimulado({}),
                   cliente_admin=falso)


def test_ninguna_clave_de_idempotencia_ni_secreto_en_la_auditoria(entorno: Entorno, factory):
    e = entorno
    admin = e.sesion("t.admin")
    e.publico.post(f"{R}/{e.datos.op_norte.usuario_id}/recuperacion-totp",
                   json={"metodo": "PRESENCIAL", "referencia": "A-" + uuid.uuid4().hex[:6]}, headers=admin)
    with factory() as s:
        texto = " ".join(s.execute(text("SELECT row_to_json(a)::text FROM operacion_auditoria a")).scalars())
    secreto = admin["Cookie"].split("=", 1)[1]
    assert secreto not in texto and admin[CABECERA_CSRF] not in texto and COOKIE_SESION not in texto
    assert "password" not in texto.lower() and "contrasena" not in texto.lower()
