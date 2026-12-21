# Changelog

Todas las mejoras notables de este proyecto se documentan en este archivo.

El formato sigue [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) y el versionado [SemVer](https://semver.org/spec/v2.0.0.html).

---

## [2.2.1] - 2026-12-22

Incorpora las líneas nocturnas y completa la documentación. El formato de las respuestas no cambia. La 2.2.0 no llegó a publicarse: sus cambios están aquí.

### Líneas nocturnas

- **La sincronización incluye las líneas A1 a A8.** TUSSAM solo las lista, con sus paradas, si se consulta una hora nocturna, así que cada línea se recorre con una fecha en la que circula. La sincronización completa pasa de 13 a unos 15 minutos.
- **Catálogo incluido ampliado**: 1.055 paradas (17 nuevas), 58 líneas y 2.369 relaciones parada-línea. Los recorridos diurnos no cambian.

Una instancia en marcha recibirá las líneas nocturnas en su siguiente sincronización semanal, o al lanzar `POST /sync/all`.

### Cambiado

- **Documentación interactiva** (`/docs` y `/openapi.json`): todas las rutas describen su respuesta y sus errores, todos los campos tienen descripción y los endpoints aparecen agrupados y en castellano. Los generadores de clientes ya obtienen los tipos de `/cercanas`.
- **`docs/API.md`**: ortografía corregida e índice completo.

### Añadido

- **`docs/configuracion.md`**: única tabla de variables de entorno, con una configuración mínima para producción. Sustituye a las tres copias que se habían ido desfasando.
- **Pruebas de documentación**: fallan si una ruta, un campo o una variable quedan sin documentar, o si hay enlaces rotos.

---

## [2.1.1] - 2026-12-22

Renovación de los datos incluidos. No hay cambios en el código ni en el contrato de la API.

### Cambiado

- **Catálogo incluido actualizado** a la red de un día laborable: 1.038 paradas (antes 967), 50 líneas (antes 49) y 2.009 relaciones parada-línea (antes 1.756).
- **Paradas nuevas**: 71, todas con dirección geocodificada. Otras 21 cambian de nombre y 15 de ubicación.
- **Líneas 60, C5, C6B, CJ, LN y LS**: figuraban sin ninguna parada y ahora incluyen su recorrido. Se añade la línea 38.
- **29 paradas quedan sin línea en servicio.** Se conservan porque pueden deberse a desvíos temporales.

### Al actualizar

Un volumen existente conserva sus propios datos: la imagen nueva solo aporta el catálogo a los volúmenes vacíos. Para renovar los datos de una instancia en marcha, lanza `POST /sync/all`.

---

## [2.1.0] - 2026-12-21

Auditoría de seguridad, fiabilidad y cadena de suministro. No hay cambios incompatibles: las diferencias en las respuestas corrigen desviaciones respecto a lo ya documentado en `docs/API.md`.

### Seguridad

- **Límite por IP eludible tras un proxy**: se tomaba el primer valor de `X-Forwarded-For`, que escribe el propio cliente. Ahora se toma la primera IP desde la derecha que no sea un proxy de confianza.
- **Cupo compartido**: `/paradas/{codigo}/tiempos` responde `404` a las paradas que no están en el catálogo sin consultar TUSSAM, para que los códigos inventados no agoten las peticiones de todos.
- **Memoria acotada**: los locks por parada se liberan al dejar de usarse y los cubos de rate limiting respetan su tope también cuando todos están activos.
- **`X-API-Key` con caracteres no ASCII** devolvía `500`; ahora `403`.
- **Imagen**: Python 3.14, construcción multietapa sin `pip` ni `setuptools`, código propiedad de root y dependencias instaladas desde `uv.lock` con hashes. Compose añade sistema de solo lectura y elimina capacidades.
- **CI**: acciones fijadas por SHA, análisis con Trivy que bloquea la publicación, SBOM y procedencia, y reconstrucción semanal. Dependabot vigila dependencias, acciones e imagen base.

### Corregido

- **Los syncs no podían completarse**: TUSSAM bloquea la IP 10 minutos al superar unas 10 peticiones por minuto, y el sync hacía unas 200 casi seguidas. Con el nuevo ritmo, una sincronización real completa termina en 13 minutos sin bloqueos. Ahora el ritmo de salida está acotado (`TUSSAM_MAX_REQUESTS_PER_MINUTE`), la pausa por defecto pasa de 0,2 a 8 segundos y la red se recorre una sola vez para paradas y relaciones.
- **El bloqueo de TUSSAM se prolongaba**: `Retry-After: 600` se recortaba a 60 segundos y se reintentaba dentro del bloqueo. Ahora no se consulta hasta que vence; mientras, se sirve la cache antigua o `unavailable`.
- **Lecturas corruptas durante un sync**: una consulta simultánea podía devolver filas con valores nulos o una red a medio reemplazar.
- **Transacciones fallidas sin revertir**: la siguiente escritura las confirmaba a medias.
- **`/cercanas?lineas=`** ocultaba buses que no estuvieran entre los diez primeros de la parada.
- **`/cercanas?sentido=`** descartaba los buses con `sentido` nulo, que deben pasar siempre el filtro.
- **`/paradas/{codigo}/tiempos`** omitía `sentido` cuando su valor era `null`.
- **Respuestas ilegibles de TUSSAM** provocaban `500` o se presentaban como «no hay buses». Ahora se sirve la cache antigua o, si no hay, `unavailable`; en `/sync/*` devuelven `502`.
- **Pérdida silenciosa de relaciones**: una línea con respuesta ilegible, o que TUSSAM no listara en ese momento, perdía sus paradas aunque el sync se diera por bueno.
- **Primera carga parcial**: con el catálogo vacío, un sync de paradas con fallos se guardaba como completo.
- **`/sync/all`** responde `502` con el motivo de cada fase si fallan todas; antes, `500`.
- **GeoJSON** incluye `tiempos_status`, `stale` y `cached_at`, como ya hacía el formato JSON.
- **Un fallo al escribir la cache** ya no impide devolver los tiempos obtenidos.
- **Geocodificación fallida**: el resumen del sync semanal la registra como incidencia.
- **`429` sin cabeceras CORS**: el navegador lo mostraba como error de red. Además, los preflight ya no consumen cuota.
- **`SYNC_DAY` inválido** impedía arrancar la API; ahora solo desactiva el scheduler. `SYNC_ENABLED` acepta los mismos valores que el resto de booleanos.
- **Hora de las consultas a TUSSAM**: se envía en hora de Sevilla y no en la del contenedor.
- **Logs de la aplicación**: los de nivel INFO se descartaban. Nueva variable `LOG_LEVEL`.
- **Publicación de la imagen**: llevaba bloqueada desde agosto de 2026 porque el CI instalaba `ruff` sin fijar versión ni reglas.

### Añadido

- Documentación revisada por completo: capacidad real que impone TUSSAM, códigos `409` y `502`, endpoints y variables que faltaban, y el valor `viaje_incompleto` de `atributos`.
- Etiquetas `latest` y soporte `arm64` en la imagen, y `HEALTHCHECK` incluido en ella.

---

## [2.0.0] - 2026-07-17

Versión mayor: endurecimiento para producción tras una auditoría de seguridad, escalabilidad, arquitectura y fiabilidad, más una web de presentación, documentación y mapa de paradas. Se sube a `2.0.0` (y no a `1.1.0`) porque incluye cambios incompatibles en el contrato de la API y en la licencia.

### Roto (cambios incompatibles)

- **`/cercanas`: el campo `direccion` se renombra a `direccion_completa`** para unificarlo con `GET /paradas/{codigo}`. Los clientes que leían `direccion` deben actualizarse.
- **`/cercanas`: `municipio` y `codigo_postal` ya no traen valores por defecto fabricados** (antes `"Sevilla"`/`""`); ahora reflejan el dato real y pueden ser `null`.
- **Validación de formato en el borde**: un `codigo` de parada no numérico o un número de línea no alfanumérico devuelven `422` (antes podían acabar en `404` o `200`).
- **Licencia**: cambia de MIT a PolyForm Noncommercial 1.0.0. El uso comercial deja de estar permitido sin acuerdo con el autor (ver sección «Cambiado»).

### Seguridad

- **Rate limiting combinado IP + dispositivo**: los dos cubos se aplican de forma conjunta. El `X-Device-ID` (que elige el cliente) ya no puede sustituir al límite por IP, solo restringir más. Cierra el bypass por rotación de identificadores.
- **IP real tras proxy**: uvicorn arranca con `--proxy-headers` y se añade `TRUSTED_PROXY_IPS` para derivar la IP del cliente desde `X-Forwarded-For` de proxys de confianza.
- **Validación de formato en el borde**: los códigos de parada deben ser numéricos y los de línea alfanuméricos (`422` si no), evitando inyección en logs y metacaracteres en la petición saliente.
- **Cabeceras de seguridad HTTP**: `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy` y `Strict-Transport-Security` (en producción).
- **Sin redirecciones salientes**: `follow_redirects=False` en el cliente hacia el origen para prevenir SSRF.
- **`ALLOW_UNAUTHENTICATED_SYNC` bloqueado en producción** y `/health` exento del rate limiting.

### Fiabilidad

- **Integridad de escritura**: todas las escrituras a SQLite se serializan bajo un lock, de modo que cada transacción (incluido el `DELETE`+`INSERT` de relaciones) es atómica frente a las consultas concurrentes.
- **Sync sin pérdida de datos**: un sync que no recupera datos del origen (Cloudflare, cambio de contrato) aborta sin machacar el catálogo; las relaciones solo se reemplazan si el sync fue completo.
- **Guardián de completitud del sync**: la API de TUSSAM solo lista las líneas activas en el instante de la consulta, así que sincronizar en una franja de baja actividad (madrugada) devolvía una fracción de la red y el `DELETE` + reinserción de relaciones la habría mutilado. Ahora el sync aborta (`502`) si los datos recibidos no alcanzan una proporción mínima del catálogo actual (`SYNC_MIN_COMPLETENESS_RATIO`, por defecto 0,8). Además, el sync semanal pasa a mediodía UTC (`SYNC_HOUR=11`) para capturar la red completa.
- **Migración de esquema no silenciosa**: los errores de `ALTER TABLE` distintos de «columna duplicada» se propagan en el arranque en lugar de dejar un esquema incompleto.
- **Señalización de estado del origen en `/cercanas`**: cada parada incluye `tiempos_status` (`ok`/`unavailable`/`error`) y propaga `stale`/`cached_at`, distinguiendo «no vienen buses» de «no pudimos consultar».
- **Estimaciones sin `segundos` descartadas** (ya no aparecen como «bus llega ya») y coordenadas ausentes como `null` en lugar de `(0, 0)`.
- **Health check con causa registrada** y estado `no_data` cuando la base de datos está vacía; resumen honesto del scheduler cuando alguna fase falla.

### Escalabilidad y arquitectura

- **`/cercanas` paraleliza** la obtención de tiempos de las paradas con `asyncio.gather`.
- **Limpieza periódica de la cache** de tiempos para acotar el crecimiento del fichero SQLite.
- **Sincronización serializada de extremo a extremo**: un único lock compartido entre los endpoints `/sync/*` y el job del scheduler evita que un sync manual y el semanal se solapen (`409` en el endpoint, el job se omite si hay uno en curso).
- **`/sync/all` reporta resultados parciales**: si una fase falla, las anteriores conservan su recuento; un `RuntimeError` del origen se traduce a `502` con el motivo en lugar de un `500` opaco.
- **Configuración centralizada** en `app/env.py`: los helpers de lectura de variables de entorno dejan de estar duplicados en tres módulos.
- **TTL de cache en UTC** de forma consistente con el scheduler; despliegue con un solo worker documentado, con guía para escalar por réplicas.

### Cambiado

- **Licencia**: el proyecto pasa de MIT a **PolyForm Noncommercial License 1.0.0**. Se permite usar, modificar y distribuir el software solo con fines no comerciales (uso personal, investigación, educación y organizaciones sin ánimo de lucro); el uso comercial requiere acuerdo con el autor.
- **Despliegue Docker**: `uvicorn` arranca con `--proxy-headers` y un solo worker (los cubos de rate limiting y los locks viven en memoria del proceso; se escala por réplicas, no por workers).
- **Programación del sync semanal**: pasa de las 04:00 a las **11:00 UTC** para capturar la red con todas las líneas en servicio.
- **Nuevas variables de entorno**: `TRUSTED_PROXY_IPS`, `FORWARDED_ALLOW_IPS` (IP real tras proxy) y `SYNC_MIN_COMPLETENESS_RATIO` (guardián de completitud del sync).

### Añadido

- **Módulo `app/env.py`** con la lectura centralizada y validada de variables de entorno (antes duplicada en tres módulos).
- **Helpers de base de datos** para el nuevo comportamiento: contadores (`count_lineas`, `count_paradas_lineas`), comprobación de existencia (`parada_exists`, `linea_exists`) y purga de cache (`purge_tiempos_cache`).
- **Sitio web** (landing, documentación navegable y **mapa interactivo de paradas** con búsqueda y filtros por línea y por zona), publicado como sitio estático desde la rama `landing` en `https://tussam.686f6c61.dev/`. Incluye SEO completo (canonical, Open Graph, `sitemap.xml`, `robots.txt`) e imagen social 1200×630 para compartir la URL. No forma parte de la rama `main`.

### Eliminado

- **`examples/smoke-app`** y el perfil `smoke` de Docker Compose: la validación en navegador se sustituye por el sitio web y su mapa de paradas.

### Tests

- Suite ampliada a **104 tests unitarios** que cubren el rate limiting combinado IP + dispositivo, el guardián de completitud del sync, el sync parcial (`502`), la validación de formato en el borde (`422`), el cache con TTL en UTC y los locks perezosos ligados al event loop.

## [1.0.4] - 2026-05-22

### Mejorado

- `GET /paradas/{codigo}/tiempos` ya no propaga un `503` cuando TUSSAM no está disponible: devuelve `200` con `tiempos: []` y metadata `upstream_status` para mantener estable el contrato de la app.
- Actualizada la documentación del endpoint de tiempos para distinguir caídas de upstream de errores internos.

## [1.0.3] - 2026-05-22

### Añadido

- App estática de smoke test en `examples/smoke-app` para validar Docker desde navegador con geocodificación de dirección a coordenadas.
- Perfil opcional `smoke` en Docker Compose para publicar la app en `http://localhost:8082`.

### Eliminado

- Carpeta `landing/`, que no forma parte de la API ni del despliegue Docker.
- Scripts standalone históricos de mantenimiento; la geocodificación se mantiene dentro de `/sync/direcciones` y del scheduler.

## [1.0.2] - 2026-05-22

### Añadido

- Single-flight por parada para deduplicar peticiones simultáneas de tiempos.
- Fallback con cache antigua cuando TUSSAM no responde y hay datos recientes disponibles.
- Variables de entorno para ajustar TTL de cache, cache antigua, concurrencia saliente y pausa de sincronización.

### Mejorado

- El cliente TUSSAM respeta `Retry-After` en respuestas 429/5xx y limita la concurrencia saliente.
- Los syncs de paradas y líneas usan la misma capa de reintentos que los tiempos en tiempo real.

## [1.0.1] - 2026-05-22

### Seguridad

- Los endpoints `POST /sync/*` ahora requieren `SYNC_API_KEY` por defecto y fallan cerrado si no está configurada.
- Eliminado el valor por defecto de `SYNC_API_KEY` en Docker Compose.
- Añadida configuración por entorno para docs, CORS y hosts permitidos.
- El contenedor Docker se ejecuta con usuario no-root.

### Corregido

- El parser de tiempos tolera respuestas vacías o con forma inesperada de la API de TUSSAM sin devolver 500.
- `/health` cuenta paradas con una query agregada en vez de cargar toda la tabla.
- Las respuestas públicas usan modelos explícitos para mantener estable el contrato de la API.
- Las fechas de SQLite se guardan como strings ISO explícitos para evitar warnings de adaptadores `datetime`.

### DevOps

- Añadido `.dockerignore` para reducir el contexto de build.
- El workflow de GitHub ejecuta compile, lint, tests unitarios y auditoría de dependencias antes de construir y publicar la imagen Docker.
- Actualizada documentación pública de despliegue y variables de entorno.

## [1.0.0] - 2026-05-22

### Añadido

- Endpoint principal `GET /cercanas`: paradas cercanas con tiempos de llegada en una sola llamada
- `GET /paradas/cercanas`: paradas cercanas sin tiempos (solo coordenadas)
- `GET /paradas/{codigo}`: datos de una parada específica
- `GET /paradas/{codigo}/tiempos`: tiempos de llegada con `vehiculo`, `atributos` y `sentido`
- `GET /paradas/{codigo}/lineas`: líneas que pasan por una parada
- `GET /lineas`: todas las líneas con `sublinea`, `hora_inicio`, `hora_fin`
- `GET /lineas/{numero}/paradas`: paradas de una línea con sentido y orden
- `GET /health`: health check con verificación de base de datos
- `POST /sync/paradas`: sincronizar paradas desde API de TUSSAM
- `POST /sync/lineas`: sincronizar líneas con horarios de operación
- `POST /sync/paradas-lineas`: sincronizar relaciones parada-línea
- `POST /sync/all`: sincronización completa (paradas + líneas + relaciones)
- 967 paradas precargadas con calle, número, CP, municipio y provincia
- 49 líneas con horarios de operación (horaInicio / horaFin)
- 1.756 relaciones parada-línea con sentido y orden
- Geocodificación inversa de todas las paradas con Nominatim (OpenStreetMap)
- Cache de tiempos de llegada con TTL de 1 minuto (SQLite)
- Conexión única persistente a SQLite con modo WAL y busy_timeout
- Prefiltrado por bounding box (reduce ~85% de cálculos Haversine)
- Rate limiting por dispositivo (`X-Device-ID`, 60 req/min) y por IP (300 req/min)
- Autenticación por API Key (`X-API-Key`) en endpoints de sync
- Scheduler semanal de sincronización (APScheduler, configurable por variables de entorno)
- Contenedor Docker con health check (Python 3.11-slim)
- Sistema de reintentos con backoff exponencial para rate limits de TUSSAM
- Filtrado por orientación (`bearing`) del usuario con tolerancia configurable
- Filtrado por líneas específicas, tiempo máximo y sentido
- Respuestas en formato GeoJSON (`formato=geojson`)
- Script standalone de geocodificación (`scripts/geocode_paradas.py`)
- Script de escaneo de cambios (`scripts/scan_changes.py`)
- Landing page completa con aviso legal, cookies y privacidad
- 78 tests unitarios (base de datos, endpoints, servicio)
- Documentación completa en `docs/API.md` con diagramas Mermaid
- `README.md` con arquitectura, flujo de datos, esquema DB y ejemplos
- `LICENSE` (MIT) y `CHANGELOG.md`

### Capturado de la API de TUSSAM

- `vehiculo`: ID único del autobús
- `atributos`: array reservado para accesibilidad, wifi, tipo de bus (hoy vacío)
- `sublinea`: variante de línea
- `horaInicio` / `horaFin`: horario de operación por sentido
- `sentido`: 1 (ida) o 2 (vuelta) resuelto por relaciones parada-línea
- `destino.esReal`: indica si el tiempo es GPS real vs estimado por horario

### Mejoras técnicas

- Conexión SQLite persistente (antes: abrir/cerrar en cada query)
- Bounding box en `get_paradas_cercanas` (antes: Haversine en 967 paradas)
- CSS de landing extraído a `common.css` (antes: duplicado en 3 páginas)
- `python-dotenv` eliminado de dependencias (no se usaba)
- Python 3.9 → 3.11 en Dockerfile
- Eliminada tabla `direcciones_cache` (las direcciones están en `paradas`)
- Eliminado código muerto: `PHOTON_REVERSE_URL`, `get_direccion_from_coords`
- Eliminado directorio `worker/` (no se usa Cloudflare)
- Health check con verificación real de DB (antes: solo count)
