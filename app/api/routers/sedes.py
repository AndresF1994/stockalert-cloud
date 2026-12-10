"""Sedes, inventario por sede y movimientos."""

from fastapi import APIRouter, Query

from app.api.deps import (
    ActorDep,
    FactoryDep,
    IdempotencyKey,
    RelojDep,
    SessionDep,
    SettingsDep,
    escribir,
    escribir_idempotente,
)
from app.schemas.catalogo import SedeLeer
from app.schemas.comun import ErrorLeer
from app.schemas.inventario import (
    AjusteCrear,
    BloqueoCrear,
    BloqueoLeer,
    EntradaCrear,
    ExistenciaLeer,
    MovimientoLeer,
    SalidaCrear,
    SugerenciaFefoLeer,
)
from app.services import catalogo, consultas, inventario

router = APIRouter(prefix="/sedes", tags=["sedes e inventario"])

RESPUESTAS_MOVIMIENTO = {
    201: {"model": MovimientoLeer},
    409: {"description": "Conflicto (lote inconsistente, recurso ocupado, reserva expirada)"},
    422: {"description": "Regla de negocio o validación"},
}
# C1: lecturas administrativas restringidas al administrador o al operador de la sede.
RESPUESTAS_LECTURA_SEDE = {
    401: {"model": ErrorLeer, "description": "Usuario no autenticado"},
    403: {"model": ErrorLeer, "description": "Operador de otra sede (también si la sede no existe)"},
    404: {"model": ErrorLeer, "description": "Sede inexistente (solo administrador)"},
}


@router.get("", response_model=list[SedeLeer])
def listar_sedes(session: SessionDep, _actor: ActorDep):
    return catalogo.listar_sedes(session)


@router.get("/{sede_id}", response_model=SedeLeer)
def obtener_sede(sede_id: int, session: SessionDep, _actor: ActorDep):
    return SedeLeer.model_validate(catalogo.obtener_sede(session, sede_id))


@router.get(
    "/{sede_id}/inventario",
    response_model=list[ExistenciaLeer],
    summary="Inventario administrativo de la sede por lote",
    description="Todas las existencias (sede, lote) con sus cantidades física y reservada reales, incluidas "
    "las agotadas, vencidas, bloqueadas y las de presentaciones inactivas. `disponible_para_venta` es 0 "
    "salvo en lotes vigentes, no bloqueados, de presentaciones activas y sin control especial. "
    "Solo el administrador o un operador de la propia sede (403 en otro caso).",
    responses=RESPUESTAS_LECTURA_SEDE,
)
def inventario_sede(
    sede_id: int,
    session: SessionDep,
    reloj: RelojDep,
    actor: ActorDep,
    presentacion_id: int | None = None,
    incluir_agotados: bool = Query(
        default=True,
        description="Incluir existencias agotadas (cantidad física 0). Por defecto se incluyen: es la "
        "consulta administrativa del inventario de la sede. Use false para ocultarlas.",
    ),
):
    return consultas.inventario_sede(session, actor, reloj, sede_id, presentacion_id=presentacion_id,
                                     incluir_agotados=incluir_agotados)


@router.get("/{sede_id}/movimientos", response_model=list[MovimientoLeer],
            description="Solo el administrador o un operador de la propia sede (403 en otro caso).",
            responses=RESPUESTAS_LECTURA_SEDE)
def listar_movimientos(sede_id: int, session: SessionDep, actor: ActorDep,
                       limite: int = Query(default=50, ge=1, le=200)):
    return inventario.listar_movimientos(session, actor, sede_id, limite)


@router.get("/{sede_id}/sugerencia-fefo", response_model=SugerenciaFefoLeer,
            description="Solo el administrador o un operador de la propia sede (403 en otro caso).",
            responses=RESPUESTAS_LECTURA_SEDE)
def sugerencia_fefo(sede_id: int, session: SessionDep, reloj: RelojDep, actor: ActorDep,
                    presentacion_id: int = Query(gt=0), cantidad: int = Query(gt=0, le=1_000_000)):
    return consultas.sugerencia_fefo(session, actor, reloj, sede_id, presentacion_id, cantidad)


@router.post("/{sede_id}/entradas", status_code=201, responses=RESPUESTAS_MOVIMIENTO)
def registrar_entrada(sede_id: int, datos: EntradaCrear, actor: ActorDep, settings: SettingsDep,
                      factory: FactoryDep, idempotency_key: IdempotencyKey = None):
    return escribir_idempotente(
        settings, factory, actor=actor, nombre_operacion="ENTRADA", clave=idempotency_key,
        payload={"sede_id": sede_id, **datos.model_dump(mode="json")},
        operacion=lambda s, r: inventario.registrar_entrada(s, actor, r, sede_id, datos),
    )


@router.post("/{sede_id}/salidas", status_code=201, responses=RESPUESTAS_MOVIMIENTO)
def registrar_salida(sede_id: int, datos: SalidaCrear, actor: ActorDep, settings: SettingsDep,
                     factory: FactoryDep, idempotency_key: IdempotencyKey = None):
    return escribir_idempotente(
        settings, factory, actor=actor, nombre_operacion="SALIDA", clave=idempotency_key,
        payload={"sede_id": sede_id, **datos.model_dump(mode="json")},
        operacion=lambda s, r: inventario.registrar_salida(s, actor, r, sede_id, datos),
    )


@router.post("/{sede_id}/ajustes", status_code=201, responses=RESPUESTAS_MOVIMIENTO)
def registrar_ajuste(sede_id: int, datos: AjusteCrear, actor: ActorDep, settings: SettingsDep,
                     factory: FactoryDep, idempotency_key: IdempotencyKey = None):
    return escribir_idempotente(
        settings, factory, actor=actor, nombre_operacion="AJUSTE", clave=idempotency_key,
        payload={"sede_id": sede_id, **datos.model_dump(mode="json")},
        operacion=lambda s, r: inventario.registrar_ajuste(s, actor, r, sede_id, datos),
    )


@router.post("/{sede_id}/lotes/{lote_id}/bloqueo", response_model=BloqueoLeer)
def bloquear_lote(sede_id: int, lote_id: int, datos: BloqueoCrear, actor: ActorDep,
                  settings: SettingsDep, factory: FactoryDep):
    return escribir(settings, factory,
                    lambda s, r: inventario.bloquear_lote_en_sede(s, actor, r, sede_id, lote_id, datos.motivo))


@router.post("/{sede_id}/lotes/{lote_id}/desbloqueo", response_model=BloqueoLeer)
def desbloquear_lote(sede_id: int, lote_id: int, datos: BloqueoCrear, actor: ActorDep,
                     settings: SettingsDep, factory: FactoryDep):
    return escribir(settings, factory,
                    lambda s, _r: inventario.desbloquear_lote_en_sede(s, actor, sede_id, lote_id, datos.motivo))
