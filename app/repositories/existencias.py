"""Acceso a existencias con bloqueo de filas en orden determinista (PT-02).

Orden global de bloqueo: primero EXISTENCIAS (por id ascendente) y después
RESERVAS (por id ascendente). Toda operación que modifique inventario debe
respetarlo para evitar interbloqueos.
"""

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Existencia, Lote, Presentacion


def asegurar_existencias(session: Session, sede_id: int, lote_ids: Iterable[int]) -> dict[int, int]:
    """Crea (si faltan) las existencias (sede, lote) y devuelve {lote_id: existencia_id}."""
    lote_ids = sorted(set(lote_ids))
    for lote_id in lote_ids:
        session.execute(
            insert(Existencia)
            .values(sede_id=sede_id, lote_id=lote_id)
            .on_conflict_do_nothing(index_elements=["sede_id", "lote_id"])
        )
    filas = session.execute(
        select(Existencia.lote_id, Existencia.id).where(
            Existencia.sede_id == sede_id, Existencia.lote_id.in_(lote_ids)
        )
    ).all()
    return {lote_id: existencia_id for lote_id, existencia_id in filas}


def bloquear_existencias(session: Session, ids: Iterable[int]) -> dict[int, Existencia]:
    """SELECT ... FOR UPDATE ordenado por id. Devuelve valores actualizados."""
    ids = sorted(set(ids))
    if not ids:
        return {}
    filas = (
        session.execute(
            select(Existencia)
            .where(Existencia.id.in_(ids))
            .order_by(Existencia.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    return {e.id: e for e in filas}


def ids_existencias_de_lotes(session: Session, sede_id: int, lote_ids: Iterable[int]) -> dict[int, int]:
    filas = session.execute(
        select(Existencia.lote_id, Existencia.id).where(
            Existencia.sede_id == sede_id, Existencia.lote_id.in_(list(lote_ids))
        )
    ).all()
    return {lote_id: existencia_id for lote_id, existencia_id in filas}


def lotes_y_presentaciones(session: Session, lote_ids: Iterable[int]) -> dict[int, tuple[Lote, Presentacion]]:
    filas = session.execute(
        select(Lote, Presentacion)
        .join(Presentacion, Presentacion.id == Lote.presentacion_id)
        .where(Lote.id.in_(list(lote_ids)))
    ).all()
    return {lote.id: (lote, presentacion) for lote, presentacion in filas}
