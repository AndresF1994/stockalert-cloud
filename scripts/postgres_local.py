"""PostgreSQL local embebido (pgserver) para desarrollo sin Docker.

Uso:
    python -m scripts.postgres_local start   # inicia y muestra DATABASE_URL
    python -m scripts.postgres_local stop

Los datos quedan en .pgdata/ (ignorado por Git). Solo para desarrollo local.
"""

import sys
from pathlib import Path

import psycopg

DIRECTORIO = Path(__file__).resolve().parent.parent / ".pgdata"
BASE_DATOS = "stockalert"


def _servidor():
    try:
        import pgserver
    except ImportError as exc:  # pragma: no cover
        raise SystemExit("Instale las dependencias de desarrollo: requirements-dev.txt") from exc
    return pgserver.get_server(DIRECTORIO, cleanup_mode=None)


def iniciar() -> str:
    servidor = _servidor()
    uri = servidor.get_uri()
    with psycopg.connect(uri, autocommit=True) as conexion:
        existe = conexion.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (BASE_DATOS,)
        ).fetchone()
        if not existe:
            conexion.execute(f'CREATE DATABASE "{BASE_DATOS}"')
    base, _, _ = uri.rpartition("/")
    return f"{base.replace('postgresql://', 'postgresql+psycopg://', 1)}/{BASE_DATOS}"


def detener() -> None:
    _servidor().cleanup()


if __name__ == "__main__":
    accion = sys.argv[1] if len(sys.argv) > 1 else "start"
    if accion == "start":
        print(f"DATABASE_URL={iniciar()}")
    elif accion == "stop":
        detener()
        print("PostgreSQL local detenido.")
    else:
        raise SystemExit("Uso: python -m scripts.postgres_local [start|stop]")
