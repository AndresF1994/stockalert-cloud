"""Infraestructura de pruebas con PostgreSQL REAL (nunca SQLite).

- Si existe TEST_DATABASE_URL, se usa esa base. ATENCIÓN: su esquema se borra y
  se recrea con las migraciones. Salvaguarda: el nombre de la base debe terminar
  en "_test" y el servidor debe ser local (localhost, 127.0.0.1 o ::1); si no,
  las pruebas se niegan a ejecutarse.
- Si no, se inicia un PostgreSQL 16 embebido (pgserver) en un directorio temporal.
  En CI (variable CI=true, la define GitHub Actions) TEST_DATABASE_URL es
  obligatoria: nunca se cae en silencio al servidor embebido.
"""

import os
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import psycopg
from sqlalchemy.engine import make_url
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.session import crear_engine, crear_session_factory
from app.main import create_app
from app.models import (
    AsignacionRol,
    Existencia,
    Fabricante,
    Lote,
    Medicamento,
    Presentacion,
    Sede,
    Usuario,
)
from app.models.seguridad import ROL_ADMINISTRADOR, ROL_OPERADOR
from app.services.autorizacion import Actor
from app.services.reloj import Reloj, reloj_bd

RAIZ = Path(__file__).resolve().parent.parent
# Zona horaria usada SOLO en pruebas (PN-06.P1 sigue pendiente). Se usa una zona
# distinta de UTC para ejercitar la conversión.
ZONA_PRUEBAS = "America/Bogota"


def _a_sqlalchemy(uri: str) -> str:
    return uri.replace("postgresql://", "postgresql+psycopg://", 1)


HOSTS_LOCALES = {"localhost", "127.0.0.1", "::1"}


def validar_url_de_pruebas(url: str) -> str:
    """Impide que la suite (que borra el esquema) apunte a una base que no sea
    exclusivamente de pruebas."""
    destino = make_url(url)
    if not destino.drivername.startswith("postgresql"):
        raise pytest.UsageError("TEST_DATABASE_URL debe apuntar a PostgreSQL.")
    if not (destino.database or "").endswith("_test"):
        raise pytest.UsageError(
            f"TEST_DATABASE_URL debe usar una base cuyo nombre termine en '_test' "
            f"(recibido: {destino.database!r}). Su esquema se BORRA durante las pruebas."
        )
    if destino.host not in HOSTS_LOCALES:
        raise pytest.UsageError(
            f"TEST_DATABASE_URL debe apuntar a un servidor local (recibido: {destino.host!r})."
        )
    return url


def resolver_url_de_pruebas(entorno: Mapping[str, str]) -> str | None:
    """Decide la base de pruebas SIN conectarse a nada. Devuelve la URL externa
    validada, o None para usar el PostgreSQL embebido (solo fuera de CI)."""
    externa = entorno.get("TEST_DATABASE_URL")
    if externa:
        return validar_url_de_pruebas(externa)
    if entorno.get("CI", "").lower() == "true":
        raise pytest.UsageError("En CI se requiere TEST_DATABASE_URL (servicio PostgreSQL del workflow).")
    return None


@pytest.fixture(scope="session")
def database_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    externa = resolver_url_de_pruebas(os.environ)
    if externa:
        yield externa
        return
    pgserver = pytest.importorskip("pgserver", reason="Sin TEST_DATABASE_URL ni pgserver.")
    servidor = pgserver.get_server(tmp_path_factory.mktemp("pgdata"), cleanup_mode="stop")
    uri = servidor.get_uri()
    with psycopg.connect(uri, autocommit=True) as conexion:
        conexion.execute("DROP DATABASE IF EXISTS stockalert_test")
        conexion.execute("CREATE DATABASE stockalert_test")
    base, _, _ = uri.rpartition("/")
    yield _a_sqlalchemy(f"{base}/stockalert_test")
    servidor.cleanup()


def alembic_config(url: str) -> Config:
    config = Config(str(RAIZ / "alembic.ini"))
    config.set_main_option("script_location", str(RAIZ / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    config.attributes["configurar_logs"] = False
    return config


@pytest.fixture(scope="session")
def settings(database_url: str) -> Settings:
    return Settings(
        database_url=database_url,
        chain_timezone=ZONA_PRUEBAS,
        environment="test",
        lock_timeout_ms=10_000,
    )


@pytest.fixture(scope="session")
def engine(settings: Settings) -> Iterator[Engine]:
    config = alembic_config(settings.database_url)
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    motor = crear_engine(settings)
    yield motor
    motor.dispose()


@pytest.fixture(scope="session")
def factory(engine: Engine) -> sessionmaker[Session]:
    return crear_session_factory(engine)


TABLAS_CATALOGO_FIJO = {"tipo_movimiento", "motivo_ajuste", "alembic_version"}


@pytest.fixture(autouse=True)
def _limpiar(request: pytest.FixtureRequest) -> Iterator[None]:
    yield
    if "engine" not in request.fixturenames:
        return
    motor: Engine = request.getfixturevalue("engine")
    with motor.begin() as conexion:
        tablas = conexion.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ).scalars()
        borrar = [t for t in tablas if t not in TABLAS_CATALOGO_FIJO]
        conexion.execute(text(f"TRUNCATE {', '.join(borrar)} RESTART IDENTITY CASCADE"))


@pytest.fixture
def client(settings: Settings, engine: Engine) -> Iterator[TestClient]:
    app = create_app(settings)
    with TestClient(app) as cliente:
        yield cliente
    app.state.engine.dispose()


# ---------------------------------------------------------------- datos base


@dataclass
class Datos:
    centro: int
    norte: int
    sur: int
    admin: Actor
    op_centro: Actor
    op_norte: Actor
    op_sur: Actor
    fab_alfa: int
    fab_beta: int
    acetaminofen: int  # presentación operable
    ibuprofeno: int  # presentación operable
    clonazepam: int  # presentación de control especial (PN-09)


def _actor(session: Session, uid: str, rol: str, sede_id: int | None) -> Actor:
    usuario = Usuario(uid_externo=uid, nombre_visible=f"Usuario {uid}")
    session.add(usuario)
    session.flush()
    session.add(AsignacionRol(usuario_id=usuario.id, rol=rol, sede_id=sede_id))
    return Actor(usuario_id=usuario.id, uid=uid, rol=rol, sede_id=sede_id)


@pytest.fixture
def datos(factory: sessionmaker[Session]) -> Datos:
    with factory() as session, session.begin():
        sedes = [Sede(codigo=c, nombre=f"Droguería {n}") for c, n in
                 [("CENTRO", "Centro"), ("NORTE", "Norte"), ("SUR", "Sur")]]
        session.add_all(sedes)
        session.flush()
        centro, norte, sur = (s.id for s in sedes)
        admin = _actor(session, "t-admin", ROL_ADMINISTRADOR, None)
        op_centro = _actor(session, "t-op-centro", ROL_OPERADOR, centro)
        op_norte = _actor(session, "t-op-norte", ROL_OPERADOR, norte)
        op_sur = _actor(session, "t-op-sur", ROL_OPERADOR, sur)
        alfa, beta = Fabricante(nombre="Fabricante Prueba Alfa"), Fabricante(nombre="Fabricante Prueba Beta")
        session.add_all([alfa, beta])
        presentaciones = {}
        for clave, nombre, especial in [("ACE", "Acetaminofén", False), ("IBU", "Ibuprofeno", False),
                                        ("CLZ", "Clonazepam", True)]:
            medicamento = Medicamento(nombre=nombre, principio_activo=nombre)
            session.add(medicamento)
            session.flush()
            presentacion = Presentacion(medicamento_id=medicamento.id, descripcion=f"{nombre} tableta x 10",
                                        forma_farmaceutica="Tableta", concentracion="1 mg", unidad="caja",
                                        control_especial=especial)
            session.add(presentacion)
            session.flush()
            presentaciones[clave] = presentacion.id
        session.flush()
        return Datos(centro=centro, norte=norte, sur=sur, admin=admin, op_centro=op_centro,
                     op_norte=op_norte, op_sur=op_sur, fab_alfa=alfa.id, fab_beta=beta.id,
                     acetaminofen=presentaciones["ACE"], ibuprofeno=presentaciones["IBU"],
                     clonazepam=presentaciones["CLZ"])


@pytest.fixture
def reloj(factory: sessionmaker[Session], settings: Settings) -> Reloj:
    with factory() as session:
        return reloj_bd(session, settings.chain_timezone)


def crear_existencia(
    factory: sessionmaker[Session],
    *,
    sede_id: int,
    presentacion_id: int,
    fabricante_id: int,
    numero: str,
    vence: date,
    fisica: int,
    bloqueada: bool = False,
) -> tuple[int, int]:
    """Inserta directamente un lote y su existencia (preparación de escenarios,
    p. ej. lotes ya vencidos). Devuelve (lote_id, existencia_id)."""
    with factory() as session, session.begin():
        lote = session.query(Lote).filter_by(presentacion_id=presentacion_id, fabricante_id=fabricante_id,
                                             numero=numero).one_or_none()
        if lote is None:
            lote = Lote(presentacion_id=presentacion_id, fabricante_id=fabricante_id, numero=numero,
                        fecha_vencimiento=vence)
            session.add(lote)
            session.flush()
        existencia = Existencia(sede_id=sede_id, lote_id=lote.id, cantidad_fisica=fisica, bloqueada=bloqueada)
        session.add(existencia)
        session.flush()
        return lote.id, existencia.id


def leer_existencia(factory: sessionmaker[Session], existencia_id: int) -> Existencia:
    with factory() as session:
        return session.get_one(Existencia, existencia_id)


def dias(reloj: Reloj, n: int) -> date:
    return reloj.hoy + timedelta(days=n)


def cabeceras(actor: Actor, clave: str | None = None) -> dict[str, str]:
    h = {"X-Usuario-Uid": actor.uid}
    if clave:
        h["Idempotency-Key"] = clave
    return h
