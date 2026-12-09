"""Idempotencia de operaciones que modifican existencias (R9).

Funcionamiento (dentro de la transacción de la operación):
1. Se inserta (usuario, operación, clave) con ON CONFLICT DO NOTHING. Si otra
   transacción usa la misma clave a la vez, PostgreSQL hace esperar a la segunda
   hasta que la primera termine (índice único).
2. Si la clave ya existía: misma petición -> se devuelve la respuesta guardada;
   petición distinta -> error 422.
3. Si es nueva: se ejecuta la operación y se guarda su respuesta.
"""

import hashlib
import json
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Idempotencia
from app.services.autorizacion import Actor
from app.services.errores import Conflicto, ErrorDominio, IdempotenciaInvalida

Respuesta = tuple[int, dict[str, Any]]


def _hash(payload: dict[str, Any]) -> str:
    canonico = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(canonico.encode("utf-8")).hexdigest()


def ejecutar_idempotente(
    session: Session,
    *,
    actor: Actor,
    operacion: str,
    clave: str | None,
    payload: dict[str, Any],
    ejecutar: Callable[[], Respuesta],
) -> tuple[Respuesta, bool]:
    """Devuelve ((código HTTP, cuerpo), repetida)."""
    if clave is None or not (8 <= len(clave) <= 100):
        raise IdempotenciaInvalida(
            "La cabecera Idempotency-Key es obligatoria (entre 8 y 100 caracteres)."
        )
    huella = _hash(payload)
    insertada = session.execute(
        insert(Idempotencia)
        .values(
            usuario_id=actor.usuario_id,
            operacion=operacion,
            clave=clave,
            hash_peticion=huella,
        )
        .on_conflict_do_nothing()
        .returning(Idempotencia.clave)
    ).first()

    if insertada is None:
        previa = session.execute(
            select(Idempotencia)
            .where(
                Idempotencia.usuario_id == actor.usuario_id,
                Idempotencia.operacion == operacion,
                Idempotencia.clave == clave,
            )
            .execution_options(populate_existing=True)
        ).scalar_one()
        if previa.hash_peticion != huella:
            raise IdempotenciaInvalida(
                "La clave de idempotencia ya se usó con una petición distinta."
            )
        if previa.codigo_http is None:
            raise Conflicto("La operación con esta clave sigue en proceso; reintente.")
        return (previa.codigo_http, previa.respuesta or {}), True

    try:
        codigo, cuerpo = ejecutar()
    except ErrorDominio as error:
        if error.confirmar_cambios:
            # El rechazo deja efectos persistidos: se guarda también su respuesta
            # para que un reintento con la misma clave obtenga el mismo resultado.
            _guardar(session, actor, operacion, clave, huella, error.status_code, error.a_dict())
        raise
    _guardar(session, actor, operacion, clave, huella, codigo, cuerpo)
    return (codigo, cuerpo), False


def _guardar(
    session: Session,
    actor: Actor,
    operacion: str,
    clave: str,
    huella: str,
    codigo: int,
    cuerpo: dict[str, Any],
) -> None:
    sentencia = insert(Idempotencia).values(
        usuario_id=actor.usuario_id,
        operacion=operacion,
        clave=clave,
        hash_peticion=huella,
        codigo_http=codigo,
        respuesta=cuerpo,
    )
    session.execute(
        sentencia.on_conflict_do_update(
            index_elements=["usuario_id", "operacion", "clave"],
            set_={"codigo_http": codigo, "respuesta": cuerpo},
        )
    )
