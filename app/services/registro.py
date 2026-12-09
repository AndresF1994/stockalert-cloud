"""Registro de auditoría (RF9) y de eventos en el outbox (Transactional Outbox)."""

from typing import Any

from sqlalchemy.orm import Session

from app.models import OperacionAuditoria, OutboxEvento
from app.models.soporte import RESULTADO_EXITO
from app.services.autorizacion import Actor


def auditar(
    session: Session,
    *,
    actor: Actor | None,
    operacion: str,
    entidad: str,
    entidad_id: Any = None,
    sede_id: int | None = None,
    resultado: str = RESULTADO_EXITO,
    detalle: dict[str, Any] | None = None,
) -> None:
    session.add(
        OperacionAuditoria(
            usuario_id=actor.usuario_id if actor else None,
            sede_id=sede_id,
            operacion=operacion,
            entidad=entidad,
            entidad_id=None if entidad_id is None else str(entidad_id),
            resultado=resultado,
            detalle=detalle or {},
        )
    )


def registrar_evento(
    session: Session,
    *,
    tipo_evento: str,
    agregado: str,
    agregado_id: Any,
    payload: dict[str, Any],
) -> None:
    """El evento se inserta en la MISMA transacción que el cambio de negocio:
    existe si y solo si la transacción se confirma."""
    session.add(
        OutboxEvento(
            tipo_evento=tipo_evento,
            agregado=agregado,
            agregado_id=str(agregado_id),
            payload=payload,
        )
    )
