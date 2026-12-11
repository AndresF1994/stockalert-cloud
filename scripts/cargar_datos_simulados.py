"""Carga de datos COMPLETAMENTE FICTICIOS para desarrollo y demostración.

Uso:
    python -m scripts.cargar_datos_simulados                      # local: crea usuarios dev-*
    python -m scripts.cargar_datos_simulados --admin-uid UID      # demo real (p. ej. GCP)
    python -m scripts.cargar_datos_simulados [--admin-uid UID] --diagnostico

- Inventario ficticio fijo: 3 sedes, 7 medicamentos (7 presentaciones),
  10 lotes y 17 existencias, con casos vigentes, próximos a vencer, vencidos,
  agotados y un bloqueo.
- Modo local (sin --admin-uid): además crea los usuarios simulados `dev-*`
  (sin contraseña, para AUTH_MODE=dev) y unos umbrales de stock mínimo de
  ejemplo. Se rechaza en un entorno cloud.
- Modo administrador real (--admin-uid): NO crea usuarios. Los movimientos
  iniciales y el bloqueo se atribuyen a un administrador global que ya debe
  existir y estar activo en PostgreSQL (alta inicial: docs/fase3-iam-despliegue.md
  §8 paso 7). No inventa umbrales de stock mínimo (F4-1): los fija el
  administrador desde la aplicación. La carga queda auditada.
- Prevalidación antes de escribir: estado de la base (VACIA, COMPLETA,
  ALTERADA, PARCIAL o CONFLICTO) y administrador. Solo se carga sobre una base
  VACIA. COMPLETA exige conteos Y contenido de una carga íntegra (cantidades,
  reservadas, bloqueos, vencimientos relativos, catálogo, movimientos, sin
  reservas); si la demo ya se usó, queda ALTERADA y nunca se recarga.
- En un entorno cloud la escritura exige --confirmar-carga. El Cloud Run Job
  usa `python -m scripts.carga_demo` (docs/carga-demo-gcp.md).
- Idempotente: si los datos ficticios ya están completos, no hace nada. Todo
  se escribe en una única transacción con un bloqueo consultivo, de modo que
  dos ejecuciones simultáneas no duplican la carga.
- Una carga PARCIAL (o datos ajenos) se detecta y se rechaza sin escribir
  nada: requiere revisión manual.
- --diagnostico: solo lecturas, en una transacción READ ONLY.
- Las fechas de vencimiento se calculan respecto a "hoy" en la zona horaria
  configurada (CHAIN_TIMEZONE).
"""

import argparse
import sys
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.config import es_entorno_cloud, get_settings
from app.db.session import crear_engine, crear_session_factory
from app.models import (
    AsignacionRol,
    BloqueoExistencia,
    Existencia,
    Fabricante,
    Lote,
    Medicamento,
    Movimiento,
    MovimientoDetalle,
    Presentacion,
    Reserva,
    Sede,
    StockMinimo,
    Usuario,
)
from app.models.inventario import ACCION_BLOQUEO, TIPO_ENTRADA, TIPO_SALIDA
from app.models.seguridad import ROL_ADMINISTRADOR, ROL_OPERADOR
from app.services.registro import auditar
from app.services.reloj import reloj_bd
from app.services.transaccion import ejecutar_transaccion

OBSERVACION = "Carga inicial de datos simulados"
PREFIJO_USUARIO_DEV = "dev-"
PREFIJO_REGISTRO = "SIM-"
CLAVE_BLOQUEO_CONSULTIVO = "stockalert.cargar_datos_simulados"

ESTADO_VACIA = "VACIA"
ESTADO_COMPLETA = "COMPLETA"
ESTADO_PARCIAL = "PARCIAL"
ESTADO_ALTERADA = "ALTERADA"
ESTADO_CONFLICTO = "CONFLICTO"

SEDES = [("CENTRO", "Droguería Centro"), ("NORTE", "Droguería Norte"), ("SUR", "Droguería Sur")]

USUARIOS_DEV = [
    ("dev-admin", "Administración (simulado)", ROL_ADMINISTRADOR, None),
    ("dev-op-centro", "Operación Centro (simulado)", ROL_OPERADOR, "CENTRO"),
    ("dev-op-norte", "Operación Norte (simulado)", ROL_OPERADOR, "NORTE"),
    ("dev-op-sur", "Operación Sur (simulado)", ROL_OPERADOR, "SUR"),
]

FABRICANTES = [
    ("ALFA", "Laboratorios Ficticios Alfa"),
    ("BETA", "Farmacéutica Demo Beta"),
    ("GAMMA", "Genéricos Simulados Gamma"),
]

CATALOGO = [
    # clave, medicamento, principio, descripción, forma, concentración, unidad, banderas
    ("ACE", "Acetaminofén", "Acetaminofén", "Tableta 500 mg x 10", "Tableta", "500 mg", "caja", {}),
    ("IBU", "Ibuprofeno", "Ibuprofeno", "Tableta 400 mg x 10", "Tableta", "400 mg", "caja", {}),
    ("AMX", "Amoxicilina", "Amoxicilina", "Cápsula 500 mg x 12", "Cápsula", "500 mg", "caja",
     {"requiere_formula": True}),
    ("LOR", "Loratadina", "Loratadina", "Tableta 10 mg x 10", "Tableta", "10 mg", "caja", {}),
    ("INS", "Insulina glargina", "Insulina glargina", "Pluma 100 UI/mL x 3 mL", "Solución inyectable",
     "100 UI/mL", "pluma", {"requiere_formula": True, "cadena_frio": True}),
    ("CLZ", "Clonazepam", "Clonazepam", "Tableta 2 mg x 30", "Tableta", "2 mg", "caja",
     {"control_especial": True, "requiere_formula": True}),
    ("SRO", "Sales de rehidratación oral", "Sales de rehidratación oral", "Sobre 27,9 g", "Polvo",
     "27,9 g", "sobre", {}),
]

LOTES = [
    # clave lote, presentación, fabricante, días hasta vencer
    ("ACE-A1", "ACE", "ALFA", 400),
    ("ACE-B2", "ACE", "BETA", 60),
    ("ACE-V0", "ACE", "ALFA", -15),   # vencido
    ("IBU-G1", "IBU", "GAMMA", 300),
    ("AMX-A1", "AMX", "ALFA", 200),
    ("LOR-B1", "LOR", "BETA", 500),
    ("LOR-B2", "LOR", "BETA", 20),    # próximo a vencer; bloqueado en Sur
    ("INS-A1", "INS", "ALFA", 120),
    ("CLZ-G1", "CLZ", "GAMMA", 365),  # control especial: sin existencias (PN-09)
    ("SRO-B1", "SRO", "BETA", 700),
]

# Inventarios distintos por sede. Cantidad 0 => agotado (entrada y salida).
INVENTARIO = {
    "CENTRO": {"ACE-A1": 120, "ACE-B2": 30, "ACE-V0": 8, "IBU-G1": 0, "AMX-A1": 40,
               "LOR-B1": 25, "INS-A1": 6, "SRO-B1": 50},
    "NORTE": {"ACE-A1": 15, "IBU-G1": 60, "LOR-B1": 10, "SRO-B1": 0},
    "SUR": {"ACE-B2": 45, "IBU-G1": 12, "AMX-A1": 22, "LOR-B2": 18, "INS-A1": 0},
}

# PN-03: mínimos de ejemplo, solo en modo local (en modo real no se inventan umbrales).
UMBRALES_LOCALES = [("CENTRO", "ACE", 50), ("NORTE", "ACE", 30), ("SUR", "IBU", 20)]

ESPERADO = {
    "sede": len(SEDES),
    "fabricante": len(FABRICANTES),
    "medicamento": len(CATALOGO),
    "presentacion": len(CATALOGO),
    "lote": len(LOTES),
    "existencia": sum(len(lineas) for lineas in INVENTARIO.values()),
}
# Una entrada por sede y una salida por sede con agotados; un detalle por línea.
AGOTADAS = sum(1 for lineas in INVENTARIO.values() for c in lineas.values() if c == 0)
SEDES_CON_AGOTADOS = sum(1 for lineas in INVENTARIO.values() if any(c == 0 for c in lineas.values()))
MOVIMIENTOS_ESPERADOS = {TIPO_ENTRADA: len(INVENTARIO), TIPO_SALIDA: SEDES_CON_AGOTADOS}
DETALLES_ESPERADOS = ESPERADO["existencia"] + AGOTADAS
EXISTENCIA_BLOQUEADA = ("SUR", "LOR-B2")
MAX_DIFERENCIAS = 20


class CargaRechazada(Exception):
    """La prevalidación impide cargar; no se ha escrito nada."""


@dataclass
class Resumen:
    creado: bool
    sedes: int = 0
    lotes: int = 0
    existencias: int = 0


@dataclass
class Diagnostico:
    estado: str
    totales: dict[str, int]
    simulados: dict[str, int]
    usuarios_dev: int
    admin_uid: str | None = None
    admin_id: int | None = None
    problemas: list[str] = field(default_factory=list)
    diferencias: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)

    @property
    def completa(self) -> bool:
        return self.estado == ESTADO_COMPLETA and not self.problemas

    @property
    def puede_cargar(self) -> bool:
        return self.estado == ESTADO_VACIA and not self.problemas

    def lineas(self) -> list[str]:
        modo = f"administrador real ({self.admin_uid})" if self.admin_uid else "local con usuarios dev-*"
        salida = [f"Modo: {modo}", f"Estado de la base: {self.estado}"]
        for tabla, esperado in ESPERADO.items():
            salida.append(f"  {tabla}: {self.totales[tabla]} en total, {self.simulados[tabla]} "
                          f"ficticios de {esperado} esperados")
        salida.append(f"  usuarios dev-*: {self.usuarios_dev}")
        salida.append(f"  movimiento: {self.totales['movimiento']} en total; "
                      f"reserva: {self.totales['reserva']} en total")
        salida += [f"Diferencia: {d}" for d in self.diferencias]
        salida += [f"Aviso: {a}" for a in self.avisos]
        salida += [f"Problema: {p}" for p in self.problemas]
        return salida


def _contar(session: Session, consulta) -> int:
    return int(session.execute(consulta).scalar_one())


def _validar_admin(session: Session, admin_uid: str, problemas: list[str]) -> int | None:
    """El administrador real debe existir, estar activo y ser administrador global."""
    if admin_uid.strip() != admin_uid or not admin_uid:
        problemas.append("El uid del administrador está vacío o tiene espacios.")
        return None
    if admin_uid.startswith(PREFIJO_USUARIO_DEV):
        problemas.append(f"El uid del administrador real no puede empezar por '{PREFIJO_USUARIO_DEV}'.")
        return None
    usuario = session.execute(select(Usuario).where(Usuario.uid_externo == admin_uid)).scalar_one_or_none()
    if usuario is None:
        problemas.append("El administrador no existe en PostgreSQL: inicialízalo antes de cargar.")
        return None
    if not usuario.activo:
        problemas.append("El administrador indicado está inactivo.")
        return None
    roles = session.execute(select(AsignacionRol).where(AsignacionRol.usuario_id == usuario.id)).scalars().all()
    if not any(a.rol == ROL_ADMINISTRADOR and a.sede_id is None for a in roles):
        problemas.append("El usuario indicado no es administrador global.")
        return None
    return usuario.id


def _comparar_contenido(session: Session) -> tuple[list[str], set[int]]:
    """Compara el contenido con el de una carga íntegra recién hecha. Los
    vencimientos se comparan por su desfase relativo, porque dependen del día
    de la carga. Solo lecturas."""
    dif: list[str] = []
    sedes = {s.codigo: s for s in session.execute(select(Sede)).scalars()}
    for codigo, nombre in SEDES:
        sede = sedes.get(codigo)
        if sede is None or sede.nombre != nombre or not sede.activa:
            dif.append(f"sede {codigo}: nombre o estado distinto")

    fabricantes = {f.id: f.nombre for f in session.execute(select(Fabricante)).scalars()}
    medicamentos = {m.id: m for m in session.execute(select(Medicamento)).scalars()}
    presentaciones = {p.registro_sanitario: p for p in session.execute(select(Presentacion)).scalars()}
    for clave, nombre, principio, descripcion, forma, concentracion, unidad, banderas in CATALOGO:
        p = presentaciones.get(f"{PREFIJO_REGISTRO}{clave}-0001")
        m = medicamentos.get(p.medicamento_id) if p else None
        esperado = (nombre, principio, descripcion, forma, concentracion, unidad, True,
                    banderas.get("control_especial", False), banderas.get("requiere_formula", False),
                    banderas.get("cadena_frio", False))
        actual = None if p is None or m is None else (
            m.nombre, m.principio_activo, p.descripcion, p.forma_farmaceutica, p.concentracion, p.unidad,
            p.activa, p.control_especial, p.requiere_formula, p.cadena_frio)
        if actual != esperado:
            dif.append(f"presentación {clave}: catálogo, banderas regulatorias o estado distinto")

    registro_de = {p.id: r for r, p in presentaciones.items()}
    nombre_fab = dict(FABRICANTES)
    lotes = {lote.numero: lote for lote in session.execute(select(Lote)).scalars()}
    bases = set()
    for numero, pres, fab, dias in LOTES:
        lote = lotes.get(numero)
        if (lote is None or registro_de.get(lote.presentacion_id) != f"{PREFIJO_REGISTRO}{pres}-0001"
                or fabricantes.get(lote.fabricante_id) != nombre_fab[fab]):
            dif.append(f"lote {numero}: presentación o fabricante distinto")
            continue
        bases.add(lote.fecha_vencimiento - timedelta(days=dias))
    if len(bases) > 1:
        dif.append("vencimientos: no conservan los desfases de la carga (algún lote se modificó)")

    codigo_sede = {s.id: c for c, s in sedes.items()}
    numero_lote = {lote.id: n for n, lote in lotes.items()}
    existencias = {(codigo_sede.get(e.sede_id), numero_lote.get(e.lote_id)): e
                   for e in session.execute(select(Existencia)).scalars()}
    for codigo, lineas in INVENTARIO.items():
        for numero, cantidad in lineas.items():
            e = existencias.get((codigo, numero))
            esperado_ex = (cantidad, 0, (codigo, numero) == EXISTENCIA_BLOQUEADA)
            if e is None or (e.cantidad_fisica, e.cantidad_reservada, e.bloqueada) != esperado_ex:
                dif.append(f"existencia {codigo}/{numero}: cantidad física, reservada o bloqueo distinto")

    movimientos = session.execute(select(Movimiento.tipo_codigo, Movimiento.observacion, Movimiento.usuario_id)
                                  ).all()
    por_tipo: dict[str, int] = {}
    for tipo, observacion, _ in movimientos:
        por_tipo[tipo] = por_tipo.get(tipo, 0) + 1
        if not (observacion or "").startswith(OBSERVACION):
            dif.append("movimientos: hay movimientos posteriores a la carga")
            break
    if por_tipo != MOVIMIENTOS_ESPERADOS:
        dif.append("movimientos: tipos o número distinto del de la carga")
    if _contar(session, select(func.count()).select_from(MovimientoDetalle)) != DETALLES_ESPERADOS:
        dif.append("movimientos: número de detalles distinto del de la carga")
    usuarios = {u for *_, u in movimientos}
    bloqueos = session.execute(select(BloqueoExistencia.accion, BloqueoExistencia.usuario_id)).all()
    if [a for a, _ in bloqueos] != [ACCION_BLOQUEO] or len(usuarios) != 1 or {u for _, u in bloqueos} != usuarios:
        dif.append("trazabilidad: bloqueos o autoría de la carga distintos")
    if _contar(session, select(func.count()).select_from(Reserva)):
        dif.append("reservas: existen reservas posteriores a la carga")
    return dif, usuarios


def diagnosticar(session: Session, admin_uid: str | None = None) -> Diagnostico:
    """Prevalidación de solo lectura."""
    codigos = [c for c, _ in SEDES]
    registros = [f"{PREFIJO_REGISTRO}{clave}-0001" for clave, *_ in CATALOGO]
    nombres_fab = [n for _, n in FABRICANTES]
    numeros = [n for n, *_ in LOTES]
    pres_sim = select(Presentacion.id).where(Presentacion.registro_sanitario.in_(registros))
    lotes_sim = select(Lote.id).where(Lote.presentacion_id.in_(pres_sim), Lote.numero.in_(numeros))
    sedes_sim = select(Sede.id).where(Sede.codigo.in_(codigos))

    totales = {
        "sede": _contar(session, select(func.count()).select_from(Sede)),
        "fabricante": _contar(session, select(func.count()).select_from(Fabricante)),
        "medicamento": _contar(session, select(func.count()).select_from(Medicamento)),
        "presentacion": _contar(session, select(func.count()).select_from(Presentacion)),
        "lote": _contar(session, select(func.count()).select_from(Lote)),
        "existencia": _contar(session, select(func.count()).select_from(Existencia)),
        "movimiento": _contar(session, select(func.count()).select_from(Movimiento)),
        "reserva": _contar(session, select(func.count()).select_from(Reserva)),
    }
    simulados = {
        "sede": _contar(session, select(func.count()).select_from(Sede).where(Sede.codigo.in_(codigos))),
        "fabricante": _contar(session, select(func.count()).select_from(Fabricante)
                              .where(Fabricante.nombre.in_(nombres_fab))),
        "medicamento": _contar(session, select(func.count(func.distinct(Presentacion.medicamento_id)))
                               .where(Presentacion.registro_sanitario.in_(registros))),
        "presentacion": _contar(session, select(func.count()).select_from(Presentacion)
                                .where(Presentacion.registro_sanitario.in_(registros))),
        "lote": _contar(session, select(func.count()).select_from(Lote).where(Lote.id.in_(lotes_sim))),
        "existencia": _contar(session, select(func.count()).select_from(Existencia)
                              .where(Existencia.lote_id.in_(lotes_sim), Existencia.sede_id.in_(sedes_sim))),
    }
    usuarios_dev = _contar(session, select(func.count()).select_from(Usuario)
                           .where(Usuario.uid_externo.startswith(PREFIJO_USUARIO_DEV)))

    diferencias: list[str] = []
    usuarios_movimientos: set[int] = set()
    if all(v == 0 for v in totales.values()):
        estado = ESTADO_VACIA
    elif simulados == ESPERADO and all(totales[t] == ESPERADO[t] for t in ESPERADO):
        # Los conteos coinciden: COMPLETA solo si el contenido es el de una carga recién hecha.
        diferencias, usuarios_movimientos = _comparar_contenido(session)
        estado = ESTADO_ALTERADA if diferencias else ESTADO_COMPLETA
    elif any(simulados.values()):
        estado = ESTADO_PARCIAL
    else:
        estado = ESTADO_CONFLICTO

    problemas: list[str] = []
    if estado == ESTADO_PARCIAL:
        problemas.append("Carga parcial o datos ficticios alterados: revisión manual; no se escribe nada.")
    elif estado == ESTADO_ALTERADA:
        problemas.append("Los datos ficticios existen pero no coinciden con una carga íntegra (cantidades, "
                         "vencimientos, estados o trazabilidad): revisión manual; no se escribe nada.")
    elif estado == ESTADO_CONFLICTO:
        problemas.append("La base contiene datos que no son los ficticios: no se mezclan; no se escribe nada.")

    admin_id = None
    if admin_uid is not None:
        admin_id = _validar_admin(session, admin_uid, problemas)
    elif estado == ESTADO_VACIA and usuarios_dev:
        problemas.append("Ya existen usuarios dev-* sin inventario: carga local parcial.")
    avisos: list[str] = []
    if estado == ESTADO_COMPLETA and admin_id is not None and usuarios_movimientos != {admin_id}:
        avisos.append("La carga existente se atribuyó a otro administrador; no se modifica.")
    return Diagnostico(estado, totales, simulados, usuarios_dev, admin_uid, admin_id, problemas,
                       diferencias[:MAX_DIFERENCIAS], avisos)


def cargar(session: Session, zona: str, *, admin_uid: str | None = None) -> Resumen:
    """Carga en la transacción del llamador. Sin admin_uid, modo local con
    usuarios dev-*; con admin_uid, administrador real existente y sin usuarios.
    Lanza CargaRechazada (antes de escribir) si la prevalidación falla."""
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:clave))"),
                    {"clave": CLAVE_BLOQUEO_CONSULTIVO})
    diagnostico = diagnosticar(session, admin_uid)
    if diagnostico.completa:
        return Resumen(creado=False)
    if not diagnostico.puede_cargar:
        raise CargaRechazada("; ".join(diagnostico.problemas) or f"Estado {diagnostico.estado}.")
    hoy = reloj_bd(session, zona).hoy

    sedes = {codigo: Sede(codigo=codigo, nombre=nombre) for codigo, nombre in SEDES}
    session.add_all(sedes.values())
    session.flush()

    if admin_uid is None:
        def usuario(uid: str, nombre: str, rol: str, sede: str | None) -> Usuario:
            u = Usuario(uid_externo=uid, nombre_visible=nombre)
            session.add(u)
            session.flush()
            session.add(AsignacionRol(usuario_id=u.id, rol=rol, sede_id=sedes[sede].id if sede else None))
            return u

        creados = [usuario(*definicion) for definicion in USUARIOS_DEV]
        admin_id = creados[0].id
    else:
        assert diagnostico.admin_id is not None
        admin_id = diagnostico.admin_id

    fabricantes = {clave: Fabricante(nombre=nombre) for clave, nombre in FABRICANTES}
    session.add_all(fabricantes.values())
    session.flush()

    presentaciones: dict[str, Presentacion] = {}
    for clave, nombre, principio, descripcion, forma, concentracion, unidad, banderas in CATALOGO:
        medicamento = Medicamento(nombre=nombre, principio_activo=principio)
        session.add(medicamento)
        session.flush()
        presentacion = Presentacion(
            medicamento_id=medicamento.id, descripcion=descripcion, forma_farmaceutica=forma,
            concentracion=concentracion, unidad=unidad, registro_sanitario=f"{PREFIJO_REGISTRO}{clave}-0001",
            **banderas,
        )
        session.add(presentacion)
        presentaciones[clave] = presentacion
    session.flush()

    lotes: dict[str, Lote] = {}
    for numero, pres, fab, dias in LOTES:
        lote = Lote(presentacion_id=presentaciones[pres].id, fabricante_id=fabricantes[fab].id,
                    numero=numero, fecha_vencimiento=hoy + timedelta(days=dias))
        session.add(lote)
        lotes[numero] = lote
    session.flush()

    total_existencias = 0
    for codigo_sede, lineas in INVENTARIO.items():
        sede = sedes[codigo_sede]
        entrada = Movimiento(tipo_codigo=TIPO_ENTRADA, sede_id=sede.id, usuario_id=admin_id, observacion=OBSERVACION)
        session.add(entrada)
        session.flush()
        agotadas = []
        for numero, cantidad in lineas.items():
            inicial = cantidad if cantidad > 0 else 10
            existencia = Existencia(sede_id=sede.id, lote_id=lotes[numero].id, cantidad_fisica=inicial)
            session.add(existencia)
            session.flush()
            session.add(MovimientoDetalle(movimiento_id=entrada.id, existencia_id=existencia.id,
                                          cantidad=inicial, fisica_resultante=inicial))
            total_existencias += 1
            if cantidad == 0:
                agotadas.append(existencia)
        if agotadas:
            salida = Movimiento(tipo_codigo=TIPO_SALIDA, sede_id=sede.id, usuario_id=admin_id,
                                observacion=f"{OBSERVACION} (agotado)")
            session.add(salida)
            session.flush()
            for existencia in agotadas:
                session.add(MovimientoDetalle(movimiento_id=salida.id, existencia_id=existencia.id,
                                              cantidad=existencia.cantidad_fisica, fisica_resultante=0))
                existencia.cantidad_fisica = 0
    session.flush()

    bloqueada = session.execute(
        select(Existencia).where(Existencia.sede_id == sedes["SUR"].id, Existencia.lote_id == lotes["LOR-B2"].id)
    ).scalar_one()
    bloqueada.bloqueada = True
    session.add(BloqueoExistencia(existencia_id=bloqueada.id, accion=ACCION_BLOQUEO,
                                  motivo="Simulación: empaque dañado en recepción", usuario_id=admin_id))

    if admin_uid is None:
        for sede, pres, minimo in UMBRALES_LOCALES:
            session.add(StockMinimo(sede_id=sedes[sede].id, presentacion_id=presentaciones[pres].id,
                                    cantidad_minima=minimo))
    else:
        auditar(session, actor=None, usuario_id=admin_id, operacion="CARGA_DATOS_SIMULADOS", entidad="carga",
                detalle={"sedes": len(sedes), "lotes": len(lotes), "existencias": total_existencias})
    session.flush()
    return Resumen(creado=True, sedes=len(sedes), lotes=len(lotes), existencias=total_existencias)


def _argumentos(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Carga de inventario ficticio de demostración.")
    parser.add_argument("--admin-uid", help="uid de Identity Platform de un administrador global ya existente; "
                                            "obligatorio en un entorno cloud")
    parser.add_argument("--diagnostico", action="store_true", help="solo prevalidación, sin escrituras")
    parser.add_argument("--confirmar-carga", action="store_true",
                        help="obligatorio para escribir en un entorno cloud (sin él, solo --diagnostico)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, *, exigir_admin: bool = False) -> int:
    """exigir_admin: el punto de entrada del Cloud Run Job (scripts.carga_demo)
    nunca admite el modo local, aunque no detecte un entorno cloud."""
    args = _argumentos(argv)
    settings = get_settings()
    en_nube = es_entorno_cloud(settings)
    if (en_nube or exigir_admin) and args.admin_uid is None:
        print("En un entorno cloud no se crean usuarios dev-*: indica --admin-uid.", file=sys.stderr)
        return 2
    if en_nube and not args.diagnostico and not args.confirmar_carga:
        print("En un entorno cloud la escritura exige --confirmar-carga (ejecuta antes --diagnostico).",
              file=sys.stderr)
        return 2
    engine = crear_engine(settings)
    try:
        factory = crear_session_factory(engine)
        if args.diagnostico:
            with factory() as session:
                session.execute(text("SET TRANSACTION READ ONLY"))
                diagnostico = diagnosticar(session, args.admin_uid)
                session.rollback()
            print("\n".join(diagnostico.lineas()))
            if diagnostico.puede_cargar:
                veredicto = "apto para cargar."
            elif diagnostico.completa:
                veredicto = "la carga íntegra ya existe; no hay nada que hacer."
            else:
                veredicto = "NO apto."
            print(f"Diagnóstico sin escrituras: {veredicto}")
            return 0 if diagnostico.puede_cargar or diagnostico.completa else 2
        try:
            resumen = ejecutar_transaccion(factory, lambda s: cargar(s, settings.chain_timezone,
                                                                     admin_uid=args.admin_uid))
        except CargaRechazada as error:
            print(f"Carga rechazada, sin escrituras: {error}", file=sys.stderr)
            return 2
    finally:
        engine.dispose()
    if resumen.creado:
        print(f"Datos simulados cargados: {resumen.sedes} sedes, {resumen.lotes} lotes, "
              f"{resumen.existencias} existencias.")
    else:
        print("Los datos simulados ya estaban cargados; no se hizo nada.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
