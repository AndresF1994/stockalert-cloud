"""Administración de empleados desde el servicio PÚBLICO (C9): intermediario
autorizado hacia el servicio privado. Aquí no se llama a Identity Platform.

El servicio público exige su propia sesión C6, CSRF y administrador global
(defensa en profundidad) y reenvía la sesión al privado, que vuelve a
validarlo todo de forma independiente.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.api.cliente_admin import AdministracionNoDisponible, ClienteAdministracion
from app.api.deps import CABECERA_CSRF, COOKIE_SESION, ActorDep
from app.schemas.comun import ErrorLeer
from app.schemas.empleados import AsignacionCambiar, EmpleadoCrear, EmpleadoLeer, RecuperacionTotp
from app.services.empleados import exigir_admin_global

router = APIRouter(prefix="/administracion/empleados", tags=["administración de empleados"])

_ERRORES = {
    403: {"model": ErrorLeer, "description": "No es administrador global, CSRF inválido u operación sobre sí mismo"},
    409: {"model": ErrorLeer, "description": "Último administrador, identidad existente o inconsistente"},
    503: {"model": ErrorLeer, "description": "Servicio de administración o Identity Platform no disponible"},
}


def obtener_cliente_admin(request: Request) -> ClienteAdministracion:
    cliente = getattr(request.app.state, "cliente_admin", None)
    if cliente is None:
        raise AdministracionNoDisponible()
    return cliente


def _reenviar(request: Request, actor, cliente: ClienteAdministracion, metodo: str,  # type: ignore[no-untyped-def]
              ruta: str, cuerpo: dict[str, Any] | None = None) -> JSONResponse:
    exigir_admin_global(actor)
    codigo, contenido = cliente.enviar(metodo, ruta, sesion=request.cookies.get(COOKIE_SESION, ""),
                                       csrf=request.headers.get(CABECERA_CSRF), cuerpo=cuerpo)
    return JSONResponse(status_code=codigo, content=contenido, headers={"Cache-Control": "no-store"})


ClienteDep = Annotated[ClienteAdministracion, Depends(obtener_cliente_admin)]


@router.get("", response_model=list[EmpleadoLeer], responses=_ERRORES)
def listar(request: Request, actor: ActorDep, cliente: ClienteDep) -> JSONResponse:
    return _reenviar(request, actor, cliente, "GET", "/empleados")


@router.post("", status_code=201, response_model=EmpleadoLeer, responses=_ERRORES)
def crear(datos: EmpleadoCrear, request: Request, actor: ActorDep, cliente: ClienteDep) -> JSONResponse:
    return _reenviar(request, actor, cliente, "POST", "/empleados", datos.model_dump())


@router.put("/{usuario_id}/rol", response_model=EmpleadoLeer, responses=_ERRORES)
def cambiar_rol(usuario_id: int, datos: AsignacionCambiar, request: Request, actor: ActorDep,
                cliente: ClienteDep) -> JSONResponse:
    return _reenviar(request, actor, cliente, "PUT", f"/empleados/{usuario_id}/rol", datos.model_dump())


@router.post("/{usuario_id}/desactivacion", response_model=EmpleadoLeer, responses=_ERRORES)
def desactivar(usuario_id: int, request: Request, actor: ActorDep, cliente: ClienteDep) -> JSONResponse:
    return _reenviar(request, actor, cliente, "POST", f"/empleados/{usuario_id}/desactivacion")


@router.post("/{usuario_id}/activacion", response_model=EmpleadoLeer, responses=_ERRORES)
def activar(usuario_id: int, request: Request, actor: ActorDep, cliente: ClienteDep) -> JSONResponse:
    return _reenviar(request, actor, cliente, "POST", f"/empleados/{usuario_id}/activacion")


@router.post("/{usuario_id}/recuperacion-totp", response_model=EmpleadoLeer, responses=_ERRORES)
def recuperar_totp(usuario_id: int, datos: RecuperacionTotp, request: Request, actor: ActorDep,
                   cliente: ClienteDep) -> JSONResponse:
    return _reenviar(request, actor, cliente, "POST", f"/empleados/{usuario_id}/recuperacion-totp",
                     datos.model_dump())
