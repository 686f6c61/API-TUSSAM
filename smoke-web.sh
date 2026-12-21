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

# Cada HTML publicado apunta a los bytes esperados, con la huella en la ruta.
for page in / /docs.html /paradas.html; do
  html=$(curl -fsS "$url$page")
  files=(styles.css)
  case "$page" in
    /) files+=(app.js) ;;
    /paradas.html) files+=(paradas.js) ;;
  esac
  for file in "${files[@]}"; do
    hash=$(docker exec "$container" sha256sum "/usr/share/nginx/html/$file" | cut -d ' ' -f1)
    asset="assets/${file%.*}-${hash:0:16}.${file##*.}"
    grep -Fq "\"$asset\"" <<< "$html"
    test "$(curl -fsS "$url/$asset" | shasum -a 256 | cut -d ' ' -f1)" = "$hash"
    curl -fsSI "$url/$asset" | tr -d '\r' | grep -iq '^Cache-Control: max-age=31536000$'
  done
done
