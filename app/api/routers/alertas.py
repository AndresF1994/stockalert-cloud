"""Fase 4, F4-5: alertas y umbrales de stock mínimo por sede."""

from typing import Literal

from fastapi import APIRouter, Query

from app.api.deps import ActorDep, FactoryDep, SessionDep, SettingsDep, escribir
from app.schemas.alertas import AlertaLeer, UmbralFijar, UmbralLeer, UmbralResultado
from app.schemas.comun import ErrorLeer
from app.services import umbrales

router = APIRouter(prefix="/sedes", tags=["alertas y umbrales"])

RESPUESTAS_SEDE = {
    401: {"model": ErrorLeer, "description": "Usuario no autenticado"},
    403: {"model": ErrorLeer, "description": "Operador de otra sede (también si la sede no existe)"},
    404: {"model": ErrorLeer, "description": "Sede inexistente (solo administrador)"},
}


@router.get("/{sede_id}/alertas", response_model=list[AlertaLeer], responses=RESPUESTAS_SEDE)
def listar_alertas(sede_id: int, session: SessionDep, actor: ActorDep,
                   estado: Literal["ABIERTA", "CERRADA"] | None = None,
                   tipo: Literal["STOCK_MINIMO", "VENCIMIENTO"] | None = None,
                   limite: int = Query(default=100, ge=1, le=500)):
    return umbrales.listar_alertas(session, actor, sede_id, estado=estado, tipo=tipo, limite=limite)


@router.get("/{sede_id}/umbrales", response_model=list[UmbralLeer], responses=RESPUESTAS_SEDE)
def listar_umbrales(sede_id: int, session: SessionDep, actor: ActorDep):
    return [UmbralLeer(sede_id=u.sede_id, presentacion_id=u.presentacion_id, cantidad_minima=u.cantidad_minima,
                       actualizado_en=u.actualizado_en) for u in umbrales.listar_umbrales(session, actor, sede_id)]


@router.put("/{sede_id}/umbrales/{presentacion_id}", response_model=UmbralResultado,
            responses={403: {"model": ErrorLeer, "description": "Solo administrador (provisional, PN-02.P1)"},
                       404: {"model": ErrorLeer, "description": "Sede o presentación inexistente"}})
def fijar_umbral(sede_id: int, presentacion_id: int, datos: UmbralFijar, actor: ActorDep,
                 settings: SettingsDep, factory: FactoryDep):
    return escribir(settings, factory, lambda s, r: umbrales.fijar_umbral(
        s, actor, r, sede_id, presentacion_id, datos.cantidad_minima))
