"""Precios de venta por presentación (únicos para la cadena)."""

from fastapi import APIRouter

from app.api.deps import ActorDep, FactoryDep, SessionDep, SettingsDep, escribir
from app.schemas.comun import ErrorLeer
from app.schemas.precios import PrecioFijar, PrecioLeer
from app.services import precios

router = APIRouter(prefix="/precios", tags=["precios"])


@router.get("", response_model=list[PrecioLeer],
            responses={401: {"model": ErrorLeer, "description": "Usuario no autenticado"}})
def listar_precios(session: SessionDep, _actor: ActorDep, settings: SettingsDep):
    return precios.listar_precios(session, settings.umbral_alerta_precio_pct)


@router.put("/{presentacion_id}", response_model=PrecioLeer,
            responses={403: {"model": ErrorLeer, "description": "Solo el administrador global"},
                       404: {"model": ErrorLeer, "description": "Presentación inexistente"}})
def fijar_precio(presentacion_id: int, datos: PrecioFijar, actor: ActorDep, settings: SettingsDep,
                 factory: FactoryDep):
    return escribir(settings, factory, lambda s, _r: precios.fijar_precio(
        s, actor, presentacion_id, datos.precio_cop, settings.umbral_alerta_precio_pct))
