"""Ejecución MANUAL y controlada de la expiración de reservas (PN-01.C).

Uso:
    python -m scripts.expirar_reservas               # solo informa (no modifica nada)
    python -m scripts.expirar_reservas --confirmar   # expira hasta --limite reservas

- Reutiliza el servicio `expirar_reservas_vencidas`: una transacción por
  reserva, orden de bloqueo de PT-02, reloj de PostgreSQL, historial, auditoría
  y evento en el outbox. Es idempotente: repetirlo no vuelve a expirar nada.
- Usa la configuración existente (DATABASE_URL, CHAIN_TIMEZONE, LOCK_TIMEOUT_MS,
  REINTENTOS_INTERBLOQUEO); no contiene credenciales.
- La programación periódica (Cloud Scheduler) sigue PENDIENTE (PN-01.C.P1): este
  comando no asume ninguna periodicidad. Mientras no exista, una reserva vencida
  sigue ACTIVA hasta que se ejecute este comando o una transición autorizada la
  expire.
"""

import argparse
import logging
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from app.core.config import Settings, get_settings
from app.db.session import crear_engine, crear_session_factory
from app.models import Reserva
from app.models.reservas import ESTADO_ACTIVA
from app.services.reservas import expirar_reservas_vencidas


@dataclass(frozen=True)
class Resultado:
    pendientes_antes: int
    expiradas: int
    pendientes_despues: int


def _pendientes(factory) -> int:
    with factory() as session:
        return session.execute(
            select(func.count()).select_from(Reserva)
            .where(Reserva.estado == ESTADO_ACTIVA, Reserva.expira_en <= func.now())
        ).scalar_one()


def ejecutar(settings: Settings, *, confirmar: bool, limite: int = 100) -> Resultado:
    """Sin `confirmar` solo cuenta las reservas vencidas aún ACTIVAS (lectura)."""
    engine = crear_engine(settings)
    try:
        factory = crear_session_factory(engine)
        antes = _pendientes(factory)
        expiradas = 0
        if confirmar and antes:
            expiradas = expirar_reservas_vencidas(
                factory, settings.chain_timezone, limite=limite, reintentos=settings.reintentos_interbloqueo
            )
        return Resultado(antes, expiradas, _pendientes(factory) if confirmar else antes)
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Expira las reservas vencidas que siguen ACTIVAS (PN-01.C).")
    parser.add_argument("--confirmar", action="store_true",
                        help="Aplica la expiración. Sin esta opción solo se informa.")
    parser.add_argument("--limite", type=int, default=100, help="Máximo de reservas por ejecución (1-1000).")
    args = parser.parse_args(argv)
    if not 1 <= args.limite <= 1000:
        parser.error("--limite debe estar entre 1 y 1000.")

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    destino = make_url(settings.database_url)
    print(f"Base de datos: {destino.host}:{destino.port}/{destino.database}")  # sin usuario ni clave
    resultado = ejecutar(settings, confirmar=args.confirmar, limite=args.limite)
    if not args.confirmar:
        print(f"Reservas vencidas aún ACTIVAS: {resultado.pendientes_antes}. "
              "No se modificó nada (use --confirmar para expirarlas).")
        return
    print(f"Reservas expiradas: {resultado.expiradas}. Vencidas aún ACTIVAS: {resultado.pendientes_despues} "
          "(ocupadas por otra operación o por encima del límite; se procesan en la siguiente ejecución).")


if __name__ == "__main__":
    main()
