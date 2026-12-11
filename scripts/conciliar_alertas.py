"""Conciliación de alertas (fase 4, F4-4; PN-03).

Uso:
    python -m scripts.conciliar_alertas                  # stock mínimo y vencimientos
    python -m scripts.conciliar_alertas --solo-stock     # solo stock mínimo

- Idempotente y segura en paralelo (bloqueos de aviso por objeto).
- Anticipación de vencimientos: ALERTA_VENCIMIENTO_DIAS, 30 días por defecto
  (PN-03.P1, APROBADO 2026-12-10).
- Programación: diaria con Cloud Scheduler (PN-03.P2, APROBADO 2026-12-10);
  ver docs/fase4-eventos-despliegue.md.
- Código de salida 1 si hubo errores, para que el programador lo detecte.
"""

import argparse
import logging
import sys

from app.core.config import Settings, get_settings
from app.db.session import crear_engine, crear_session_factory
from app.services.alertas import AnticipacionNoConfigurada
from app.services.conciliacion import ResultadoConciliacion, conciliar_stock_minimo, conciliar_vencimientos


def ejecutar(settings: Settings, *, solo_stock: bool = False) -> dict[str, ResultadoConciliacion]:
    engine = crear_engine(settings)
    try:
        factory = crear_session_factory(engine)
        resultados = {"stock_minimo": conciliar_stock_minimo(factory, settings.chain_timezone)}
        if not solo_stock:
            resultados["vencimiento"] = conciliar_vencimientos(factory, settings.chain_timezone,
                                                               settings.alerta_vencimiento_dias)
        return resultados
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Concilia las alertas de stock mínimo y vencimiento.")
    parser.add_argument("--solo-stock", action="store_true", help="No evalúa vencimientos.")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    try:
        resultados = ejecutar(get_settings(), solo_stock=args.solo_stock)
    except AnticipacionNoConfigurada as error:
        print(str(error), file=sys.stderr)
        return 2
    for nombre, r in resultados.items():
        print(f"{nombre}: evaluados={r.evaluados} abiertas={r.abiertas} cerradas={r.cerradas} errores={len(r.errores)}")
    return 1 if any(r.errores for r in resultados.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
