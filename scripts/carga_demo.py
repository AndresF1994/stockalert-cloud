"""Punto de entrada EXCLUSIVO del Cloud Run Job de carga demo.

    python -m scripts.carga_demo --admin-uid UID --diagnostico
    python -m scripts.carga_demo --admin-uid UID --confirmar-carga

- Siempre exige --admin-uid: nunca crea usuarios dev-* (aunque no se detecte
  un entorno cloud) y en la nube la escritura exige --confirmar-carga.
- Este módulo no existe en imágenes anteriores (p. ej. api:v3). Si el job
  apuntara por error a una imagen antigua, `python -m scripts.carga_demo`
  falla con "No module named scripts.carga_demo" antes de conectar a la base,
  en lugar de ejecutar el script antiguo, que ignoraba los argumentos y
  creaba usuarios dev-*.
"""

import sys

from scripts.cargar_datos_simulados import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], exigir_admin=True))
