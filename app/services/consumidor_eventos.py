"""Fase 4, F4-3: consumidor idempotente de eventos, independiente del transporte.

- Recibe el mensaje que produce el publicador (F4-2) y reevalúa las alertas de
  stock mínimo de los pares (sede, presentación) afectados (F4-1).
- **Idempotente:** el `id` del evento se registra en `evento_procesado` en la
  MISMA transacción que el efecto. Un duplicado o un reintento tras una
  confirmación no repite nada; un fallo deshace también el registro, de modo
  que el reintento vuelve a procesarlo. Dos copias simultáneas se serializan
  por la clave primaria.
- Errores:
  - `EventoInvalido`: el mensaje nunca podrá procesarse (permanente). El
    transporte no debe reintentarlo; debe enviarlo a revisión (p. ej. un tema
    de mensajes fallidos de Pub/Sub, pendiente de PT-03).
  - Cualquier otra excepción es transitoria: el transporte reintenta.
- Los tipos de evento sin efecto en alertas se registran como `IGNORADO`.
- No hay endpoint HTTP ni validación de identidad del remitente: la
  integración con Pub/Sub (push con OIDC o pull) depende de PT-03 y su
  seguridad deberá validarse en GCP real.
"""

import json
import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.models import EventoProcesado, Lote
from app.services.alertas import EvaluacionStock, evaluar_stock_minimo
from app.services.reloj import reloj_bd

registro = logging.getLogger("stockalert.consumidor")

PROCESADO = "PROCESADO"
IGNORADO = "IGNORADO"
DUPLICADO = "DUPLICADO"

EVENTOS_DE_RESERVA = {"RESERVA_ACTIVA", "RESERVA_CANCELADA", "RESERVA_EXPIRADA", "RESERVA_COMPLETADA"}
EVENTOS_DE_LOTE = {"LOTE_BLOQUEADO", "LOTE_DESBLOQUEADO"}
EVENTOS_ADMITIDOS = {"INVENTARIO_ACTUALIZADO", *EVENTOS_DE_RESERVA, *EVENTOS_DE_LOTE}


class EventoInvalido(ValueError):
    """Mensaje mal formado o incoherente: no se reintenta."""


@dataclass(frozen=True)
class ResultadoConsumo:
    evento_id: str
    resultado: str  # PROCESADO | IGNORADO | DUPLICADO
    evaluaciones: tuple[EvaluacionStock, ...] = ()


def decodificar(datos: bytes) -> dict[str, Any]:
    """Cuerpo de un mensaje de transporte (JSON de `MensajeEvento.como_dict`)."""
    try:
        mensaje = json.loads(datos)
    except (ValueError, UnicodeDecodeError):
        raise EventoInvalido("El mensaje no es JSON válido.") from None
    if not isinstance(mensaje, dict):
        raise EventoInvalido("El mensaje debe ser un objeto JSON.")
    return mensaje


def _entero(valor: Any, campo: str) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int) or valor < 1:
        raise EventoInvalido(f"Campo '{campo}' no válido.")
    return valor


def _pares(session: Session, tipo: str, agregado_id: str, payload: dict[str, Any]) -> set[tuple[int, int]]:
    if tipo == "INVENTARIO_ACTUALIZADO":
        try:
            sede = _entero(int(agregado_id), "agregado_id")
        except ValueError:
            raise EventoInvalido("Campo 'agregado_id' no válido.") from None
        presentaciones = payload.get("presentaciones")
        if not isinstance(presentaciones, list):
            raise EventoInvalido("Campo 'presentaciones' no válido.")
        return {(sede, _entero(p, "presentaciones")) for p in presentaciones}
    if tipo in EVENTOS_DE_RESERVA:
        return {(_entero(payload.get("sede_recogida_id"), "sede_recogida_id"),
                 _entero(payload.get("presentacion_id"), "presentacion_id"))}
    sede = _entero(payload.get("sede_id"), "sede_id")
    lote_id = _entero(payload.get("lote_id"), "lote_id")
    presentacion = session.scalar(select(Lote.presentacion_id).where(Lote.id == lote_id))
    if presentacion is None:
        raise EventoInvalido("El lote del evento no existe.")
    return {(sede, presentacion)}


def _validar(mensaje: dict[str, Any]) -> tuple[uuid.UUID, str, str, dict[str, Any]]:
    try:
        evento_id = uuid.UUID(str(mensaje["id"]))
    except (KeyError, ValueError):
        raise EventoInvalido("Falta el identificador del evento o no es válido.") from None
    tipo, agregado_id, payload = mensaje.get("tipo_evento"), mensaje.get("agregado_id"), mensaje.get("payload")
    if not isinstance(tipo, str) or not tipo or len(tipo) > 80:
        raise EventoInvalido("Campo 'tipo_evento' no válido.")
    if not isinstance(agregado_id, str) or not isinstance(payload, dict):
        raise EventoInvalido("Campos 'agregado_id' o 'payload' no válidos.")
    return evento_id, tipo, agregado_id, payload


def procesar_evento(factory: sessionmaker[Session], zona: str, mensaje: dict[str, Any]) -> ResultadoConsumo:
    evento_id, tipo, agregado_id, payload = _validar(mensaje)
    admitido = tipo in EVENTOS_ADMITIDOS
    with factory() as session, session.begin():
        nuevo = session.scalar(
            insert(EventoProcesado)
            .values(evento_id=evento_id, tipo_evento=tipo, resultado=PROCESADO if admitido else IGNORADO)
            .on_conflict_do_nothing(index_elements=["evento_id"])
            .returning(EventoProcesado.evento_id)
        )
        if nuevo is None:
            return ResultadoConsumo(str(evento_id), DUPLICADO)
        if not admitido:
            registro.info("Evento %s de tipo no admitido %s: ignorado.", evento_id, tipo)
            return ResultadoConsumo(str(evento_id), IGNORADO)
        reloj = reloj_bd(session, zona)
        # Orden fijo de los bloqueos de aviso para evitar interbloqueos entre consumidores.
        evaluaciones = tuple(evaluar_stock_minimo(session, reloj, sede, presentacion)
                             for sede, presentacion in sorted(_pares(session, tipo, agregado_id, payload)))
    return ResultadoConsumo(str(evento_id), PROCESADO, evaluaciones)


def procesar_lote(factory: sessionmaker[Session], zona: str,
                  mensajes: Iterable[dict[str, Any]]) -> list[ResultadoConsumo | Exception]:
    """Utilidad para un transporte por extracción: cada mensaje en su propia
    transacción; el fallo de uno no afecta a los demás."""
    resultados: list[ResultadoConsumo | Exception] = []
    for mensaje in mensajes:
        try:
            resultados.append(procesar_evento(factory, zona, mensaje))
        except Exception as error:  # noqa: BLE001 - el transporte decide si reintenta
            registro.warning("Fallo al procesar un evento: %s", type(error).__name__)
            resultados.append(error)
    return resultados
