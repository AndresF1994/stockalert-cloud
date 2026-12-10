"""Dependencias de FastAPI: configuración, sesiones, actor y ejecución transaccional."""

from collections.abc import Callable, Iterator
from typing import Annotated, Any, TypeVar

from fastapi import Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import AUTH_MODE_DEV, AUTH_MODE_IDENTITY_PLATFORM, Settings
from app.core.seguridad import VerificadorIdToken
from app.services import sesiones
from app.services.autorizacion import Actor, resolver_actor
from app.services.idempotencia import ejecutar_idempotente
from app.services.registro import auditar_rechazo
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


def obtener_verificador(request: Request) -> VerificadorIdToken | None:
    """Verificador inyectado explícitamente en `create_app`; None si no hay."""
    return getattr(request.app.state, "verificador_token", None)


def _actor_dev(factory: sessionmaker[Session], uid: str | None) -> Actor:
    """AUTH_MODE=dev (solo local y pruebas, C2): uid por X-Usuario-Uid."""
    # Sesión propia y breve: las escrituras abren su propia transacción y no
    # deben convivir con una segunda conexión retenida por la petición.
    with factory() as session:
        return resolver_actor(session, uid)


# Fase 3, C6: cookies de sesión. El prefijo __Host- obliga a Secure, Path=/ y
# sin Domain (el navegador no la acepta de subdominios ni por HTTP).
COOKIE_SESION = "__Host-stockalert-sesion"
COOKIE_CSRF = "__Host-stockalert-csrf"
CABECERA_CSRF = "X-CSRF-Token"
METODOS_SEGUROS = frozenset({"GET", "HEAD", "OPTIONS"})


def _actor_sesion(factory: sessionmaker[Session], request: Request) -> Actor:
    """AUTH_MODE=identity_platform (C6): cookie de sesión de servidor → sesión
    vigente (inactividad ≤ 15 min, no revocada) → CSRF en métodos no seguros →
    usuario activo con rol y sede en PostgreSQL. La sesión solo se crea con un ID
    token verificado, reciente y con MFA TOTP (POST /sesiones). Ni el Bearer ni
    X-Usuario-Uid autentican aquí."""
    exigir_csrf = request.method not in METODOS_SEGUROS
    try:
        with factory() as session, session.begin():
            actor, sesion_id = sesiones.validar_sesion(
                session,
                request.cookies.get(COOKIE_SESION),
                exigir_csrf=exigir_csrf,
                csrf=request.headers.get(CABECERA_CSRF) if exigir_csrf else None,
            )
    except sesiones.CsrfInvalido as error:
        # C7: sesión válida con CSRF ausente o erróneo (posible ataque). La
        # validación ya se revirtió; la auditoría va en su propia transacción.
        auditar_rechazo(factory, actor=None, usuario_id=error.usuario_id, operacion="CSRF_RECHAZADO",
                        entidad="sesion", entidad_id=error.sesion_id,
                        detalle={"metodo": request.method, "ruta": request.url.path[:200]})
        raise
    request.state.sesion_id = sesion_id
    return actor


def obtener_actor(
    request: Request,
    factory: Annotated[sessionmaker[Session], Depends(obtener_session_factory)],
    settings: Annotated[Settings, Depends(obtener_settings)],
    x_usuario_uid: Annotated[
        str | None,
        Header(alias="X-Usuario-Uid", description="Solo AUTH_MODE=dev: uid del usuario. Se ignora en "
               "AUTH_MODE=identity_platform, que exige la cookie de sesión."),
    ] = None,
) -> Actor:
    if settings.auth_mode == AUTH_MODE_DEV:
        actor = _actor_dev(factory, x_usuario_uid)
    elif settings.auth_mode == AUTH_MODE_IDENTITY_PLATFORM:
        actor = _actor_sesion(factory, request)
    else:
        # Fallo cerrado ante cualquier otro valor.
        raise sesiones.SesionInvalida()
    request.state.actor = actor  # C7: para auditar rechazos de autorización
    return actor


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
