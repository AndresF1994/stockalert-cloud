"""Acceso a reservas respetando el orden de bloqueo de PT-02."""

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Reserva, ReservaAsignacion
from app.models.reservas import ESTADO_ACTIVA


def asignaciones_de(session: Session, reserva_ids: Iterable[int]) -> dict[int, list[ReservaAsignacion]]:
    """Lectura SIN bloqueo: las asignaciones no cambian tras crear la reserva,
    así que pueden leerse antes de bloquear las existencias."""
    resultado: dict[int, list[ReservaAsignacion]] = {}
    filas = session.execute(
        select(ReservaAsignacion)
        .where(ReservaAsignacion.reserva_id.in_(list(reserva_ids)))
        .order_by(ReservaAsignacion.reserva_id, ReservaAsignacion.existencia_id)
    ).scalars()
    for asignacion in filas:
        resultado.setdefault(asignacion.reserva_id, []).append(asignacion)
    return resultado


def ids_reservas_activas_en(session: Session, existencia_id: int) -> list[int]:
    return list(
        session.execute(
            select(Reserva.id)
            .join(ReservaAsignacion, ReservaAsignacion.reserva_id == Reserva.id)
            .where(
                ReservaAsignacion.existencia_id == existencia_id,
                Reserva.estado == ESTADO_ACTIVA,
            )
            .order_by(Reserva.id)
        ).scalars()
    )


def bloquear_reservas(session: Session, ids: Iterable[int]) -> dict[int, Reserva]:
    """SELECT ... FOR UPDATE ordenado por id (siempre DESPUÉS de las existencias)."""
    ids = sorted(set(ids))
    if not ids:
        return {}
    filas = (
        session.execute(
            select(Reserva)
            .where(Reserva.id.in_(ids))
            .order_by(Reserva.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    return {r.id: r for r in filas}
