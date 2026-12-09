"""Carga de datos COMPLETAMENTE FICTICIOS para desarrollo y demostración.

Uso:  python -m scripts.cargar_datos_simulados

- Idempotente: si ya existen las sedes simuladas, no hace nada.
- Las fechas de vencimiento se calculan respecto a "hoy" en la zona horaria
  configurada (CHAIN_TIMEZONE), para que siempre existan casos vigentes,
  próximos a vencer y vencidos.
- Los fabricantes y usuarios son ficticios. Los usuarios no tienen contraseña:
  en AUTH_MODE=dev se identifican con la cabecera X-Usuario-Uid.
"""

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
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
    Sede,
    StockMinimo,
    Usuario,
)
from app.models.inventario import ACCION_BLOQUEO, TIPO_ENTRADA, TIPO_SALIDA
from app.models.seguridad import ROL_ADMINISTRADOR, ROL_OPERADOR
from app.services.reloj import reloj_bd
from app.services.transaccion import ejecutar_transaccion

OBSERVACION = "Carga inicial de datos simulados"


@dataclass
class Resumen:
    creado: bool
    sedes: int = 0
    lotes: int = 0
    existencias: int = 0


def cargar(session: Session, zona: str) -> Resumen:
    if session.execute(select(Sede.id).where(Sede.codigo == "CENTRO")).first():
        return Resumen(creado=False)
    hoy = reloj_bd(session, zona).hoy

    sedes = {
        codigo: Sede(codigo=codigo, nombre=nombre)
        for codigo, nombre in [("CENTRO", "Droguería Centro"), ("NORTE", "Droguería Norte"), ("SUR", "Droguería Sur")]
    }
    session.add_all(sedes.values())
    session.flush()

    def usuario(uid: str, nombre: str, rol: str, sede: str | None) -> Usuario:
        u = Usuario(uid_externo=uid, nombre_visible=nombre)
        session.add(u)
        session.flush()
        session.add(AsignacionRol(usuario_id=u.id, rol=rol, sede_id=sedes[sede].id if sede else None))
        return u

    admin = usuario("dev-admin", "Administración (simulado)", ROL_ADMINISTRADOR, None)
    usuario("dev-op-centro", "Operación Centro (simulado)", ROL_OPERADOR, "CENTRO")
    usuario("dev-op-norte", "Operación Norte (simulado)", ROL_OPERADOR, "NORTE")
    usuario("dev-op-sur", "Operación Sur (simulado)", ROL_OPERADOR, "SUR")

    fabricantes = {
        clave: Fabricante(nombre=nombre)
        for clave, nombre in [
            ("ALFA", "Laboratorios Ficticios Alfa"),
            ("BETA", "Farmacéutica Demo Beta"),
            ("GAMMA", "Genéricos Simulados Gamma"),
        ]
    }
    session.add_all(fabricantes.values())
    session.flush()

    catalogo = [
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
    presentaciones: dict[str, Presentacion] = {}
    for clave, nombre, principio, descripcion, forma, concentracion, unidad, banderas in catalogo:
        medicamento = Medicamento(nombre=nombre, principio_activo=principio)
        session.add(medicamento)
        session.flush()
        presentacion = Presentacion(
            medicamento_id=medicamento.id, descripcion=descripcion, forma_farmaceutica=forma,
            concentracion=concentracion, unidad=unidad, registro_sanitario=f"SIM-{clave}-0001", **banderas,
        )
        session.add(presentacion)
        presentaciones[clave] = presentacion
    session.flush()

    lotes_def = [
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
    lotes: dict[str, Lote] = {}
    for numero, pres, fab, dias in lotes_def:
        lote = Lote(presentacion_id=presentaciones[pres].id, fabricante_id=fabricantes[fab].id,
                    numero=numero, fecha_vencimiento=hoy + timedelta(days=dias))
        session.add(lote)
        lotes[numero] = lote
    session.flush()

    # Inventarios distintos por sede. Cantidad 0 => agotado (entrada y salida).
    inventario = {
        "CENTRO": {"ACE-A1": 120, "ACE-B2": 30, "ACE-V0": 8, "IBU-G1": 0, "AMX-A1": 40,
                   "LOR-B1": 25, "INS-A1": 6, "SRO-B1": 50},
        "NORTE": {"ACE-A1": 15, "IBU-G1": 60, "LOR-B1": 10, "SRO-B1": 0},
        "SUR": {"ACE-B2": 45, "IBU-G1": 12, "AMX-A1": 22, "LOR-B2": 18, "INS-A1": 0},
    }
    total_existencias = 0
    for codigo_sede, lineas in inventario.items():
        sede = sedes[codigo_sede]
        entrada = Movimiento(tipo_codigo=TIPO_ENTRADA, sede_id=sede.id, usuario_id=admin.id, observacion=OBSERVACION)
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
            salida = Movimiento(tipo_codigo=TIPO_SALIDA, sede_id=sede.id, usuario_id=admin.id,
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
                                  motivo="Simulación: empaque dañado en recepción", usuario_id=admin.id))

    # PN-03: mínimos de ejemplo (la generación de alertas es de la fase 4).
    for sede, pres, minimo in [("CENTRO", "ACE", 50), ("NORTE", "ACE", 30), ("SUR", "IBU", 20)]:
        session.add(StockMinimo(sede_id=sedes[sede].id, presentacion_id=presentaciones[pres].id,
                                cantidad_minima=minimo))
    session.flush()
    return Resumen(creado=True, sedes=len(sedes), lotes=len(lotes), existencias=total_existencias)


def main() -> None:
    settings = get_settings()
    engine = crear_engine(settings)
    factory = crear_session_factory(engine)
    resumen = ejecutar_transaccion(factory, lambda s: cargar(s, settings.chain_timezone))
    if resumen.creado:
        print(f"Datos simulados cargados: {resumen.sedes} sedes, {resumen.lotes} lotes, "
              f"{resumen.existencias} existencias.")
    else:
        print("Los datos simulados ya estaban cargados; no se hizo nada.")
    engine.dispose()


if __name__ == "__main__":
    main()
