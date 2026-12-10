"""Sesiones de servidor (fase 3, C6). Solo se registra en
AUTH_MODE=identity_platform.

- POST /sesiones: única ruta que acepta `Authorization: Bearer`. Exige ID token
  verificado (C4), MFA TOTP (C5) y autenticación reciente; crea la sesión y
  entrega las cookies `__Host-` (Secure, SameSite=Strict; la de sesión además
  HttpOnly) y el token CSRF.
- El resto usa la cookie de sesión; los métodos no seguros exigen X-CSRF-Token.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api.deps import (
    COOKIE_CSRF,
    COOKIE_SESION,
    ActorDep,
    FactoryDep,
    SettingsDep,
    obtener_verificador,
)
from app.core.seguridad import (
    CredencialesBearerInvalidas,
    MfaRequerido,
    VerificadorIdToken,
    VerificadorNoDisponible,
    exigir_mfa_totp,
    extraer_token_bearer,
    verificar_token,
)
from app.models import Sesion
from app.schemas.comun import ErrorLeer
from app.schemas.sesiones import SesionCreadaLeer, SesionesRevocadasLeer, SesionLeer
from app.services import sesiones
from app.services.errores import NoAutenticado
from app.services.registro import auditar_rechazo
from app.services.transaccion import ejecutar_transaccion

router = APIRouter(prefix="/sesiones", tags=["sesiones"])
log = logging.getLogger(__name__)

_SIN_CACHE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
_ATRIBUTOS_COOKIE = {"path": "/", "secure": True, "samesite": "strict"}

R_401 = {401: {"model": ErrorLeer, "description": "Sesión ausente, vencida o revocada (SESION_INVALIDA)"}}
R_403_CSRF = {403: {"model": ErrorLeer, "description": "Falta X-CSRF-Token o no corresponde (CSRF_INVALIDO)"}}


def _leer(sesion: Sesion, actual_id: int | None) -> SesionLeer:
    return SesionLeer(id=sesion.id, creada_en=sesion.creada_en, ultima_actividad_en=sesion.ultima_actividad_en,
                      expira_en=sesion.expira_en, dispositivo=sesion.dispositivo, actual=sesion.id == actual_id)


def _borrar_cookies(respuesta: Response) -> None:
    respuesta.delete_cookie(COOKIE_SESION, httponly=True, **_ATRIBUTOS_COOKIE)  # type: ignore[arg-type]
    respuesta.delete_cookie(COOKIE_CSRF, httponly=False, **_ATRIBUTOS_COOKIE)  # type: ignore[arg-type]


@router.post(
    "",
    status_code=201,
    response_model=SesionCreadaLeer,
    responses={
        401: {"model": ErrorLeer, "description": "Bearer ausente o inválido, usuario no habilitado o "
              "inicio de sesión no reciente (AUTENTICACION_RECIENTE_REQUERIDA)"},
        403: {"model": ErrorLeer, "description": "Token sin segundo factor TOTP (MFA_REQUERIDO)"},
        503: {"model": ErrorLeer, "description": "Verificación de identidad no disponible"},
    },
)
def crear_sesion(
    request: Request,
    factory: FactoryDep,
    settings: SettingsDep,
    verificador: Annotated[VerificadorIdToken | None, Depends(obtener_verificador)],
) -> JSONResponse:
    try:
        token = extraer_token_bearer(request.headers.getlist("authorization"))
        identidad = verificar_token(verificador, token)  # 401 / 503
    except CredencialesBearerInvalidas:
        # Identidad NO verificada: solo log (sin token ni datos de la petición).
        # No se escribe en PostgreSQL para no amplificar peticiones anónimas.
        log.warning("Inicio de sesión rechazado: credenciales Bearer no válidas")
        raise
    except VerificadorNoDisponible:
        log.error("Inicio de sesión no disponible: fallo del verificador de identidad")
        raise

    def _rechazo(motivo: str) -> None:
        # Identidad verificada criptográficamente: se audita en PostgreSQL.
        auditar_rechazo(factory, actor=None, operacion="INICIO_SESION_RECHAZADO", entidad="autenticacion",
                        detalle={"motivo": motivo, "uid": identidad.uid})

    try:
        exigir_mfa_totp(identidad)  # 403 MFA_REQUERIDO, antes de resolver el usuario
    except MfaRequerido:
        _rechazo("MFA_REQUERIDO")
        raise

    def _crear(session: Session):  # type: ignore[no-untyped-def]
        try:
            return sesiones.crear_sesion(
                session,
                uid=identidad.uid,
                autenticado_en=identidad.autenticado_en,
                segundo_factor=identidad.segundo_factor or "",
                dispositivo=request.headers.get("user-agent"),
                secreto_anterior=request.cookies.get(COOKIE_SESION),
            )
        except sesiones.AutenticacionRecienteRequerida:
            raise
        except NoAutenticado:
            # Usuario desconocido, inactivo o sin rol: mismo 401 genérico, sin uid.
            raise CredencialesBearerInvalidas() from None

    try:
        _actor, nueva = ejecutar_transaccion(factory, _crear,
                                             reintentos_interbloqueo=settings.reintentos_interbloqueo)
    except sesiones.AutenticacionRecienteRequerida:
        _rechazo("AUTENTICACION_RECIENTE_REQUERIDA")
        raise
    except CredencialesBearerInvalidas:
        _rechazo("USUARIO_NO_HABILITADO")
        raise
    cuerpo = SesionCreadaLeer(
        csrf_token=nueva.csrf,
        inactividad_maxima_segundos=int(sesiones.INACTIVIDAD_MAXIMA.total_seconds()),
        duracion_maxima_segundos=int(sesiones.DURACION_MAXIMA.total_seconds()),
        sesion=_leer(nueva.sesion, nueva.sesion.id),
    )
    respuesta = JSONResponse(status_code=201, content=cuerpo.model_dump(mode="json"), headers=_SIN_CACHE)
    duracion = int(sesiones.DURACION_MAXIMA.total_seconds())
    respuesta.set_cookie(COOKIE_SESION, nueva.secreto, max_age=duracion, httponly=True, **_ATRIBUTOS_COOKIE)  # type: ignore[arg-type]
    respuesta.set_cookie(COOKIE_CSRF, nueva.csrf, max_age=duracion, httponly=False, **_ATRIBUTOS_COOKIE)  # type: ignore[arg-type]
    return respuesta


@router.get("", response_model=list[SesionLeer], responses=R_401)
def listar_sesiones(request: Request, actor: ActorDep, factory: FactoryDep) -> list[SesionLeer]:
    """Sesiones vigentes del propio usuario (una por dispositivo)."""
    with factory() as session:
        return [_leer(s, request.state.sesion_id) for s in sesiones.listar_sesiones(session, actor)]


@router.delete("/actual", status_code=204, responses={**R_401, **R_403_CSRF})
def cerrar_sesion_actual(request: Request, actor: ActorDep, factory: FactoryDep, settings: SettingsDep) -> Response:
    ejecutar_transaccion(
        factory, lambda s: sesiones.revocar_sesion(s, actor, request.state.sesion_id, motivo="CIERRE"),
        reintentos_interbloqueo=settings.reintentos_interbloqueo,
    )
    respuesta = Response(status_code=204, headers=_SIN_CACHE)
    _borrar_cookies(respuesta)
    return respuesta


@router.delete("/{sesion_id}", status_code=204,
               responses={**R_401, **R_403_CSRF, 404: {"model": ErrorLeer, "description": "No es una sesión "
                                                       "activa del usuario"}})
def revocar_sesion(sesion_id: int, actor: ActorDep, factory: FactoryDep, settings: SettingsDep) -> Response:
    """Revoca una sesión propia (p. ej. otro dispositivo)."""
    ejecutar_transaccion(
        factory, lambda s: sesiones.revocar_sesion(s, actor, sesion_id, motivo="REVOCACION_INDIVIDUAL"),
        reintentos_interbloqueo=settings.reintentos_interbloqueo,
    )
    return Response(status_code=204, headers=_SIN_CACHE)


@router.delete("", response_model=SesionesRevocadasLeer, responses={**R_401, **R_403_CSRF})
def revocar_todas(actor: ActorDep, factory: FactoryDep, settings: SettingsDep) -> JSONResponse:
    """Revoca todas las sesiones del usuario, incluida la actual."""
    revocadas = ejecutar_transaccion(
        factory, lambda s: sesiones.revocar_todas(s, actor), reintentos_interbloqueo=settings.reintentos_interbloqueo
    )
    respuesta = JSONResponse(content={"revocadas": revocadas}, headers=_SIN_CACHE)
    _borrar_cookies(respuesta)
    return respuesta
