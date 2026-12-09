"""Motor y fábrica de sesiones de SQLAlchemy."""

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings


def crear_engine(settings: Settings) -> Engine:
    # PT-02: READ COMMITTED (valor por defecto de PostgreSQL) y lock_timeout por
    # conexión. Las columnas son timestamptz: los instantes se convierten a la zona
    # de la cadena en Python (app/services/reloj.py), sin depender de la sesión.
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        connect_args={"options": f"-c lock_timeout={settings.lock_timeout_ms}"},
    )


def crear_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
