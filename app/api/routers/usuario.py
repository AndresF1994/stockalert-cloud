"""Fase 5, F5-1: `GET /yo`, identidad del actor autenticado."""

from fastapi import APIRouter

from app.api.deps import ActorDep
from app.schemas.usuario import UsuarioActualLeer

router = APIRouter(tags=["usuario"])


@router.get("/yo", response_model=UsuarioActualLeer)
def leer_usuario_actual(actor: ActorDep) -> UsuarioActualLeer:
    """Rol y sede del actor de la petición (sesión de servidor en
    identity_platform). El frontend solo lo usa para ocultar opciones."""
    return UsuarioActualLeer(usuario_id=actor.usuario_id, uid=actor.uid, rol=actor.rol,  # type: ignore[arg-type]
                             sede_id=actor.sede_id)
