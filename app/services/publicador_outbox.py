"""Fase 4, F4-2: núcleo del publicador del Transactional Outbox.

Garantías y límites:
- Entrega **al menos una vez**. Un evento solo se marca publicado DESPUÉS de que
  el adaptador confirme la publicación, en la misma transacción que lo
  reclamó. Si el proceso falla entre publicar y confirmar, el evento sigue
  pendiente y se publica de nuevo (duplicado): el consumidor debe ser
  idempotente (F4-3). Ningún evento se descarta: no hay límite de intentos.
- Concurrencia: cada ejecución reclama un lote con `FOR UPDATE SKIP LOCKED`;
  varias instancias no publican el mismo evento a la vez.
- Orden: se intenta por `creado_en`, pero **no hay orden global garantizado**
  (instancias concurrentes, reintentos y el transporte pueden alterarlo).
- Fallos: se incrementa `intentos`, se guarda solo el tipo de error (nunca su
  mensaje) y se aplaza con espera exponencial acotada. El resto del lote sigue.
- Sin transporte concreto: el adaptador se inyecta (Pub/Sub cuando se decida
  PT-03). Este módulo no crea clientes de GCP.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NamedTuple, Protocol

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.models import OutboxEvento

registro = logging.getLogger("stockalert.outbox")

LOTE_POR_DEFECTO = 50
ESPERA_BASE_SEGUNDOS = 30
ESPERA_MAXIMA_SEGUNDOS = 3600
INTENTOS_AVISO = 5  # a partir de aquí, cada fallo se registra como error


@dataclass(frozen=True)
class MensajeEvento:
    """Contenido que se publica. `id` es la clave de desduplicación del consumidor."""

    id: str
    tipo_evento: str
    agregado: str
    agregado_id: str
    payload: dict[str, Any]
    creado_en: datetime

    def como_dict(self) -> dict[str, Any]:
        return {"id": self.id, "tipo_evento": self.tipo_evento, "agregado": self.agregado,
                "agregado_id": self.agregado_id, "payload": self.payload, "creado_en": self.creado_en.isoformat()}


class PublicadorEventos(Protocol):
    def publicar(self, mensaje: MensajeEvento) -> None:
        """Devuelve solo cuando el transporte confirmó; si no, lanza una excepción."""
        ...


class ResultadoPublicacion(NamedTuple):
    publicados: int
    fallidos: int


def espera_segundos(intentos: int) -> int:
    """Espera tras el intento fallido número `intentos` (1, 2, …)."""
    return min(ESPERA_BASE_SEGUNDOS * 2 ** min(max(intentos - 1, 0), 20), ESPERA_MAXIMA_SEGUNDOS)


def _mensaje(evento: OutboxEvento) -> MensajeEvento:
    return MensajeEvento(id=str(evento.id), tipo_evento=evento.tipo_evento, agregado=evento.agregado,
                         agregado_id=evento.agregado_id, payload=dict(evento.payload), creado_en=evento.creado_en)


def _reclamar(session: Session, lote: int) -> list[OutboxEvento]:
    return list(session.scalars(
        select(OutboxEvento)
        .where(OutboxEvento.publicado_en.is_(None),
               or_(OutboxEvento.siguiente_intento_en.is_(None),
                   OutboxEvento.siguiente_intento_en <= func.clock_timestamp()))
        .order_by(OutboxEvento.creado_en, OutboxEvento.id)
        .limit(lote)
        .with_for_update(skip_locked=True)
    ))


def publicar_pendientes(
    factory: sessionmaker[Session], publicador: PublicadorEventos, *, lote: int = LOTE_POR_DEFECTO
) -> ResultadoPublicacion:
    """Publica un lote de eventos pendientes. Llamar repetidamente (la forma de
    hacerlo, programada o continua, depende de PT-03)."""
    if lote < 1:
        raise ValueError("El lote debe ser positivo.")
    publicados = fallidos = 0
    with factory() as session, session.begin():
        for evento in _reclamar(session, lote):
            try:
                publicador.publicar(_mensaje(evento))
            except Exception as error:  # noqa: BLE001 - cualquier fallo deja el evento pendiente
                fallidos += 1
                evento.intentos += 1
                evento.ultimo_error = type(error).__name__[:120]
                evento.siguiente_intento_en = func.clock_timestamp() + text(
                    f"interval '{espera_segundos(evento.intentos)} seconds'")
                nivel = logging.ERROR if evento.intentos >= INTENTOS_AVISO else logging.WARNING
                registro.log(nivel, "Fallo al publicar el evento %s (%s), intento %d: %s", evento.id,
                             evento.tipo_evento, evento.intentos, type(error).__name__)
            else:
                publicados += 1
                evento.publicado_en = func.clock_timestamp()
                evento.ultimo_error = None
                evento.siguiente_intento_en = None
        session.flush()
    return ResultadoPublicacion(publicados, fallidos)


def pendientes(session: Session) -> dict[str, Any]:
    """Métrica operativa: eventos sin publicar y el más antiguo (para alertas de
    monitorización; ningún evento se pierde, pero uno atascado debe verse)."""
    fila = session.execute(select(func.count(), func.min(OutboxEvento.creado_en), func.max(OutboxEvento.intentos))
                           .where(OutboxEvento.publicado_en.is_(None))).one()
    return {"pendientes": fila[0], "mas_antiguo": fila[1], "max_intentos": fila[2] or 0}
