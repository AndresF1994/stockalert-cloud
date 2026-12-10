"""Registro de auditoría (RF9) y de eventos en el outbox (Transactional Outbox).

Fase 3, C7: la misma tabla inmutable `operacion_auditoria` registra los eventos
de seguridad (sesiones, rechazos de autenticación, CSRF y autorización). El
detalle nunca puede contener tokens, cookies, secretos CSRF, contraseñas ni
secretos TOTP: `auditar` rechaza esas claves (fallo cerrado).
"""

import logging
import re
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.models import OperacionAuditoria, OutboxEvento
from app.models.soporte import RESULTADO_EXITO, RESULTADO_RECHAZO
from app.services.autorizacion import Actor

log = logging.getLogger(__name__)

# Claves de `detalle` prohibidas (subcadena, sin distinguir mayúsculas).
_CLAVE_SENSIBLE = re.compile(r"token|cookie|csrf|secret|password|contrase|clave_totp|totp_secret|authorization",
                             re.IGNORECASE)


class DetalleSensible(ValueError):
    """Error de programación: se intentó auditar un dato sensible."""


def _exigir_sin_secretos(valor: Any) -> None:
    if isinstance(valor, dict):
        for clave, contenido in valor.items():
            if _CLAVE_SENSIBLE.search(str(clave)):
                raise DetalleSensible(f"Clave no admitida en el detalle de auditoría: {clave}")
            _exigir_sin_secretos(contenido)
    elif isinstance(valor, (list, tuple)):
        for contenido in valor:
            _exigir_sin_secretos(contenido)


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
    usuario_id: int | None = None,
) -> None:
    """Registra la operación en la transacción del llamador: si la auditoría
    falla, la operación tampoco se confirma."""
    _exigir_sin_secretos(detalle or {})
    session.add(
        OperacionAuditoria(
            usuario_id=actor.usuario_id if actor else usuario_id,
            sede_id=sede_id,
            operacion=operacion,
            entidad=entidad,
            entidad_id=None if entidad_id is None else str(entidad_id),
            resultado=resultado,
            detalle=detalle or {},
        )
    )


def auditar_rechazo(factory: sessionmaker[Session], **campos: Any) -> None:
    """Rechazo de seguridad en una transacción PROPIA: la operación rechazada ya
    se revirtió. Si la auditoría falla, se registra en el log (sin detalles) y
    se responde igualmente el rechazo original: un fallo de auditoría nunca
    convierte un rechazo en un acceso."""
    auditar_aparte(factory, resultado=RESULTADO_RECHAZO, **campos)


def auditar_aparte(factory: sessionmaker[Session], **campos: Any) -> None:
    """Evento en una transacción propia (p. ej. tras una llamada externa a
    Identity Platform que no puede formar parte de la transacción)."""
    try:
        with factory() as session, session.begin():
            auditar(session, **campos)
    except DetalleSensible:
        raise
    except Exception as error:  # noqa: BLE001
        log.error("No se pudo registrar la auditoría de %s (%s)", campos.get("operacion"), type(error).__name__)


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
