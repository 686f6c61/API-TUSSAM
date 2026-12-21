# --- Construcción: instala las dependencias exactas de uv.lock ---
FROM python:3.14-slim AS build

COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project

# --- Ejecución: sin uv, pip ni herramientas de construcción ---
# Se sigue la etiqueta 3.14-slim en lugar de fijar un digest: el CI reconstruye la
# imagen cada semana y así incorpora los parches de seguridad de Debian y Python.
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH

WORKDIR /app

# UID y GID fijos, iguales a los de las imágenes 1.x y 2.0: los volúmenes ya
# creados siguen siendo escribibles tras actualizar.
RUN pip uninstall --yes --root-user-action=ignore pip \
    && addgroup --system --gid 101 tussam \
    && adduser --system --uid 100 --ingroup tussam --home /app --no-create-home tussam

COPY --from=build /opt/venv /opt/venv
COPY LICENSE ./
COPY app ./app
# Solo los datos son escribibles; el código pertenece a root.
COPY --chown=tussam:tussam data ./data

USER tussam

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8080/health', timeout=4)"]

# --proxy-headers hace que uvicorn interprete X-Forwarded-For/Proto tras un
# proxy, de modo que request.client.host sea la IP real del cliente (necesario
# para que el rate limiting por IP funcione). La confianza en el proxy se acota
# con la variable de entorno FORWARDED_ALLOW_IPS (por defecto, la red local).
# Un solo worker: el rate limiter y los locks de single-flight viven en memoria
# del proceso; escalar por réplicas, no por workers, para no multiplicar límites.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--workers", "1"]
