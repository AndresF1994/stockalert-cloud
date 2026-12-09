"""Servicios de sedes y catálogo compartido."""

from datetime import date

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Fabricante, Lote, Medicamento, Presentacion, Reserva, Sede
from app.models.reservas import ESTADO_ACTIVA
from app.models.soporte import RESULTADO_RECHAZO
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
    SedeLeer,
)
from app.services.autorizacion import Actor, exigir_admin_provisional
from app.services.errores import (
    Conflicto,
    LoteInconsistente,
    NoEncontrado,
    PermisoDenegado,
    ReglaNegocio,
)
from app.services.registro import auditar
from app.services.reloj import Reloj

# ---------------------------------------------------------------- sedes


def listar_sedes(session: Session) -> list[SedeLeer]:
    sedes = session.execute(select(Sede).order_by(Sede.id)).scalars()
    return [SedeLeer.model_validate(s) for s in sedes]


def obtener_sede(session: Session, sede_id: int, *, exigir_activa: bool = False) -> Sede:
    sede = session.get(Sede, sede_id)
    if sede is None:
        raise NoEncontrado("Sede no encontrada.", detalle={"sede_id": sede_id})
    if exigir_activa and not sede.activa:
        raise ReglaNegocio("La sede no está activa.", detalle={"sede_id": sede_id})
    return sede


# ---------------------------------------------------------------- fabricantes


def crear_fabricante(session: Session, actor: Actor, datos: FabricanteCrear) -> FabricanteLeer:
    exigir_admin_provisional(actor, "administrar el catálogo")
    if session.execute(select(Fabricante.id).where(Fabricante.nombre == datos.nombre)).first():
        raise Conflicto("Ya existe un fabricante con ese nombre.")
    fabricante = Fabricante(nombre=datos.nombre)
    session.add(fabricante)
    session.flush()
    auditar(session, actor=actor, operacion="CREAR_FABRICANTE", entidad="fabricante",
            entidad_id=fabricante.id, detalle={"nombre": fabricante.nombre})
    session.refresh(fabricante)
    return FabricanteLeer.model_validate(fabricante)


def listar_fabricantes(session: Session) -> list[FabricanteLeer]:
    filas = session.execute(select(Fabricante).order_by(Fabricante.nombre)).scalars()
    return [FabricanteLeer.model_validate(f) for f in filas]


# ---------------------------------------------------------------- medicamentos


def crear_medicamento(session: Session, actor: Actor, datos: MedicamentoCrear) -> MedicamentoLeer:
    exigir_admin_provisional(actor, "administrar el catálogo")
    if session.execute(select(Medicamento.id).where(Medicamento.nombre == datos.nombre)).first():
        raise Conflicto("Ya existe un medicamento con ese nombre.")
    medicamento = Medicamento(nombre=datos.nombre, principio_activo=datos.principio_activo)
    session.add(medicamento)
    session.flush()
    auditar(session, actor=actor, operacion="CREAR_MEDICAMENTO", entidad="medicamento",
            entidad_id=medicamento.id, detalle=datos.model_dump())
    session.refresh(medicamento)
    return MedicamentoLeer.model_validate(medicamento)


def listar_medicamentos(session: Session, texto: str | None = None) -> list[MedicamentoLeer]:
    consulta = select(Medicamento).order_by(Medicamento.nombre)
    if texto:
        patron = f"%{texto.strip()}%"
        consulta = consulta.where(
            Medicamento.nombre.ilike(patron) | Medicamento.principio_activo.ilike(patron)
        )
    return [MedicamentoLeer.model_validate(m) for m in session.execute(consulta).scalars()]


def obtener_medicamento(session: Session, medicamento_id: int) -> MedicamentoLeer:
    medicamento = session.get(Medicamento, medicamento_id)
    if medicamento is None:
        raise NoEncontrado("Medicamento no encontrado.", detalle={"medicamento_id": medicamento_id})
    return MedicamentoLeer.model_validate(medicamento)


# ---------------------------------------------------------------- presentaciones


def crear_presentacion(session: Session, actor: Actor, datos: PresentacionCrear) -> PresentacionLeer:
    exigir_admin_provisional(actor, "administrar el catálogo")
    if session.get(Medicamento, datos.medicamento_id) is None:
        raise NoEncontrado("Medicamento no encontrado.", detalle={"medicamento_id": datos.medicamento_id})
    duplicada = session.execute(
        select(Presentacion.id).where(
            Presentacion.medicamento_id == datos.medicamento_id,
            Presentacion.descripcion == datos.descripcion,
        )
    ).first()
    if duplicada:
        raise Conflicto("Ya existe esa presentación para el medicamento.")
    presentacion = Presentacion(**datos.model_dump())
    session.add(presentacion)
    session.flush()
    auditar(session, actor=actor, operacion="CREAR_PRESENTACION", entidad="presentacion",
            entidad_id=presentacion.id, detalle=datos.model_dump())
    session.refresh(presentacion)
    return PresentacionLeer.model_validate(presentacion)


def listar_presentaciones(session: Session, medicamento_id: int | None = None) -> list[PresentacionLeer]:
    consulta = select(Presentacion).order_by(Presentacion.id)
    if medicamento_id is not None:
        consulta = consulta.where(Presentacion.medicamento_id == medicamento_id)
    return [PresentacionLeer.model_validate(p) for p in session.execute(consulta).scalars()]


def obtener_presentacion(
    session: Session, presentacion_id: int, *, bloqueo_compartido: bool = False
) -> Presentacion:
    """Con bloqueo_compartido (FOR SHARE) la presentación no puede desactivarse
    hasta que termine la transacción (usado al crear reservas)."""
    if bloqueo_compartido:
        presentacion = session.execute(
            select(Presentacion)
            .where(Presentacion.id == presentacion_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
    else:
        presentacion = session.get(Presentacion, presentacion_id)
    if presentacion is None:
        raise NoEncontrado("Presentación no encontrada.", detalle={"presentacion_id": presentacion_id})
    return presentacion


def _exigir_sin_control_especial(presentacion: Presentacion) -> None:
    """PN-09 (APROBADO): control especial fuera de todos los flujos operativos."""
    if presentacion.control_especial:
        raise ReglaNegocio(
            "Los medicamentos de control especial están excluidos de las operaciones del MVP (PN-09).",
            detalle={"presentacion_id": presentacion.id},
        )


def exigir_presentacion_operable(presentacion: Presentacion) -> None:
    """Entradas: presentación activa y sin control especial."""
    if not presentacion.activa:
        raise ReglaNegocio("La presentación no está activa.", detalle={"presentacion_id": presentacion.id})
    _exigir_sin_control_especial(presentacion)


def es_vendible(presentacion: Presentacion) -> bool:
    """Única definición de presentación vendible y reservable: activa, sin control
    especial (PN-09) y sin cadena de frío (PN-09.P1, APROBADO 2026-12-08)."""
    return presentacion.activa and not presentacion.control_especial and not presentacion.cadena_frio


def exigir_presentacion_vendible(presentacion: Presentacion) -> None:
    """Salidas y nuevas reservas."""
    exigir_presentacion_operable(presentacion)
    if presentacion.cadena_frio:
        raise ReglaNegocio(
            "Las presentaciones con cadena de frío están excluidas de ventas y nuevas reservas en el MVP.",
            detalle={"presentacion_id": presentacion.id},
        )


def exigir_presentacion_ajustable(presentacion: Presentacion, cantidad: int) -> None:
    """PN-08.P1 (APROBADO 2026-12-08): en presentaciones inactivas solo se admiten
    ajustes negativos. Control especial sigue excluido de todo (PN-09)."""
    _exigir_sin_control_especial(presentacion)
    if not presentacion.activa and cantidad > 0:
        raise ReglaNegocio(
            "En una presentación inactiva solo se admiten ajustes negativos.",
            detalle={"presentacion_id": presentacion.id},
        )


def desactivar_presentacion(session: Session, actor: Actor, presentacion_id: int, motivo: str) -> PresentacionLeer:
    """Desactiva una presentación (APROBADO 2026-12-08). No elimina existencias,
    movimientos ni historial. Se rechaza mientras haya reservas ACTIVAS: deben
    resolverse antes (entregar, cancelar o expirar).

    Concurrencia: FOR UPDATE sobre la presentación. crear_reserva toma FOR SHARE
    sobre la misma fila, así que una reserva en curso hace esperar a la
    desactivación (y luego se ve como ACTIVA), o la reserva espera y encuentra la
    presentación inactiva. Sin endpoint por ahora: los permisos de catálogo
    siguen pendientes (PN-02.P1), por eso se restringe al administrador."""
    exigir_admin_provisional(actor, "desactivar presentaciones")
    presentacion = session.execute(
        select(Presentacion)
        .where(Presentacion.id == presentacion_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if presentacion is None:
        raise NoEncontrado("Presentación no encontrada.", detalle={"presentacion_id": presentacion_id})
    if not presentacion.activa:
        return PresentacionLeer.model_validate(presentacion)  # idempotente
    activas = session.execute(
        select(Reserva.id)
        .where(Reserva.presentacion_id == presentacion_id, Reserva.estado == ESTADO_ACTIVA)
        .order_by(Reserva.id)
    ).scalars().all()
    if activas:
        raise Conflicto(
            "La presentación tiene reservas activas; deben resolverse antes de desactivarla.",
            detalle={"presentacion_id": presentacion_id, "reservas_activas": list(activas)},
        )
    presentacion.activa = False
    auditar(session, actor=actor, operacion="DESACTIVAR_PRESENTACION", entidad="presentacion",
            entidad_id=presentacion.id, detalle={"motivo": motivo})
    session.flush()
    return PresentacionLeer.model_validate(presentacion)


# ---------------------------------------------------------------- lotes


def _lote_leer(lote: Lote, reloj: Reloj | None) -> LoteLeer:
    leido = LoteLeer.model_validate(lote)
    if reloj is not None:
        leido.vencido = reloj.esta_vencido(lote.fecha_vencimiento)
    return leido


def buscar_lote(session: Session, presentacion_id: int, fabricante_id: int, numero: str) -> Lote | None:
    return session.execute(
        select(Lote).where(
            Lote.presentacion_id == presentacion_id,
            Lote.fabricante_id == fabricante_id,
            Lote.numero == numero,
        )
    ).scalar_one_or_none()


def rechazar_lote_inconsistente(
    session: Session, actor: Actor, lote: Lote, fecha_recibida: date, sede_id: int | None
) -> None:
    """PN-07 (APROBADO): un mismo lote con otra fecha se rechaza y queda registrado.
    El registro se confirma aunque la operación se rechace (confirmar_cambios)."""
    detalle = {
        "lote_id": lote.id,
        "numero": lote.numero,
        "fecha_registrada": lote.fecha_vencimiento.isoformat(),
        "fecha_recibida": fecha_recibida.isoformat(),
    }
    auditar(session, actor=actor, operacion="LOTE_VENCIMIENTO_INCONSISTENTE", entidad="lote",
            entidad_id=lote.id, sede_id=sede_id, resultado=RESULTADO_RECHAZO, detalle=detalle)
    raise LoteInconsistente(
        "El lote ya existe con otra fecha de vencimiento. Solo el administrador puede corregirla.",
        detalle=detalle,
        confirmar_cambios=True,
    )


def obtener_o_crear_lote(
    session: Session, *, presentacion_id: int, fabricante_id: int, numero: str, fecha_vencimiento: date
) -> tuple[Lote, bool]:
    """Crea el lote si no existe. Ante una carrera con otra transacción que creó
    el mismo lote con otra fecha, se rechaza sin persistir nada."""
    nuevo_id = session.execute(
        insert(Lote)
        .values(presentacion_id=presentacion_id, fabricante_id=fabricante_id,
                numero=numero, fecha_vencimiento=fecha_vencimiento)
        .on_conflict_do_nothing(index_elements=["presentacion_id", "fabricante_id", "numero"])
        .returning(Lote.id)
    ).scalar_one_or_none()
    if nuevo_id is not None:
        return session.get_one(Lote, nuevo_id), True
    lote = buscar_lote(session, presentacion_id, fabricante_id, numero)
    assert lote is not None
    if lote.fecha_vencimiento != fecha_vencimiento:
        raise LoteInconsistente(
            "El lote fue registrado simultáneamente con otra fecha de vencimiento.",
            detalle={"lote_id": lote.id},
        )
    return lote, False


def validar_identidad_lote(session: Session, presentacion_id: int, fabricante_id: int) -> Presentacion:
    presentacion = obtener_presentacion(session, presentacion_id)
    fabricante = session.get(Fabricante, fabricante_id)
    if fabricante is None:
        raise NoEncontrado("Fabricante no encontrado.", detalle={"fabricante_id": fabricante_id})
    if not fabricante.activo:
        raise ReglaNegocio("El fabricante no está activo.", detalle={"fabricante_id": fabricante_id})
    return presentacion


def registrar_lote(session: Session, actor: Actor, reloj: Reloj, datos: LoteCrear) -> tuple[LoteLeer, bool]:
    """Registra un lote del catálogo (sin existencias). Devuelve (lote, creado)."""
    if not (actor.es_admin or actor.es_operador):
        raise ReglaNegocio("Rol no válido.")
    validar_identidad_lote(session, datos.presentacion_id, datos.fabricante_id)
    existente = buscar_lote(session, datos.presentacion_id, datos.fabricante_id, datos.numero)
    if existente is not None:
        if existente.fecha_vencimiento != datos.fecha_vencimiento:
            rechazar_lote_inconsistente(session, actor, existente, datos.fecha_vencimiento, actor.sede_id)
        return _lote_leer(existente, reloj), False
    lote, creado = obtener_o_crear_lote(
        session, presentacion_id=datos.presentacion_id, fabricante_id=datos.fabricante_id,
        numero=datos.numero, fecha_vencimiento=datos.fecha_vencimiento,
    )
    if creado:
        auditar(session, actor=actor, operacion="REGISTRAR_LOTE", entidad="lote", entidad_id=lote.id,
                detalle=datos.model_dump(mode="json"))
    return _lote_leer(lote, reloj), creado


def corregir_vencimiento(
    session: Session, actor: Actor, reloj: Reloj, lote_id: int, datos: LoteCorregirVencimiento
) -> LoteLeer:
    """PN-07: solo el administrador corrige la fecha, con auditoría."""
    if not actor.es_admin:
        raise PermisoDenegado("Solo el administrador puede corregir la fecha de vencimiento (PN-07).")
    lote = session.execute(select(Lote).where(Lote.id == lote_id).with_for_update()).scalar_one_or_none()
    if lote is None:
        raise NoEncontrado("Lote no encontrado.", detalle={"lote_id": lote_id})
    anterior = lote.fecha_vencimiento
    if anterior == datos.fecha_vencimiento:
        return _lote_leer(lote, reloj)
    lote.fecha_vencimiento = datos.fecha_vencimiento
    auditar(session, actor=actor, operacion="CORREGIR_VENCIMIENTO_LOTE", entidad="lote", entidad_id=lote.id,
            detalle={"fecha_anterior": anterior.isoformat(),
                     "fecha_nueva": datos.fecha_vencimiento.isoformat(), "motivo": datos.motivo})
    session.flush()
    return _lote_leer(lote, reloj)


def listar_lotes(session: Session, reloj: Reloj, presentacion_id: int | None = None) -> list[LoteLeer]:
    consulta = select(Lote).order_by(Lote.presentacion_id, Lote.fecha_vencimiento, Lote.id)
    if presentacion_id is not None:
        consulta = consulta.where(Lote.presentacion_id == presentacion_id)
    return [_lote_leer(l, reloj) for l in session.execute(consulta).scalars()]


def obtener_lote(session: Session, reloj: Reloj, lote_id: int) -> LoteLeer:
    lote = session.get(Lote, lote_id)
    if lote is None:
        raise NoEncontrado("Lote no encontrado.", detalle={"lote_id": lote_id})
    return _lote_leer(lote, reloj)
