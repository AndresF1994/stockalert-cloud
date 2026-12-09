"""Ejecución de unidades de trabajo transaccionales (PT-02)."""

import logging
from collections.abc import Callable
from typing import TypeVar

from psycopg import errors as pg_errors
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.services.errores import Conflicto, ErrorDominio, RecursoOcupado

T = TypeVar("T")
log = logging.getLogger(__name__)


def ejecutar_transaccion(
    session_factory: sessionmaker[Session],
    operacion: Callable[[Session], T],
    *,
    reintentos_interbloqueo: int = 1,
) -> T:
    """Ejecuta `operacion` en una transacción propia y la confirma.

    - Error de dominio: se revierte, salvo que el error pida confirmar los
      cambios (`confirmar_cambios`), en cuyo caso se confirma ANTES de propagar
      el error. Así una expiración detectada durante otra operación no se pierde.
    - Interbloqueo (40P01) o fallo de serialización: se reintenta de forma acotada.
    - lock_timeout: se responde como recurso ocupado (409), sin reintentar.
    - Violación de restricción: se traduce a conflicto (última barrera en BD).
    """
    intento = 0
    while True:
        session = session_factory()
        try:
            resultado = operacion(session)
            session.commit()
            return resultado
        except ErrorDominio as error:
            if error.confirmar_cambios:
                session.commit()
            else:
                session.rollback()
            raise
        except IntegrityError as error:
            session.rollback()
            restriccion = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
            raise Conflicto(
                "La operación viola una restricción de integridad.",
                detalle={"restriccion": restriccion},
            ) from error
        except DBAPIError as error:
            session.rollback()
            origen = error.orig
            if isinstance(
                origen, (pg_errors.DeadlockDetected, pg_errors.SerializationFailure)
            ) and intento < reintentos_interbloqueo:
                intento += 1
                log.warning("Interbloqueo detectado; reintento %s", intento)
                continue
            if isinstance(origen, pg_errors.LockNotAvailable):
                raise RecursoOcupado(
                    "El inventario está siendo modificado por otra operación; reintente."
                ) from error
            if isinstance(origen, pg_errors.DeadlockDetected):
                raise RecursoOcupado(
                    "Conflicto de concurrencia persistente; reintente."
                ) from error
            raise
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
