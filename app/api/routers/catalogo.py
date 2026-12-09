"""Catálogo compartido: fabricantes, medicamentos, presentaciones y lotes."""

from fastapi import APIRouter, Query, Response, status

from app.api.deps import ActorDep, FactoryDep, RelojDep, SessionDep, SettingsDep, escribir
from app.schemas.catalogo import (
    FabricanteCrear,
    FabricanteLeer,
    LoteCorregirVencimiento,
    LoteCrear,
    LoteLeer,
    MedicamentoCrear,
    MedicamentoLeer,
    PresentacionCrear,
    PresentacionLeer,
)
from app.services import catalogo

router = APIRouter(tags=["catálogo"])


@router.get("/fabricantes", response_model=list[FabricanteLeer])
def listar_fabricantes(session: SessionDep, _actor: ActorDep):
    return catalogo.listar_fabricantes(session)


@router.post("/fabricantes", response_model=FabricanteLeer, status_code=status.HTTP_201_CREATED)
def crear_fabricante(datos: FabricanteCrear, actor: ActorDep, settings: SettingsDep, factory: FactoryDep):
    return escribir(settings, factory, lambda s, _r: catalogo.crear_fabricante(s, actor, datos))


@router.get("/medicamentos", response_model=list[MedicamentoLeer])
def listar_medicamentos(session: SessionDep, _actor: ActorDep, texto: str | None = Query(default=None, max_length=100)):
    return catalogo.listar_medicamentos(session, texto)


@router.get("/medicamentos/{medicamento_id}", response_model=MedicamentoLeer)
def obtener_medicamento(medicamento_id: int, session: SessionDep, _actor: ActorDep):
    return catalogo.obtener_medicamento(session, medicamento_id)


@router.post("/medicamentos", response_model=MedicamentoLeer, status_code=status.HTTP_201_CREATED)
def crear_medicamento(datos: MedicamentoCrear, actor: ActorDep, settings: SettingsDep, factory: FactoryDep):
    return escribir(settings, factory, lambda s, _r: catalogo.crear_medicamento(s, actor, datos))


@router.get("/presentaciones", response_model=list[PresentacionLeer])
def listar_presentaciones(session: SessionDep, _actor: ActorDep, medicamento_id: int | None = None):
    return catalogo.listar_presentaciones(session, medicamento_id)


@router.get("/presentaciones/{presentacion_id}", response_model=PresentacionLeer)
def obtener_presentacion(presentacion_id: int, session: SessionDep, _actor: ActorDep):
    return PresentacionLeer.model_validate(catalogo.obtener_presentacion(session, presentacion_id))


@router.post("/presentaciones", response_model=PresentacionLeer, status_code=status.HTTP_201_CREATED)
def crear_presentacion(datos: PresentacionCrear, actor: ActorDep, settings: SettingsDep, factory: FactoryDep):
    return escribir(settings, factory, lambda s, _r: catalogo.crear_presentacion(s, actor, datos))


@router.get("/lotes", response_model=list[LoteLeer])
def listar_lotes(session: SessionDep, reloj: RelojDep, _actor: ActorDep, presentacion_id: int | None = None):
    return catalogo.listar_lotes(session, reloj, presentacion_id)


@router.get("/lotes/{lote_id}", response_model=LoteLeer)
def obtener_lote(lote_id: int, session: SessionDep, reloj: RelojDep, _actor: ActorDep):
    return catalogo.obtener_lote(session, reloj, lote_id)


@router.post("/lotes", response_model=LoteLeer, status_code=status.HTTP_201_CREATED,
             responses={200: {"description": "El lote ya existía con la misma fecha."}})
def registrar_lote(datos: LoteCrear, response: Response, actor: ActorDep, settings: SettingsDep, factory: FactoryDep):
    lote, creado = escribir(settings, factory, lambda s, r: catalogo.registrar_lote(s, actor, r, datos))
    if not creado:
        response.status_code = status.HTTP_200_OK
    return lote


@router.patch("/lotes/{lote_id}/vencimiento", response_model=LoteLeer)
def corregir_vencimiento(lote_id: int, datos: LoteCorregirVencimiento, actor: ActorDep,
                         settings: SettingsDep, factory: FactoryDep):
    return escribir(settings, factory, lambda s, r: catalogo.corregir_vencimiento(s, actor, r, lote_id, datos))
