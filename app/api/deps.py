"""Dependencias de FastAPI: configuración, sesiones, actor y ejecución transaccional."""

from collections.abc import Callable, Iterator
from typing import Annotated, Any, TypeVar

from fastapi import Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import AUTH_MODE_DEV, Settings
from app.services.autorizacion import Actor, resolver_actor
from app.services.errores import NoAutenticado
from app.services.idempotencia import ejecutar_idempotente
from app.services.reloj import Reloj, reloj_bd
from app.services.transaccion import ejecutar_transaccion

T = TypeVar("T")


def obtener_settings(request: Request) -> Settings:
    return request.app.state.settings


def obtener_session_factory(request: Request) -> sessionmaker[Session]:
    return request.app.state.session_factory


def obtener_session(
    factory: Annotated[sessionmaker[Session], Depends(obtener_session_factory)],
) -> Iterator[Session]:
    session = factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def obtener_actor(
    factory: Annotated[sessionmaker[Session], Depends(obtener_session_factory)],
    settings: Annotated[Settings, Depends(obtener_settings)],
    x_usuario_uid: Annotated[
        str | None,
        Header(alias="X-Usuario-Uid", description="Solo AUTH_MODE=dev: uid del usuario (fase 3: token de Identity Platform)."),
    ] = None,
) -> Actor:
    # Defensa en profundidad (C2): la cabecera de desarrollo solo identifica en
    # AUTH_MODE=dev. En cualquier otro modo se ignora y, mientras C3 no
    # implemente el verificador de ID tokens, toda petición queda sin autenticar.
    if settings.auth_mode != AUTH_MODE_DEV:
        raise NoAutenticado("Autenticación no disponible: se requiere un token Bearer válido.")
    # Sesión propia y breve: las escrituras abren su propia transacción y no
    # deben convivir con una segunda conexión retenida por la petición.
    with factory() as session:
        return resolver_actor(session, x_usuario_uid)


def obtener_reloj(
    session: Annotated[Session, Depends(obtener_session)],
    settings: Annotated[Settings, Depends(obtener_settings)],
) -> Reloj:
    return reloj_bd(session, settings.chain_timezone)


SessionDep = Annotated[Session, Depends(obtener_session)]
ActorDep = Annotated[Actor, Depends(obtener_actor)]
RelojDep = Annotated[Reloj, Depends(obtener_reloj)]
SettingsDep = Annotated[Settings, Depends(obtener_settings)]
FactoryDep = Annotated[sessionmaker[Session], Depends(obtener_session_factory)]
IdempotencyKey = Annotated[
    str | None,
    Header(alias="Idempotency-Key", description="Obligatoria en operaciones que modifican existencias."),
]


def escribir(
    settings: Settings, factory: sessionmaker[Session], operacion: Callable[[Session, Reloj], T]
) -> T:
    """Ejecuta una escritura en su propia transacción con el reloj de la BD."""
    return ejecutar_transaccion(
        factory,
        lambda session: operacion(session, reloj_bd(session, settings.chain_timezone)),
        reintentos_interbloqueo=settings.reintentos_interbloqueo,
    )


def escribir_idempotente(
    settings: Settings,
    factory: sessionmaker[Session],
    *,
    actor: Actor,
    nombre_operacion: str,
    clave: str | None,
    payload: dict[str, Any],
    operacion: Callable[[Session, Reloj], BaseModel],
    codigo_exito: int = 201,
) -> JSONResponse:
    def _ejecutar(session: Session) -> tuple[int, dict[str, Any], bool]:
        reloj = reloj_bd(session, settings.chain_timezone)
        (codigo, cuerpo), repetida = ejecutar_idempotente(
            session,
            actor=actor,
            operacion=nombre_operacion,
            clave=clave,
            payload=payload,
            ejecutar=lambda: (codigo_exito, operacion(session, reloj).model_dump(mode="json")),
        )
        return codigo, cuerpo, repetida

    codigo, cuerpo, repetida = ejecutar_transaccion(
        factory, _ejecutar, reintentos_interbloqueo=settings.reintentos_interbloqueo
    )
    cabeceras = {"Idempotent-Replayed": "true"} if repetida else None
    return JSONResponse(content=cuerpo, status_code=codigo, headers=cabeceras)
