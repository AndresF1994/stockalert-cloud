"""Manejador común de errores de dominio (servicio público y privado)."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.deps import METODOS_SEGUROS
from app.core.seguridad import MfaRequerido
from app.services.errores import ErrorDominio, PermisoDenegado
from app.services.registro import auditar_rechazo
from app.services.sesiones import CsrfInvalido


def auditar_denegacion(request: Request, error: ErrorDominio) -> None:
    """C7: una escritura denegada por las reglas de autorización a un usuario
    autenticado queda auditada (transacción propia; un fallo de auditoría no
    altera la respuesta). Las lecturas denegadas no se auditan: la auditoría de
    lecturas depende de PN-11 (PENDIENTE). MFA y CSRF tienen su propio evento."""
    actor = getattr(request.state, "actor", None)
    if (
        actor is None
        or request.method in METODOS_SEGUROS
        or not isinstance(error, PermisoDenegado)
        or isinstance(error, (MfaRequerido, CsrfInvalido))
    ):
        return
    auditar_rechazo(request.app.state.session_factory, actor=actor, operacion="AUTORIZACION_DENEGADA",
                    entidad="endpoint", sede_id=actor.sede_id,
                    detalle={"metodo": request.method, "ruta": request.url.path[:200], "codigo": error.codigo})


def registrar_manejadores(app: FastAPI) -> None:
    @app.exception_handler(ErrorDominio)
    def _error_dominio(request: Request, error: ErrorDominio) -> JSONResponse:
        auditar_denegacion(request, error)
        # Los 401 de POST /sesiones (Bearer) añaden WWW-Authenticate (RFC 6750).
        cabeceras = getattr(error, "cabeceras", None)
        return JSONResponse(status_code=error.status_code, content=error.a_dict(), headers=cabeceras)
