# Imagen del Cloud Run Job de comparación de precios con IA.
# Se construye con el contexto en ia_precios/:  gcloud builds submit ia_precios --tag ...
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY __init__.py comparador.py main.py ./ia_precios/

RUN useradd --create-home --uid 10001 stockalert
USER stockalert

CMD ["python", "-m", "ia_precios.main"]
