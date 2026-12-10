"""Aplicación del servicio PRIVADO de administración de identidades (C9).

Defensa en dos capas, independientes:
1. Cloud Run (IAM) solo admite invocaciones con un ID token de Google de una
   identidad con `roles/run.invoker` (la cuenta de servicio del servicio
   público). Esa comprobación ocurre ANTES de llegar a este código y no depende
   de cabeceras declaradas por el cliente.
2. Este servicio valida por sí mismo la sesión C6 del empleado reenviada en
   `X-StockAlert-Sesion` (y el CSRF en escrituras) contra PostgreSQL y exige
   un administrador global ACTIVO. No confía en ninguna identidad declarada
   por el servicio público: sin una sesión válida de administrador no hay
   operación.

Sin documentación interactiva ni OpenAPI publicados.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Request
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.admin.identidades import (
    ConfiguracionGestorInvalida,
    GestorIdentidades,
    GestorIdentityPlatform,
    IdentidadNoSincronizada,
)
from app.api.deps import CABECERA_CSRF, METODOS_SEGUROS, obtener_session_factory, obtener_settings
from app.api.manejadores import registrar_manejadores
from app.core.config import AUTH_MODE_IDENTITY_PLATFORM, Settings, es_entorno_cloud, get_settings
from app.db.session import crear_engine, crear_session_factory
from app.models.soporte import RESULTADO_RECHAZO
from app.schemas.empleados import AsignacionCambiar, EmpleadoCrear, EmpleadoLeer, RecuperacionTotp
from app.services import empleados, sesiones
from app.services.autorizacion import Actor
from app.services.registro import auditar_aparte, auditar_rechazo
from app.services.transaccion import ejecutar_transaccion

CABECERA_SESION_REENVIADA = "X-StockAlert-Sesion"
log = logging.getLogger(__name__)


class AdministracionNoDisponible(RuntimeError):
    """El servicio privado no puede operar con seguridad: no arranca."""


def exigir_gestor_operativo(settings: Settings, gestor: GestorIdentidades | None) -> GestorIdentidades:
    if settings.auth_mode != AUTH_MODE_IDENTITY_PLATFORM:
        raise AdministracionNoDisponible("El servicio de administración exige AUTH_MODE=identity_platform.")
    if gestor is None:
        try:
            return GestorIdentityPlatform(settings.gcp_project_id)
        except ConfiguracionGestorInvalida as error:
            raise AdministracionNoDisponible(f"Gestor de identidades no operativo: {error}") from None
    if type(gestor) is GestorIdentityPlatform:
        if gestor.proyecto != settings.gcp_project_id:
            raise AdministracionNoDisponible("El gestor no corresponde a GCP_PROJECT_ID.")
        return gestor
    if (isinstance(gestor, GestorIdentidades) and gestor.es_simulado is True
            and settings.environment == "test" and not es_entorno_cloud(settings)):
        return gestor
    raise AdministracionNoDisponible("Solo se admite el gestor real o, en pruebas aisladas, uno simulado.")


# ----------------------------------------------------------------- autenticación del empleado


def obtener_admin(
    request: Request,
    factory: Annotated[sessionmaker[Session], Depends(obtener_session_factory)],
) -> Actor:
    """Sesión C6 reenviada → vigente, CSRF en escrituras → administrador global
    activo. Cookies, Authorization y cualquier otra cabecera se ignoran."""
    exigir_csrf = request.method not in METODOS_SEGUROS
    try:
        with factory() as session, session.begin():
            actor, _sesion_id = sesiones.validar_sesion(
                session, request.headers.get(CABECERA_SESION_REENVIADA), exigir_csrf=exigir_csrf,
                csrf=request.headers.get(CABECERA_CSRF) if exigir_csrf else None,
            )
    except sesiones.CsrfInvalido as error:
        auditar_rechazo(factory, actor=None, usuario_id=error.usuario_id, operacion="CSRF_RECHAZADO",
                        entidad="sesion", entidad_id=error.sesion_id,
                        detalle={"metodo": request.method, "ruta": request.url.path[:200], "servicio": "admin"})
        raise
    request.state.actor = actor  # para auditar denegaciones
    empleados.exigir_admin_global(actor)
    return actor


AdminDep = Annotated[Actor, Depends(obtener_admin)]
FactoryDep = Annotated[sessionmaker[Session], Depends(obtener_session_factory)]
SettingsDep = Annotated[Settings, Depends(obtener_settings)]


def obtener_gestor(request: Request) -> GestorIdentidades:
    return request.app.state.gestor_identidades


GestorDep = Annotated[GestorIdentidades, Depends(obtener_gestor)]


def _leer(datos: empleados.EmpleadoDatos) -> EmpleadoLeer:
    return EmpleadoLeer(**datos.__dict__)


def _pendiente(factory: sessionmaker[Session], actor: Actor, operacion: str, usuario_id: int, uid: str) -> None:
    """PostgreSQL ya quedó en el estado seguro; Identity Platform no."""
    log.error("Identity Platform sin sincronizar tras %s (usuario %s)", operacion, usuario_id)
    auditar_aparte(factory, actor=actor, resultado=RESULTADO_RECHAZO, operacion="IDENTIDAD_SINCRONIZACION_PENDIENTE",
                   entidad="usuario", entidad_id=usuario_id, detalle={"uid": uid, "operacion": operacion})


# ----------------------------------------------------------------- rutas

router = APIRouter(prefix="/empleados", tags=["empleados"])


@router.get("", response_model=list[EmpleadoLeer])
def listar(_actor: AdminDep, factory: FactoryDep) -> list[EmpleadoLeer]:
    with factory() as session:
        return [_leer(e) for e in empleados.listar(session)]


@router.post("", status_code=201, response_model=EmpleadoLeer)
def crear(datos: EmpleadoCrear, actor: AdminDep, factory: FactoryDep, settings: SettingsDep,
          gestor: GestorDep) -> EmpleadoLeer:
    """1) Validación en PostgreSQL; 2) cuenta en Identity Platform; 3) alta en
    PostgreSQL. Si 3 falla se elimina la cuenta (compensación); si la
    compensación falla se audita la inconsistencia. Una cuenta sin fila en
    PostgreSQL no obtiene sesión (fallo cerrado)."""
    with factory() as session:
        empleados.validar_asignacion(session, datos.rol, datos.sede_id)
    uid = gestor.crear_usuario(datos.email, datos.nombre_visible)
    try:
        creado = ejecutar_transaccion(
            factory, lambda s: empleados.registrar(s, actor, uid=uid, nombre_visible=datos.nombre_visible,
                                                   rol=datos.rol, sede_id=datos.sede_id),
            reintentos_interbloqueo=settings.reintentos_interbloqueo)
    except Exception:
        try:
            gestor.eliminar_usuario(uid)
        except Exception:  # noqa: BLE001
            log.error("No se pudo revertir la cuenta creada en Identity Platform")
            auditar_aparte(factory, actor=actor, resultado=RESULTADO_RECHAZO,
                           operacion="EMPLEADO_CREACION_INCONSISTENTE", entidad="usuario",
                           detalle={"uid": uid, "pendiente": "ELIMINAR_CUENTA_IDENTITY_PLATFORM"})
            raise IdentidadNoSincronizada("La cuenta quedó creada en Identity Platform sin empleado en "
                                          "StockAlert; no tiene acceso. Requiere conciliación.") from None
        auditar_aparte(factory, actor=actor, resultado=RESULTADO_RECHAZO, operacion="EMPLEADO_CREACION_REVERTIDA",
                       entidad="usuario", detalle={"uid": uid})
        raise
    return _leer(creado)


@router.put("/{usuario_id}/rol", response_model=EmpleadoLeer)
def cambiar_rol(usuario_id: int, datos: AsignacionCambiar, actor: AdminDep, factory: FactoryDep,
                settings: SettingsDep) -> EmpleadoLeer:
    return _leer(ejecutar_transaccion(
        factory, lambda s: empleados.cambiar_asignacion(s, actor, usuario_id, rol=datos.rol, sede_id=datos.sede_id),
        reintentos_interbloqueo=settings.reintentos_interbloqueo))


@router.post("/{usuario_id}/desactivacion", response_model=EmpleadoLeer)
def desactivar(usuario_id: int, actor: AdminDep, factory: FactoryDep, settings: SettingsDep,
               gestor: GestorDep) -> EmpleadoLeer:
    """PostgreSQL primero (bloquea el acceso y revoca sesiones al instante);
    después Identity Platform (cuenta deshabilitada y tokens revocados).
    Idempotente: si Identity Platform falla, se reintenta."""
    datos = ejecutar_transaccion(factory, lambda s: empleados.cambiar_estado(s, actor, usuario_id, activo=False),
                                 reintentos_interbloqueo=settings.reintentos_interbloqueo)
    try:
        gestor.establecer_habilitado(datos.uid, False)
        gestor.revocar_tokens(datos.uid)
    except Exception:  # noqa: BLE001
        _pendiente(factory, actor, "DESACTIVACION", datos.id, datos.uid)
        raise IdentidadNoSincronizada("El acceso ya está bloqueado en StockAlert; reintente para "
                                      "deshabilitar la cuenta en Identity Platform.") from None
    return _leer(datos)


@router.post("/{usuario_id}/activacion", response_model=EmpleadoLeer)
def activar(usuario_id: int, actor: AdminDep, factory: FactoryDep, settings: SettingsDep,
            gestor: GestorDep) -> EmpleadoLeer:
    """Identity Platform primero: si después falla PostgreSQL, el empleado
    sigue sin acceso (fallo cerrado)."""
    with factory() as session:
        objetivo = empleados.obtener(session, usuario_id)
    gestor.establecer_habilitado(objetivo.uid, True)
    return _leer(ejecutar_transaccion(
        factory, lambda s: empleados.cambiar_estado(s, actor, usuario_id, activo=True),
        reintentos_interbloqueo=settings.reintentos_interbloqueo))


@router.post("/{usuario_id}/recuperacion-totp", response_model=EmpleadoLeer)
def recuperar_totp(usuario_id: int, datos: RecuperacionTotp, actor: AdminDep, factory: FactoryDep,
                   settings: SettingsDep, gestor: GestorDep) -> EmpleadoLeer:
    """Recuperación controlada (sin bypass de MFA):
    1. Otro administrador verifica la identidad fuera de banda (constancia auditada).
    2. PostgreSQL: se revocan todas las sesiones.
    3. Identity Platform: tokens revocados, contraseña sustituida por un valor
       aleatorio desconocido y factores retirados.
    4. El empleado restablece su contraseña por correo e inscribe un TOTP nuevo;
       hasta entonces la API le responde 403 MFA_REQUERIDO."""
    objetivo = ejecutar_transaccion(
        factory, lambda s: empleados.iniciar_recuperacion_totp(s, actor, usuario_id, metodo=datos.metodo,
                                                               referencia=datos.referencia),
        reintentos_interbloqueo=settings.reintentos_interbloqueo)
    try:
        gestor.revocar_tokens(objetivo.uid)
        gestor.invalidar_contrasena(objetivo.uid)
        gestor.eliminar_segundos_factores(objetivo.uid)
    except Exception:  # noqa: BLE001
        _pendiente(factory, actor, "RECUPERACION_TOTP", objetivo.id, objetivo.uid)
        raise IdentidadNoSincronizada("Sesiones revocadas en StockAlert; reintente para completar la "
                                      "recuperación en Identity Platform.") from None
    auditar_aparte(factory, actor=actor, operacion="RECUPERACION_TOTP_COMPLETADA", entidad="usuario",
                   entidad_id=objetivo.id, detalle={"uid": objetivo.uid})
    return _leer(objetivo)


def create_admin_app(settings: Settings | None = None, *, gestor: GestorIdentidades | None = None) -> FastAPI:
    settings = settings or get_settings()
    gestor = exigir_gestor_operativo(settings, gestor)
    app = FastAPI(title="StockAlert Cloud — administración privada", version="0.1.0",
                  docs_url=None, redoc_url=None, openapi_url=None)
    engine = crear_engine(settings)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = crear_session_factory(engine)
    app.state.gestor_identidades = gestor
    registrar_manejadores(app)

    @app.get("/salud")
    def salud() -> dict[str, str]:
        with engine.connect() as conexion:
            conexion.execute(text("SELECT 1"))
        return {"estado": "ok"}

    app.include_router(router)
    return app
