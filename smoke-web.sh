#!/usr/bin/env bash
# Comprueba el contenedor estático; no accede a TUSSAM ni a la API del proyecto.
set -euo pipefail

url="${1:?Indica la URL del contenedor}"
container="${2:?Indica el nombre del contenedor}"
health=$(curl --fail --silent --show-error --retry 12 --retry-all-errors --retry-delay 1 --max-time 3 "$url/healthz")
test "$health" = ok
test "$(docker exec "$container" id -u)" = 101

for path in / /docs.html /paradas.html /paradas.json /lineas.json /sitemap.xml; do
  curl --fail --silent --show-error "$url$path" -o /dev/null
done

# Los assets sin hash deben revalidarse; los ficheros internos no se publican.
for path in /styles.css /app.js /paradas.js; do
  curl -fsSI "$url$path" | tr -d '\r' | grep -iq '^Cache-Control: no-cache$'
done

for path in /Dockerfile /nginx.conf /validate.py /smoke-web.sh /.github/workflows/landing-ci.yml /cercanas; do
  test "$(curl -sS -o /dev/null -w '%{http_code}' "$url$path")" = 404
done
