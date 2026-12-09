"""Errores de dominio. La capa API los traduce a respuestas HTTP."""

from typing import Any


class ErrorDominio(Exception):
    status_code = 400
    codigo = "ERROR_DOMINIO"
    # Si es True, la transacción se CONFIRMA antes de propagar el error: se usa
    # cuando el rechazo debe dejar efectos persistidos (p. ej. una reserva que se
    # expira al intentar operarla, o la auditoría de un lote inconsistente).
    confirmar_cambios = False

    def __init__(
        self,
        mensaje: str,
        *,
        detalle: dict[str, Any] | None = None,
        confirmar_cambios: bool | None = None,
    ) -> None:
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.detalle = detalle or {}
        if confirmar_cambios is not None:
            self.confirmar_cambios = confirmar_cambios

    def a_dict(self) -> dict[str, Any]:
        return {"codigo": self.codigo, "mensaje": self.mensaje, "detalle": self.detalle}


class NoAutenticado(ErrorDominio):
    status_code = 401
    codigo = "NO_AUTENTICADO"


class PermisoDenegado(ErrorDominio):
    status_code = 403
    codigo = "PERMISO_DENEGADO"


class NoEncontrado(ErrorDominio):
    status_code = 404
    codigo = "NO_ENCONTRADO"


class Conflicto(ErrorDominio):
    status_code = 409
    codigo = "CONFLICTO"


class RecursoOcupado(Conflicto):
    codigo = "RECURSO_OCUPADO"


class LoteInconsistente(Conflicto):
    codigo = "LOTE_VENCIMIENTO_INCONSISTENTE"


class EstadoReservaInvalido(Conflicto):
    codigo = "ESTADO_RESERVA_INVALIDO"


class ReservaExpirada(Conflicto):
    codigo = "RESERVA_EXPIRADA"
    confirmar_cambios = True


class ReglaNegocio(ErrorDominio):
    status_code = 422
    codigo = "REGLA_NEGOCIO"


class IdempotenciaInvalida(ErrorDominio):
    status_code = 422
    codigo = "IDEMPOTENCIA_INVALIDA"
