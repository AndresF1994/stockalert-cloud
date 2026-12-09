"""Consulta de disponibilidad entre las sedes (RF5)."""

from fastapi import APIRouter, Query

from app.api.deps import ActorDep, RelojDep, SessionDep
from app.schemas.inventario import DisponibilidadLeer
from app.services import consultas

router = APIRouter(tags=["disponibilidad"])


@router.get("/disponibilidad", response_model=DisponibilidadLeer)
def disponibilidad(session: SessionDep, reloj: RelojDep, _actor: ActorDep,
                   presentacion_id: int = Query(gt=0)):
    return consultas.disponibilidad(session, reloj, presentacion_id)
