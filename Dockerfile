# Sitio estático de API TUSSAM servido con nginx.
# Coolify construye esta imagen desde la rama `landing` y la publica en
# tussam.686f6c61.dev (mismo patrón que el subdominio de Crupier).
# nginx-unprivileged corre como uid=101 (nginx) y escucha en 8080.
FROM nginxinc/nginx-unprivileged:alpine

# La imagen base usa USER nginx; hace falta root para copiar, limpiar y
# dejar ficheros y config legibles por uid=101.
USER root

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY . /usr/share/nginx/html/

# Se excluyen del sitio publicado los ficheros de build y las herramientas de
# desarrollo (no aportan nada al visitante y no deben servirse).
RUN rm -f \
      /usr/share/nginx/html/Dockerfile \
      /usr/share/nginx/html/.dockerignore \
      /usr/share/nginx/html/nginx.conf \
      /usr/share/nginx/html/social-card.html \
      /usr/share/nginx/html/validate.py \
      /usr/share/nginx/html/.gitignore \
    && chmod -R a=rX /usr/share/nginx/html \
    && chown -R nginx:nginx /usr/share/nginx/html \
    && chmod a=r /etc/nginx/conf.d/default.conf \
    && chown nginx:nginx /etc/nginx/conf.d/default.conf

USER nginx

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
