"""Fase 3, C10: roles PostgreSQL de mínimo privilegio (scripts/sql/roles_produccion.sql).

Se aplica el script en el PostgreSQL local de pruebas y se ejecutan los dos
servicios CONECTADOS CON ESOS ROLES (`options=-c role=…`): así se comprueba que
los permisos bastan para operar y que no permiten borrar ni alterar la
auditoría. No prueba la configuración de Cloud SQL ni de IAM en GCP.
"""

import uuid
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import DBAPIError

from app.admin.main import create_admin_app
from app.main import create_app
from app.models import Base
from tests.conftest import Datos, crear_existencia, dias
from tests.gestor_simulado import ClienteAdministracionEnProceso, GestorSimulado
from tests.sesiones_ayuda import URL_BASE, abrir_sesion, identidad
from tests.test_autenticacion_bearer import _entorno_limpio, settings_ip  # noqa: F401
from tests.verificador_simulado import VerificadorSimulado

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "sql" / "roles_produccion.sql"
ROLES = ("stockalert_api", "stockalert_admin")
SOLO_ALTA = {"movimiento", "movimiento_detalle", "bloqueo_existencia", "reserva_historial", "operacion_auditoria",
             "outbox_evento"}


@pytest.fixture
def roles(engine):
    sql = SCRIPT.read_text(encoding="utf-8")
    for _ in range(2):  # idempotente
        with engine.begin() as conexion:
            conexion.exec_driver_sql(sql)
    return engine


def con_rol(url: str, rol: str) -> str:
    return f"{url}{'&' if '?' in url else '?'}options={quote(f'-c role={rol}')}"


def fijar_rol(motor, rol: str) -> None:  # type: ignore[no-untyped-def]
    """Cada conexión del pool de la aplicación adopta el rol (equivale a
    iniciar sesión con un usuario IAM miembro de ese rol)."""
    motor.dispose()
    event.listen(motor, "connect", lambda conexion, _registro: conexion.execute(f"SET ROLE {rol}"))


def privilegio(conexion, rol: str, tabla: str, permiso: str) -> bool:  # type: ignore[no-untyped-def]
    return conexion.execute(text("SELECT has_table_privilege(:r, :t, :p)"),
                            {"r": rol, "t": f"public.{tabla}", "p": permiso}).scalar_one()


def test_matriz_de_privilegios(roles):
    tablas = sorted(Base.metadata.tables)
    with roles.connect() as c:
        for tabla in tablas:
            # Toda tabla está cubierta por el script (una tabla nueva sin GRANT falla aquí).
            assert privilegio(c, "stockalert_api", tabla, "SELECT"), tabla
            for rol in ROLES:
                for permiso in ("DELETE", "TRUNCATE", "TRIGGER", "REFERENCES"):
                    assert not privilegio(c, rol, tabla, permiso), (rol, tabla, permiso)
            if tabla in SOLO_ALTA:
                assert privilegio(c, "stockalert_api", tabla, "INSERT")
                assert not privilegio(c, "stockalert_api", tabla, "UPDATE"), tabla
        for rol in ROLES:
            assert not privilegio(c, rol, "operacion_auditoria", "UPDATE")
            assert not c.execute(text("SELECT has_schema_privilege(:r, 'public', 'CREATE')"), {"r": rol}).scalar_one()
            assert not c.execute(text("SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls OR rolcanlogin "
                                      "FROM pg_roles WHERE rolname = :r"), {"r": rol}).scalar_one()
        # El servicio privado no ve inventario, reservas ni catálogo.
        visibles = {t for t in tablas if privilegio(c, "stockalert_admin", t, "SELECT")}
        assert visibles == {"sede", "usuario", "asignacion_rol", "sesion", "operacion_auditoria"}
        assert not privilegio(c, "stockalert_admin", "sesion", "INSERT")  # no crea sesiones
        assert not privilegio(c, "stockalert_api", "usuario", "UPDATE")  # el público no administra empleados


@pytest.mark.parametrize("rol", ROLES)
@pytest.mark.parametrize("sentencia", [
    "UPDATE operacion_auditoria SET resultado = 'RECHAZO'",
    "DELETE FROM operacion_auditoria",
    "TRUNCATE operacion_auditoria",
    "DROP TABLE operacion_auditoria",
    "ALTER TABLE operacion_auditoria DISABLE TRIGGER ALL",
    "CREATE TABLE intrusa (id int)",
])
def test_la_auditoria_no_se_altera_con_los_roles_de_la_aplicacion(roles, settings, rol, sentencia):
    motor = create_engine(con_rol(settings.database_url, rol))
    try:
        with pytest.raises(DBAPIError) as error, motor.begin() as c:
            c.execute(text(sentencia))
        assert "permission denied" in str(error.value.orig).lower() or "must be owner" in str(error.value.orig).lower()
    finally:
        motor.dispose()


def test_los_servicios_funcionan_con_sus_roles(roles, settings, datos: Datos, factory, reloj):
    """Flujo completo con los roles de producción: sesiones, inventario,
    reservas, auditoría y administración de empleados."""
    crear_existencia(factory, sede_id=datos.norte, presentacion_id=datos.acetaminofen, fabricante_id=datos.fab_alfa,
                     numero="ROL-1", vence=dias(reloj, 90), fisica=5)
    publico_settings = privado_settings = settings_ip(settings)
    gestor = GestorSimulado()
    gestor.cuentas["t-op-sur"] = {"email": "s@ejemplo.test", "nombre": "s", "habilitada": True, "factores": ["totp"],
                                  "contrasena_invalidada": False, "tokens_revocados": 0}
    app_privada = create_admin_app(privado_settings, gestor=gestor)
    fijar_rol(app_privada.state.engine, "stockalert_admin")
    verificador = VerificadorSimulado({"t.admin": identidad(datos.admin.uid), "t.centro": identidad(datos.op_centro.uid),
                                       "t.norte": identidad(datos.op_norte.uid)})
    with TestClient(app_privada, base_url=URL_BASE) as privado:
        app = create_app(publico_settings, verificador=verificador, cliente_admin=ClienteAdministracionEnProceso(privado))
        fijar_rol(app.state.engine, "stockalert_api")
        for motor, rol in ((app.state.engine, "stockalert_api"), (app_privada.state.engine, "stockalert_admin")):
            with motor.connect() as conexion:  # la aplicación opera realmente con el rol restringido
                assert conexion.execute(text("SELECT current_user")).scalar_one() == rol
        with TestClient(app, base_url=URL_BASE) as c:
            admin, centro, norte = (abrir_sesion(c, t) for t in ("t.admin", "t.centro", "t.norte"))
            k = lambda: {"Idempotency-Key": uuid.uuid4().hex}  # noqa: E731
            r = c.post(f"/sedes/{datos.centro}/entradas", headers={**centro, **k()}, json={"lineas": [
                {"presentacion_id": datos.acetaminofen, "fabricante_id": datos.fab_alfa, "numero_lote": "ROL-2",
                 "fecha_vencimiento": "2099-01-01", "cantidad": 3}]})
            assert r.status_code == 201, r.text
            assert c.get(f"/sedes/{datos.centro}/inventario", headers=centro).status_code == 200
            r = c.post("/reservas", headers={**centro, **k()},
                       json={"sede_recogida_id": datos.norte, "presentacion_id": datos.acetaminofen, "cantidad": 2})
            assert r.status_code == 201, r.text
            r = c.post(f"/reservas/{r.json()['id']}/entrega", headers={**norte, **k()})
            assert r.status_code == 200, r.text
            assert c.post("/fabricantes", json={"nombre": "Con rol"}, headers=admin).status_code == 201
            assert c.post("/fabricantes", json={"nombre": "x"}, headers=centro).status_code == 403  # auditada
            # Servicio privado con su rol.
            assert c.get("/administracion/empleados", headers=admin).status_code == 200
            r = c.post("/administracion/empleados", headers=admin, json={
                "email": "n@ejemplo.test", "nombre_visible": "N", "rol": "OPERADOR", "sede_id": datos.sur})
            assert r.status_code == 201, r.text
            r = c.put(f"/administracion/empleados/{r.json()['id']}/rol", headers=admin,
                      json={"rol": "OPERADOR", "sede_id": datos.norte})
            assert r.status_code == 200, r.text
            r = c.post(f"/administracion/empleados/{datos.op_sur.usuario_id}/desactivacion", headers=admin)
            assert r.status_code == 200, r.text
            assert c.delete("/sesiones", headers=centro).status_code == 200
        app.state.engine.dispose()
    app_privada.state.engine.dispose()
    with factory() as s:
        operaciones = set(s.execute(text("SELECT operacion FROM operacion_auditoria")).scalars())
    assert {"SESION_CREADA", "MOVIMIENTO_ENTRADA", "RESERVA_CREADA", "AUTORIZACION_DENEGADA", "EMPLEADO_CREADO",
            "EMPLEADO_ROL_CAMBIADO", "EMPLEADO_DESACTIVADO", "SESIONES_REVOCADAS"} <= operaciones
