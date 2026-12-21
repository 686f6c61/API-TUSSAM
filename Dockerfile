# Coolify publica esta web estática desde la rama landing, no la imagen de API de main.
FROM nginx/nginx-unprivileged:alpine@sha256:7ed6972cf804e680256d3dabe6e60e74eb47ea5ca385e9bb82e49d534cc9d6c5 AS base

FROM base AS assets
USER root
WORKDIR /tmp/tussam-web
COPY index.html paradas.html docs.html styles.css app.js paradas.js ./
# Los visitantes con CSS/JS antiguos en caché reciben rutas nuevas tras cada cambio.
# Conservamos también las rutas sin huella para HTML antiguo o enlaces directos.
RUN set -eu; \
    mkdir assets; \
    for file in styles.css app.js paradas.js; do \
      hash="$(sha256sum "$file" | cut -c1-16)"; \
      target="assets/${file%.*}-$hash.${file##*.}"; \
      cp "$file" "$target"; \
      sed -i "s|=\"$file\"|=\"$target\"|g" ./*.html; \
    done

FROM base
COPY --chown=101:101 --chmod=444 nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=assets /tmp/tussam-web/ /usr/share/nginx/html/
COPY --chown=101:101 --chmod=444 paradas.json lineas.json favicon.svg og-tussam.png robots.txt sitemap.xml /usr/share/nginx/html/

USER 101:101

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
