"""Reservas entre sedes (fase 2): API HTTP sobre los servicios de app/services/reservas.py.

- Escrituras: una transacción propia con idempotencia (`escribir_idempotente`),
  el orden de bloqueo de PT-02 y la expiración confirmada de PN-01.C.
- Consultas (D1, D4, D5): solo lectura; nunca expiran ni liberan existencias.
"""

from typing import Any, Literal

from fastapi import APIRouter, Path, Query, status
from sqlalchemy.orm import Session

from app.api.deps import ActorDep, FactoryDep, IdempotencyKey, RelojDep, SessionDep, SettingsDep, escribir_idempotente
from app.schemas.comun import ErrorLeer
from app.schemas.reservas import ReservaConsultaLeer, ReservaCrear, ReservaEntregadaLeer, ReservaLeer
from app.services import reservas
from app.services.reloj import Reloj

router = APIRouter(prefix="/reservas", tags=["reservas"])

_E401: dict[int | str, dict[str, Any]] = {401: {"model": ErrorLeer, "description": "Usuario no autenticado"}}
_E403: dict[int | str, dict[str, Any]] = {403: {"model": ErrorLeer, "description": "Rol o sede no autorizados"}}
_E404: dict[int | str, dict[str, Any]] = {404: {"model": ErrorLeer, "description": "Reserva inexistente"}}
_E409: dict[int | str, dict[str, Any]] = {
    409: {
        "model": ErrorLeer,
        "description": "`ESTADO_RESERVA_INVALIDO` (reserva cerrada), `RESERVA_EXPIRADA` (la expiración se "
        "registró y la operación se rechazó), `RECURSO_OCUPADO` o `CONFLICTO` (concurrencia), o la misma "
        "clave sigue en proceso.",
    }
}
_E422: dict[int | str, dict[str, Any]] = {
    422: {
        "description": "`REGLA_NEGOCIO` o `IDEMPOTENCIA_INVALIDA` (formato `ErrorLeer`), o validación de la "
        "petición (formato estándar de FastAPI, `HTTPValidationError`).",
        "content": {"application/json": {"schema": {"anyOf": [
            {"$ref": "#/components/schemas/ErrorLeer"},
            {"$ref": "#/components/schemas/HTTPValidationError"},
        ]}}},
    }
}
_DESCRIPCION_IDEMPOTENCIA = (
    " Requiere `Idempotency-Key` (8 a 100 caracteres): repetir la petición con la misma clave devuelve la "
    "respuesta registrada (cabecera `Idempotent-Replayed: true`) sin repetir el efecto; la misma clave con "
    "otro contenido responde 422."
)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Crear una reserva entre sedes",
    description="Aparta unidades (R + q) en lotes válidos de la sede de recogida, por FEFO y sin reservas "
    "parciales. Vigencia: 24 horas. Solo un **operador** de la sede solicitante (su propia sede) puede "
    "crearla; el administrador no (D2)." + _DESCRIPCION_IDEMPOTENCIA,
    responses={201: {"model": ReservaLeer, "description": "Reserva creada"}, **_E401, **_E403,
               404: {"model": ErrorLeer, "description": "Sede o presentación inexistente"}, **_E409, **_E422},
)
def crear_reserva(datos: ReservaCrear, actor: ActorDep, settings: SettingsDep, factory: FactoryDep,
                  idempotency_key: IdempotencyKey = None):
    # La huella usa la sede solicitante efectiva: omitirla o indicar la propia
    # sede es la misma petición.
    payload = {**datos.model_dump(mode="json"), "sede_solicitante_id": datos.sede_solicitante_id or actor.sede_id}
    return escribir_idempotente(
        settings, factory, actor=actor, nombre_operacion="RESERVA_CREAR", clave=idempotency_key, payload=payload,
        operacion=lambda s, r: reservas.crear_reserva(s, actor, r, settings.reserva_vigencia_horas, datos),
        codigo_exito=status.HTTP_201_CREATED,
    )


@router.get(
    "",
    response_model=list[ReservaConsultaLeer],
    summary="Listar reservas (solo lectura)",
    description="F5-4. Permisos de D1: el administrador ve todas (o las de `sede_id`, como solicitante o de "
    "recogida); un operador solo las de su sede (si indica otra `sede_id`, 403). Orden: más recientes primero. "
    "`vencida` se calcula con el reloj de PostgreSQL y la consulta nunca modifica reservas (D4).",
    responses={**_E401, **_E403},
)
def listar(session: SessionDep, reloj: RelojDep, actor: ActorDep,
           sede_id: int | None = Query(default=None, gt=0),
           estado: Literal["ACTIVA", "COMPLETADA", "CANCELADA", "EXPIRADA"] | None = None,
           limite: int = Query(default=50, ge=1, le=200)):
    return reservas.listar_reservas(session, actor, reloj, sede_id=sede_id, estado=estado, limite=limite)


@router.get(
    "/codigo/{codigo}",
    response_model=ReservaConsultaLeer,
    summary="Buscar una reserva por su código",
    description="Localiza la reserva con el código que presenta el cliente (sin distinguir mayúsculas). "
    "Consultan el administrador y los operadores de la sede solicitante o de recogida (D1, D5). "
    "`vencida` se calcula con el reloj de PostgreSQL y no modifica la reserva (D4).",
    responses={**_E401, **_E403, **_E404},
)
def consultar_por_codigo(session: SessionDep, reloj: RelojDep, actor: ActorDep,
                         codigo: str = Path(min_length=1, max_length=20)):
    return reservas.consultar_reserva_por_codigo(session, actor, reloj, codigo)


@router.get(
    "/{reserva_id}",
    response_model=ReservaConsultaLeer,
    summary="Consultar una reserva",
    description="Consultan el administrador y los operadores de la sede solicitante o de recogida (D1). "
    "`vencida` se calcula con el reloj de PostgreSQL: una reserva puede figurar `ACTIVA` con `vencida=true` "
    "hasta que se procese su expiración. La consulta nunca cambia el estado ni libera existencias (D4).",
    responses={**_E401, **_E403, **_E404},
)
def consultar(session: SessionDep, reloj: RelojDep, actor: ActorDep, reserva_id: int = Path(gt=0)):
    return reservas.consultar_reserva(session, actor, reloj, reserva_id)


def _entregar(actor, reserva_id: int):
    def operacion(session: Session, reloj: Reloj) -> ReservaEntregadaLeer:
        # Se adapta DENTRO de la transacción: la respuesta guardada para la
        # idempotencia incluye el id de la salida original.
        reserva, movimiento_id = reservas.entregar_reserva(session, actor, reloj, reserva_id)
        return ReservaEntregadaLeer(**reserva.model_dump(), movimiento_salida_id=movimiento_id)

    return operacion


@router.post(
    "/{reserva_id}/entrega",
    status_code=status.HTTP_200_OK,
    summary="Confirmar la entrega de una reserva",
    description="Entrega total: descuenta la existencia física y libera lo reservado (F − q, R − q), registra "
    "una salida `SALIDA_RESERVA` vinculada y deja la reserva `COMPLETADA`. Solo un **operador de la sede de "
    "recogida** (D3). Si la reserva ya venció, se registra su expiración y se responde 409 "
    "`RESERVA_EXPIRADA`." + _DESCRIPCION_IDEMPOTENCIA,
    responses={200: {"model": ReservaEntregadaLeer, "description": "Reserva entregada"},
               **_E401, **_E403, **_E404, **_E409, **_E422},
)
def entregar(actor: ActorDep, settings: SettingsDep, factory: FactoryDep, reserva_id: int = Path(gt=0),
             idempotency_key: IdempotencyKey = None):
    return escribir_idempotente(
        settings, factory, actor=actor, nombre_operacion="RESERVA_ENTREGA", clave=idempotency_key,
        payload={"reserva_id": reserva_id}, operacion=_entregar(actor, reserva_id),
        codigo_exito=status.HTTP_200_OK,
    )


@router.post(
    "/{reserva_id}/cancelacion",
    status_code=status.HTTP_200_OK,
    summary="Cancelar una reserva",
    description="Libera las unidades apartadas (R − q) sin cambiar la existencia física. Solo un **operador "
    "de la sede solicitante o de recogida** (D3). Si la reserva ya venció, se registra su expiración y se "
    "responde 409 `RESERVA_EXPIRADA`." + _DESCRIPCION_IDEMPOTENCIA,
    responses={200: {"model": ReservaLeer, "description": "Reserva cancelada"},
               **_E401, **_E403, **_E404, **_E409, **_E422},
)
def cancelar(actor: ActorDep, settings: SettingsDep, factory: FactoryDep, reserva_id: int = Path(gt=0),
             idempotency_key: IdempotencyKey = None):
    return escribir_idempotente(
        settings, factory, actor=actor, nombre_operacion="RESERVA_CANCELACION", clave=idempotency_key,
        payload={"reserva_id": reserva_id},
        operacion=lambda s, r: reservas.cancelar_reserva(s, actor, r, reserva_id),
        codigo_exito=status.HTTP_200_OK,
    )
