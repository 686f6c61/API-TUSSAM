# TUSSAM API - Documentación para Desarrolladores

API REST de código abierto para datos en tiempo real de autobuses TUSSAM (Transportes Urbanos de Sevilla), usable desde apps, webs, scripts y cualquier cliente HTTP.

- Datos públicos: paradas, líneas, tiempos de llegada en tiempo real
- Geocodificación: cada parada tiene calle, número, código postal
- Cache inteligente: tiempos se cachean 1 minuto, con fallback temporal si TUSSAM falla
- Documentación interactiva: `/docs` (Swagger UI) y `/redoc` (ReDoc)

## Flujo de Datos

```mermaid
flowchart LR
    subgraph Origen["Fuentes de Datos"]
        T["API TUSSAM\nreddelineas.tussam.es"]
        N["Nominatim\ngeocodificación"]
    end

    subgraph API["API TUSSAM (FastAPI)"]
        Cache["Cache SQLite\n(TTL fresco 1 min)"]
        DB["SQLite\n4 tablas"]
        EP["Endpoints REST"]
    end

    subgraph Clientes["Consumidores"]
        App["Apps"]
        Web["Navegador"]
        CLI["CLI / servicios"]
    end

    T -->|"sync semanal"| DB
    N -->|"tras cada sync"| DB
    App -->|"GET /cercanas"| API
    Web -->|"GET /paradas"| API
    CLI -->|"GET /lineas"| API
    EP --> Cache
    Cache --> DB
    Cache -.->|"si expira y no hay otra petición en curso"| T
```

---

## Indice

- [Despliegue](#despliegue)
- [Autenticacion](#autenticacion)
- [Rate Limiting](#rate-limiting)
- [Referencia de Endpoints](#referencia-de-endpoints)
  - [GET /cercanas](#get-cercanas) (endpoint principal)
  - [GET /paradas](#get-paradas)
  - [GET /paradas/cercanas](#get-paradascercanas)
  - [GET /paradas/{codigo}](#get-paradascodigo)
  - [GET /paradas/{codigo}/tiempos](#get-paradascodigotiempos)
  - [GET /paradas/{codigo}/lineas](#get-paradascodigolineas)
  - [GET /lineas](#get-lineas)
  - [GET /lineas/{numero}/paradas](#get-lineasnumeroparadas)
  - [GET /health](#get-health)
  - [POST /sync/*](#endpoints-de-sincronizacion)
- [Filtros Avanzados](#filtros-avanzados)
- [Formatos de Respuesta](#formatos-de-respuesta)
- [Codigos de Error](#codigos-de-error)
- [Ejemplos Completos](#ejemplos-completos)
- [Sincronizacion Automatica](#sincronizacion-automatica)
- [Arquitectura](#arquitectura)

---

## Despliegue

### Con Docker (recomendado)

```bash
# 1. Clonar el repositorio
git clone https://github.com/686f6c61/API-TUSSAM.git
cd API-TUSSAM

# 2. Configurar la API key para endpoints de administracion
export SYNC_API_KEY=$(openssl rand -hex 32)
echo "SYNC_API_KEY=$SYNC_API_KEY"   # guardar esta clave

# 3. Arrancar el contenedor
docker compose up -d

# 4. Verificar que funciona
curl http://localhost:8081/health
```

El contenedor expone el puerto **8081** (configurable en `docker-compose.yml`).

La base de datos SQLite incluida (`data/tussam.db`) ya contiene 1.038 paradas, 50 lineas y 2.009 relaciones. No es necesario ejecutar sync la primera vez.

La configuracion completa y las decisiones de seguridad del contenedor estan en la [guia de Docker](docker.md).

### Sin Docker

```bash
# Instalar las versiones exactas de uv.lock (requiere uv)
uv sync

# Configurar API key para endpoints de administracion
export SYNC_API_KEY=$(openssl rand -hex 32)

# Arrancar servidor de desarrollo
uv run uvicorn app.main:app --reload --port 8080

# Arrancar en produccion
export APP_ENV=production
export ENABLE_DOCS=false
export CORS_ORIGINS=https://tu-dominio.example
export ALLOWED_HOSTS=tu-dominio.example
uv run uvicorn app.main:app --host 0.0.0.0 --port 8080
```

### Verificar el despliegue

```bash
# Health check
curl http://localhost:8080/health
# {"status":"ok","db":"connected","paradas_en_db":1038,"version":"2.2.0"}

# Paradas cercanas a Puerta de Carmona
curl "http://localhost:8080/cercanas?lat=37.3886&lon=-5.9850&max_paradas=1"
```

---

## Autenticacion

La API tiene dos niveles de acceso:

| Tipo | Endpoints | Autenticacion |
|------|-----------|---------------|
| **Lectura** | Todos los `GET` | Ninguna (publico) |
| **Administracion** | `POST /sync/*` | Header `X-API-Key` obligatorio |

```bash
# Endpoints publicos: sin autenticacion
curl http://localhost:8080/paradas

# Endpoints de sync: requieren X-API-Key
curl -X POST http://localhost:8080/sync/all \
  -H "X-API-Key: tu-clave-secreta"
```

La API key se configura con la variable de entorno `SYNC_API_KEY`. Si no se configura, los endpoints de sync rechazan la petición. Para pruebas locales sin clave se puede activar explícitamente `ALLOW_UNAUTHENTICATED_SYNC=true`. La comparación de claves usa `hmac.compare_digest` para prevenir timing attacks.

---

## Rate Limiting

Dos limites que se aplican **de forma conjunta**: se responde `429` si se supera cualquiera de los dos.

| Identificacion | Limite | Cuando se aplica |
|----------------|--------|---------------|
| Header `X-Device-ID` | **60 req/min** | Ademas del limite por IP, si el cliente envia el header (max 64 caracteres) |
| IP del cliente | **300 req/min** | Siempre |

El limite por IP es generoso porque muchos dispositivos pueden compartir IP (CGNAT, iCloud Private Relay, WiFi compartida).

**Para clientes con identificador persistente**: enviar `X-Device-ID` con un UUID único generado al instalar o configurar el cliente:

```
X-Device-ID: 550e8400-e29b-41d4-a716-446655440000
```

Cuando se excede el limite, la API devuelve:

```
HTTP 429 Too Many Requests
Retry-After: 60

{"detail": "Demasiadas peticiones. Máximo 60/min."}
```

### Cabeceras de Rate Limit en cada respuesta

Todas las respuestas incluyen cabeceras con el estado actual del rate limit:

| Cabecera | Descripción |
|----------|-------------|
| `X-RateLimit-Limit` | Límite máximo: 60 (dispositivo) o 300 (IP) |
| `X-RateLimit-Remaining` | Peticiones restantes en la ventana actual |
| `X-RateLimit-Reset` | Segundos restantes hasta reiniciar la ventana |

Estas cabeceras y `Retry-After` son legibles desde JavaScript en el navegador (`Access-Control-Expose-Headers`).

Este limite protege la API, pero **no equivale a la capacidad real de refresco**: TUSSAM admite unas 10 peticiones por minuto y por IP, compartidas entre todos los clientes de la instancia. Ver [Fuentes de datos](#fuentes-de-datos).

El limitador incluido es local al proceso. En despliegues con varios workers o réplicas, aplica también límites en el proxy, CDN o balanceador.

---

## Estructura de Datos de la API de TUSSAM

Esta API actúa como proxy de la API interna de TUSSAM (`reddelineas.tussam.es`). Documentamos aquí la estructura de datos que devuelve la fuente original.

### Campos por estimación (cada bus en camino)

| Campo | Tipo | Descripción |
|-------|------|-------------|
| `vehiculo` | int | Identificador único del autobús |
| `segundos` | int | Segundos hasta llegada a la parada |
| `distancia` | int | Distancia en metros del bus a la parada |
| `destino.texto` | string | Nombre de la parada de destino final |
| `atributos` | array | Avisos o características del viaje, casi siempre vacío `[]` |

### Campo `atributos`

El campo `atributos` es un array de strings que TUSSAM no documenta y que esta API reenvía sin modificar. Casi siempre llega vacío. El único valor observado hasta ahora (diciembre de 2026) es:

| Valor | Interpretación |
|-------|----------------|
| `viaje_incompleto` | El autobús no completa el recorrido; `destino` indica dónde termina |

Los clientes deben tolerar valores desconocidos: TUSSAM puede añadir otros en cualquier momento.

### Campos por línea

| Campo | Tipo | Descripción |
|-------|------|-------------|
| `linea` | int | ID numérico de la línea |
| `labelLinea` | string | Etiqueta visible (ej: "01", "C4") |
| `sublinea` | int | Variante de la línea |
| `color` | string | Color corporativo en hex |
| `destinos[].sentido` | int | 1 = ida, 2 = vuelta |
| `destinos[].horaInicio` | string | Primera salida del día (HH:MM) |
| `destinos[].horaFin` | string | Última salida del día (HH:MM) |

### Fuentes consultadas

- API oficial: `reddelineas.tussam.es/API/infotus-ui/`
- TFG "Big data y analítica de datos. Aplicaciones en movilidad, logística y transportes" — Manuel Jerez González, Universidad de Sevilla

---

## Referencia de Endpoints

### `GET /cercanas`

**Endpoint principal.** Devuelve las paradas mas cercanas CON tiempos de llegada en una sola llamada. Diseñado para clientes que necesitan minimizar llamadas HTTP.

Para apps, webs e integraciones que parten de coordenadas, este es el endpoint recomendado. Si el cliente ya conoce el codigo de una parada, puede usar `GET /paradas/{codigo}/tiempos`; ese endpoint tambien evita propagar caidas de TUSSAM al cliente.

**Parametros:**

| Parametro | Tipo | Obligatorio | Default | Rango | Descripcion |
|-----------|------|:-----------:|---------|-------|-------------|
| `lat` | float | **Si** | — | -90 a 90 | Latitud del usuario |
| `lon` | float | **Si** | — | -180 a 180 | Longitud del usuario |
| `radio` | int | No | 300 | 50 - 2000 | Radio de busqueda en metros |
| `max_paradas` | int | No | 3 | 1 - 10 | Maximo de paradas a devolver |
| `bearing` | float | No | null | 0 - 360 | Orientacion del usuario en grados |
| `bearing_tolerance` | float | No | 60 | 0 - 180 | Tolerancia de orientacion en grados |
| `tiempo_max` | int | No | null | >= 0 | Solo buses que lleguen en maximo X minutos |
| `lineas` | string | No | null | — | Filtrar lineas separadas por comas (ej: `01,C4`) |
| `sentido` | int | No | null | 1 o 2 | Filtrar por sentido/direccion |
| `formato` | string | No | `json` | json, geojson | Formato de respuesta |
| `incluir_mapa` | bool | No | false | — | Incluir URL de OpenStreetMap |

**Ejemplo:**

```bash
curl "http://localhost:8080/cercanas?lat=37.3891&lon=-5.9845&max_paradas=2&bearing=180"
```

**Respuesta:**

```json
{
  "ubicacion": {
    "lat": 37.3891,
    "lon": -5.9845,
    "bearing": 180
  },
  "paradas": [
    {
      "codigo": "889",
      "nombre": "Recaredo (San Roque)",
      "latitud": 37.391250,
      "longitud": -5.984236,
      "distancia": 66,
       "bearing": null,
       "bearing_diff": null,
       "calle": "Calle Recaredo",
       "numero": "6-7",
       "codigo_postal": "41003",
       "municipio": "Sevilla",
       "direccion_completa": "Calle Recaredo 6-7",
       "tiempos_status": "ok",
      "tiempos": [
        {
          "linea": "01",
          "color": "#f54129",
          "tiempo_minutos": 4,
          "destino": "HOSPITAL V.ROCIO",
          "distancia_metros": 783,
          "sentido": 1
        },
        {
          "linea": "C3",
          "color": "#008431",
          "tiempo_minutos": 7,
          "destino": "PRADO",
          "distancia_metros": 1200,
          "sentido": null
        }
      ]
    }
  ]
}
```

**Campos de la respuesta:**

| Campo | Tipo | Descripcion |
|-------|------|-------------|
| `codigo` | string | Codigo unico de la parada |
| `nombre` | string | Nombre descriptivo |
| `latitud`, `longitud` | float | Coordenadas GPS |
| `distancia` | int | Metros desde la ubicacion del usuario |
| `bearing` | int / null | Rumbo hacia la parada (solo si se envia `bearing`) |
| `bearing_diff` | int / null | Diferencia angular con el bearing del usuario |
| `calle` | string | Calle de la parada (vacio si no geocodificada) |
| `direccion_completa` | string | "Calle Numero" formateado |
| `tiempos_status` | string | `ok`, `unavailable` o `error` (ver mas abajo) |
| `stale`, `cached_at` | bool, string / ausentes | Solo si los tiempos proceden de cache antigua |
| `tiempos` | array | Buses en camino (maximo **5** por parada) |
| `mapa_url` | string / ausente | URL de OpenStreetMap (solo si `incluir_mapa=true`) |

**Campos de cada tiempo:**

| Campo | Tipo | Descripcion |
|-------|------|-------------|
| `linea` | string | Numero de linea (ej: `"01"`, `"C4"`) |
| `color` | string | Color hex de la linea |
| `tiempo_minutos` | int | Minutos hasta la llegada. Puede ser **negativo** (-30 = bus en la parada) |
| `destino` | string | Nombre del destino final |
| `distancia_metros` | int / null | Distancia del bus a la parada |
| `vehiculo` | int / null | Identificador del autobus |
| `atributos` | array | Avisos del viaje (ej: `viaje_incompleto`) |
| `sentido` | int / null | `1` (ida), `2` (vuelta), `null` si la parada tiene esa linea en ambos sentidos |

**Comportamiento importante:**

- Si TUSSAM esta caida, `/cercanas` **siempre devuelve 200**. Cada parada incluye `tiempos_status` para distinguir los casos: `ok` (consulta correcta; la lista vacia significa que no vienen buses), `unavailable` (el origen no respondio, respondio algo ilegible o se agoto su cupo, y no habia cache) o `error` (fallo inesperado).
- Cuando los tiempos provienen de cache antigua, la parada añade `stale: true` y `cached_at` con el instante de la ultima consulta buena.
- Los tiempos se cachean **1 minuto**. Peticiones repetidas en ese intervalo no golpean la API de TUSSAM.
- Las peticiones simultaneas a una misma parada comparten una sola llamada saliente, y las de distintas paradas se resuelven en paralelo.
- El campo de direccion se llama `direccion_completa` (unificado con `GET /paradas/{codigo}`). Los campos `provincia`, `comunidad_autonoma` y `updated_at` **no se incluyen** en `/cercanas`; para obtenerlos, usar `GET /paradas/{codigo}`.
- El filtro `lineas` convierte automaticamente a mayusculas y normaliza espacios (`c4, 01` → `{"C4", "01"}`).
- El filtro `tiempo_max` excluye tiempos negativos (buses ya en la parada).

**Errores:**

| Codigo | Cuando |
|--------|--------|
| 400 | `lat` fuera de [-90, 90] |
| 400 | `lon` fuera de [-180, 180] |
| 400 | `bearing` fuera de [0, 360] |
| 400 | `formato` distinto de `json` o `geojson` |
| 400 | `sentido` distinto de 1 o 2 |
| 422 | `radio` fuera de [50, 2000] |
| 422 | `max_paradas` fuera de [1, 10] |
| 422 | `bearing_tolerance` fuera de [0, 180] |
| 429 | Rate limit superado (ver cabecera `Retry-After`) |
| 422 | `tiempo_max` negativo |

---

### `GET /paradas`

Todas las paradas de TUSSAM con todos sus campos, incluyendo direccion completa.

```bash
curl http://localhost:8080/paradas
```

```json
[
  {
    "codigo": "889",
    "nombre": "Recaredo (San Roque)",
    "latitud": 37.391250,
    "longitud": -5.984236,
    "calle": "Calle Recaredo",
    "numero": "5",
    "codigo_postal": "41003",
    "municipio": "Sevilla",
    "provincia": "Sevilla",
    "comunidad_autonoma": "Andalucia",
    "direccion_completa": "Calle Recaredo 5",
    "updated_at": "2026-02-16 20:41:18"
  }
]
```

Ordenadas por `codigo`. Actualmente devuelve 1.038 paradas.

---

### `GET /paradas/cercanas`

Paradas cercanas **sin tiempos de llegada**. Mas rapido que `/cercanas`. Util para marcadores en un mapa.

**Parametros:**

| Parametro | Tipo | Obligatorio | Default | Rango | Descripcion |
|-----------|------|:-----------:|---------|-------|-------------|
| `lat` | float | **Si** | — | -90 a 90 | Latitud |
| `lon` | float | **Si** | — | -180 a 180 | Longitud |
| `radio` | int | No | 500 | 50 - 2000 | Radio en metros |
| `bearing` | float | No | null | 0 - 360 | Orientacion del usuario |
| `bearing_tolerance` | float | No | 60 | 0 - 180 | Tolerancia en grados |

> **Nota:** `radio` aqui vale 500 por defecto (vs 300 en `/cercanas`).

```bash
curl "http://localhost:8080/paradas/cercanas?lat=37.3997&lon=-5.9838&radio=200"
```

```json
[
  {
    "codigo": "20",
    "nombre": "Ronda de Capuchinos (San Julian)",
    "latitud": 37.399726,
    "longitud": -5.983828,
    "calle": "Ronda de Capuchinos",
    "numero": "2",
    "distancia": 5,
    "bearing": 145,
    "bearing_diff": 35
  }
]
```

Devuelve todos los campos de la parada mas `distancia`, `bearing` y `bearing_diff`. No tiene limite de resultados (devuelve todas las paradas dentro del radio). No incluye tiempos.

**Errores:** mismos que `/cercanas` para lat, lon, bearing, radio, bearing_tolerance.

---

### `GET /paradas/{codigo}`

Datos completos de una parada por su codigo.

```bash
curl http://localhost:8080/paradas/889
```

```json
{
  "codigo": "889",
  "nombre": "Recaredo (San Roque)",
  "latitud": 37.391250,
  "longitud": -5.984236,
  "calle": "Calle Recaredo",
  "numero": "5",
  "codigo_postal": "41003",
  "municipio": "Sevilla",
  "provincia": "Sevilla",
  "comunidad_autonoma": "Andalucia",
  "direccion_completa": "Calle Recaredo 5",
  "updated_at": "2026-02-16 20:41:18"
}
```

**Errores:**

| Codigo | Cuando |
|--------|--------|
| 404 | Parada con ese codigo no existe |

---

### `GET /paradas/{codigo}/tiempos`

Tiempos de llegada en tiempo real para una parada. Los tiempos se obtienen de la API de TUSSAM y se cachean durante 1 minuto.

```bash
curl http://localhost:8080/paradas/889/tiempos
```

```json
{
  "parada": "889",
  "nombre": "Recaredo (San Roque)",
  "latitud": 37.391250,
  "longitud": -5.984236,
  "tiempos": [
    {
      "linea": "27",
      "color": "#8B4513",
      "tiempo_minutos": 3,
      "destino": "SEVILLA ESTE",
      "distancia_metros": 560,
      "sentido": 1
    },
    {
      "linea": "C3",
      "color": "#008431",
      "tiempo_minutos": 5,
      "destino": "PRADO",
      "distancia_metros": 980,
      "sentido": null
    }
  ]
}
```

- Maximo **10** tiempos por parada, ordenados por `tiempo_minutos` ascendente.
- `tiempo_minutos` puede ser **negativo** (ej: -30 indica bus ya en la parada o proximo a salir).
- `sentido`: `null` cuando la parada tiene esa linea en ambos sentidos o la relacion aun no esta sincronizada. Usar el campo `destino` para distinguir.
- Si TUSSAM falla y existe cache reciente pero expirada, la respuesta incluye `stale: true` y `cached_at`.
- Si TUSSAM falla y no hay cache utilizable, la respuesta sigue siendo `200` con `tiempos: []`, `upstream_status: "unavailable"` y `upstream_detail`. Esto evita que una app falle por una caída o bloqueo temporal de upstream.

```json
{
  "parada": "889",
  "nombre": "Recaredo (San Roque)",
  "latitud": 37.391250,
  "longitud": -5.984236,
  "tiempos": [],
  "upstream_status": "unavailable",
  "upstream_detail": "TUSSAM API no disponible. Inténtalo en unos segundos."
}
```

**Diferencia con `/cercanas`:** este endpoint devuelve hasta **10** tiempos por parada. `/cercanas` devuelve maximo **5**.

**Errores:**

| Codigo | Cuando |
|--------|--------|
| 404 | La parada no esta en el catalogo (no se llega a consultar TUSSAM) |
| 500 | Error inesperado interno |

> **Nota:** igual que `/cercanas`, este endpoint evita propagar errores operativos de TUSSAM al cliente. La disponibilidad de upstream se comunica en el cuerpo de la respuesta.

---

### `GET /paradas/{codigo}/lineas`

Lineas que pasan por una parada.

```bash
curl http://localhost:8080/paradas/889/lineas
```

```json
["01", "24", "27", "C3"]
```

Devuelve un array de strings con los numeros de linea, ordenados alfabeticamente. Si la parada no existe o no tiene lineas asignadas, devuelve `[]`.

---

### `GET /lineas`

Todas las lineas de TUSSAM.

```bash
curl http://localhost:8080/lineas
```

```json
[
  {
    "numero": "01",
    "nombre": "Plg. Norte - H. Virgen del Rocio",
    "color": "#f54129",
    "updated_at": "2026-02-15 22:50:08"
  }
]
```

Ordenadas por `numero`. Actualmente devuelve 50 lineas.

---

### `GET /lineas/{numero}/paradas`

Paradas de una linea, ordenadas por sentido y posicion en el recorrido.

```bash
curl http://localhost:8080/lineas/01/paradas
```

```json
[
  {
    "sentido": 1,
    "orden": 0,
    "codigo": "252",
    "nombre": "Trabaj. Inmigrantes (Diego de Almagro)",
    "latitud": 37.412338,
    "longitud": -5.982419,
    "calle": "Avenida Diego de Almagro",
    "numero": "",
    "codigo_postal": "41008",
    "municipio": "Sevilla",
    "provincia": "Sevilla",
    "comunidad_autonoma": "Andalucia",
    "direccion_completa": "Avenida Diego de Almagro",
    "updated_at": "2026-02-16 20:41:18"
  },
  {
    "sentido": 2,
    "orden": 0,
    "codigo": "2",
    "nombre": "Menendez Pelayo (Puerta Carmona)",
    "latitud": 37.388370,
    "longitud": -5.984992
  }
]
```

- `sentido=1`: ida. `sentido=2`: vuelta.
- `orden`: posicion de la parada en el recorrido (empieza en 0).
- Si la linea no existe, devuelve `[]`.

---

### `GET /health`

Health check para Docker y load balancers.

```bash
curl http://localhost:8080/health
```

```json
{
  "status": "ok",
  "db": "connected",
  "paradas_en_db": 1038,
  "version": "2.2.0"
}
```

**Errores:**

| Codigo | Cuando |
|--------|--------|
| 503 | Base de datos no accesible |

---

### `GET /`

Informacion basica de la API.

```bash
curl http://localhost:8080/
```

```json
{"message": "TUSSAM API", "version": "2.2.0", "docs": "/docs"}
```

---

### Endpoints de Sincronizacion

Todos los endpoints `POST /sync/*` requieren el header `X-API-Key`.

#### `POST /sync/all`

Sincronizacion completa: paradas + lineas + relaciones parada-linea.

```bash
curl -X POST http://localhost:8080/sync/all \
  -H "X-API-Key: tu-clave"
```

```json
{
  "message": "Sincronizacion completa",
  "paradas": 1038,
  "lineas": 50,
  "paradas_lineas": 2009
}
```

Si falla alguna fase, responde `200` con `message: "Sincronización parcial"` y el motivo en la clave correspondiente. Si fallan todas, responde `502` con los motivos en `detail`.

La sincronización completa hace unas 115 peticiones y tarda alrededor de 15 minutos, porque TUSSAM bloquea la IP durante 10 minutos si se superan unas 10 peticiones por minuto. Ajusta el tiempo de espera del cliente y del proxy. Si la IP ya está bloqueada, responde `502` e indica cuántos segundos faltan.

#### `POST /sync/paradas`

Solo sincroniza paradas desde la API de TUSSAM.

```bash
curl -X POST http://localhost:8080/sync/paradas -H "X-API-Key: tu-clave"
```

```json
{"message": "Se sincronizaron 1.038 paradas"}
```

#### `POST /sync/lineas`

Solo sincroniza lineas.

```bash
curl -X POST http://localhost:8080/sync/lineas -H "X-API-Key: tu-clave"
```

```json
{"message": "Se sincronizaron 50 lineas"}
```

#### `POST /sync/paradas-lineas`

Sincroniza las relaciones parada-linea (que lineas pasan por cada parada y en que sentido).

```bash
curl -X POST http://localhost:8080/sync/paradas-lineas -H "X-API-Key: tu-clave"
```

```json
{"message": "Se sincronizaron 2009 relaciones parada-linea"}
```

---

### Geocodificación de direcciones

La geocodificación de calles y números se ejecuta mediante un endpoint protegido de sincronización, no durante las peticiones públicas. Esto evita sobrecargar Nominatim y permite ejecutarla solo cuando hay nuevas paradas.

```bash
curl -X POST http://localhost:8080/sync/direcciones -H "X-API-Key: tu-clave"
```

La sincronización usa Nominatim (OpenStreetMap) con rate limiting automático (1 petición/segundo). Las direcciones se guardan directamente en la tabla `paradas`.

**Errores comunes a todos los endpoints de sync:**

| Codigo | Cuando |
|--------|--------|
| 403 | `X-API-Key` ausente o incorrecta |
| 409 | Ya hay una sincronizacion en curso |
| 502 | TUSSAM no responde, ha limitado la IP o ha devuelto datos incompletos. No se modifica el catalogo |
| 503 | `SYNC_API_KEY` no está configurada o usa un valor de ejemplo |

---

## Filtros Avanzados

Todos estos filtros se aplican al endpoint `/cercanas`.

### Bearing (orientacion)

Filtra paradas segun la direccion a la que mira el usuario. Fundamental cuando hay paradas en aceras opuestas de una calle.

```
        N (0°)
        |
  O ----+---- E (90°)
 (270°) |
        S (180°)
```

- `bearing`: grados (0 = Norte, 90 = Este, 180 = Sur, 270 = Oeste)
- `bearing_tolerance`: diferencia maxima permitida (default 60°). Paradas fuera de esta tolerancia se descartan.

```bash
# Mirando al sur, solo paradas en esa direccion (±45°)
curl "http://localhost:8080/cercanas?lat=37.3891&lon=-5.9845&bearing=180&bearing_tolerance=45"
```

Con bearing, la respuesta incluye `bearing` (rumbo hacia la parada) y `bearing_diff` (diferencia angular). Los resultados se ordenan por `bearing_diff` (menor diferencia primero).

### Filtrar por lineas

```bash
# Solo buses de las lineas 01, C4 y 21
curl "http://localhost:8080/cercanas?lat=37.3891&lon=-5.9845&lineas=01,C4,21"
```

Las lineas se convierten automaticamente a mayusculas (`c4` → `C4`).

### Filtrar por sentido

```bash
# Solo sentido 1 (ida)
curl "http://localhost:8080/cercanas?lat=37.3891&lon=-5.9845&sentido=1"
```

- `sentido=1`: ida
- `sentido=2`: vuelta
- Sin filtro: ambos sentidos

Buses con `sentido=null` (linea presente en ambos sentidos en esa parada) pasan siempre el filtro.

### Filtrar por tiempo maximo

```bash
# Solo buses que llegan en los proximos 10 minutos
curl "http://localhost:8080/cercanas?lat=37.3891&lon=-5.9845&tiempo_max=10"
```

Este filtro excluye tiempos negativos (buses ya en la parada).

### Incluir mapa

```bash
curl "http://localhost:8080/cercanas?lat=37.3891&lon=-5.9845&incluir_mapa=true"
```

Anade un campo `mapa_url` a cada parada con un enlace a OpenStreetMap:

```
https://www.openstreetmap.org/?mlat=37.39125&mlon=-5.984236#map=18/37.39125/-5.984236
```

---

## Formatos de Respuesta

### JSON (por defecto)

Formato estandar con envelope `ubicacion` + `paradas`. Ver seccion de `/cercanas`.

### GeoJSON

```bash
curl "http://localhost:8080/cercanas?lat=37.3891&lon=-5.9845&formato=geojson"
```

```json
{
  "type": "FeatureCollection",
  "features": [
    {
      "type": "Feature",
      "geometry": {
        "type": "Point",
        "coordinates": [-5.984236, 37.391250]
      },
      "properties": {
        "codigo": "889",
        "nombre": "Recaredo (San Roque)",
        "distancia": 66,
        "tiempos": [
          {
            "linea": "01",
            "color": "#f54129",
            "tiempo_minutos": 4,
            "destino": "HOSPITAL V.ROCIO",
            "distancia_metros": 783,
            "sentido": 1
          }
        ],
        "tiempos_status": "ok"
      }
    }
  ]
}
```

**Diferencias con formato JSON:**

- `coordinates` sigue el estandar GeoJSON: **[longitud, latitud]** (lon primero).
- `properties` solo incluye: `codigo`, `nombre`, `distancia`, `tiempos`, `tiempos_status` y, si los datos son de cache antigua, `stale` y `cached_at`.
- No incluye: `bearing`, `bearing_diff`, `calle`, `direccion_completa`, `mapa_url`, `latitud`, `longitud`.
- El envelope `ubicacion` no existe en GeoJSON.

Compatible con librerias de mapas como Leaflet, Mapbox GL y OpenLayers.

---

## Codigos de Error

| Codigo | Significado | Cuando ocurre |
|--------|-------------|---------------|
| 400 | Parametro invalido | lat/lon fuera de rango, bearing fuera de [0,360], sentido != 1 o 2, formato no soportado |
| 403 | No autorizado | Endpoint de sync sin `X-API-Key` o con clave incorrecta |
| 404 | No encontrado | `GET /paradas/{codigo}` y `GET /paradas/{codigo}/tiempos` con codigo inexistente |
| 409 | Conflicto | Endpoint de sync con otra sincronizacion en curso |
| 422 | Validacion fallida | Parametro fuera de rango (radio > 2000, max_paradas > 10, bearing_tolerance > 180, tiempo_max < 0) |
| 429 | Rate limit excedido | Mas de 60 req/min por dispositivo o 300 req/min por IP |
| 500 | Error interno | Error inesperado en `GET /paradas/{codigo}/tiempos` |
| 502 | Fallo del origen | Endpoint de sync cuando TUSSAM falla, limita la IP o devuelve datos incompletos |
| 503 | Servicio no disponible | Base de datos no accesible o endpoints de sync sin `SYNC_API_KEY` configurada |

Todas las respuestas de error siguen el formato:

```json
{"detail": "Descripcion del error"}
```

Las respuestas 422 (validacion de FastAPI) tienen formato extendido:

```json
{
  "detail": [
    {
      "type": "greater_than_equal",
      "loc": ["query", "radio"],
      "msg": "Input should be greater than or equal to 50",
      "input": "10"
    }
  ]
}
```

---

## Ejemplos Completos

### cURL

```bash
BASE="http://localhost:8080"

# Paradas cercanas con tiempos (endpoint principal)
curl "$BASE/cercanas?lat=37.3891&lon=-5.9845&max_paradas=2"

# Con bearing y filtro de linea
curl "$BASE/cercanas?lat=37.3891&lon=-5.9845&bearing=180&lineas=01,C4&sentido=1"

# Solo buses en los proximos 5 minutos
curl "$BASE/cercanas?lat=37.3891&lon=-5.9845&tiempo_max=5"

# Formato GeoJSON
curl "$BASE/cercanas?lat=37.3891&lon=-5.9845&formato=geojson"

# Con URL de mapa
curl "$BASE/cercanas?lat=37.3891&lon=-5.9845&incluir_mapa=true"

# Tiempos de una parada concreta
curl "$BASE/paradas/889/tiempos"

# Paradas de la linea 01
curl "$BASE/lineas/01/paradas"

# Sync completo (requiere API key)
curl -X POST "$BASE/sync/all" -H "X-API-Key: $SYNC_API_KEY"
```

### Python

```python
import httpx

BASE = "http://localhost:8080"
HEADERS = {"X-Device-ID": "mi-app-uuid-12345"}

# Paradas cercanas con tiempos
r = httpx.get(f"{BASE}/cercanas", params={
    "lat": 37.3891,
    "lon": -5.9845,
    "max_paradas": 2,
    "bearing": 180,
}, headers=HEADERS)

data = r.json()
for parada in data["paradas"]:
    print(f"{parada['nombre']} ({parada['distancia']}m)")
    for t in parada["tiempos"]:
        print(f"  Linea {t['linea']} -> {t['destino']} en {t['tiempo_minutos']} min")

# Tiempos de una parada concreta
r = httpx.get(f"{BASE}/paradas/889/tiempos", headers=HEADERS)
for t in r.json()["tiempos"]:
    print(f"Linea {t['linea']}: {t['tiempo_minutos']} min -> {t['destino']}")

# Todas las lineas
for linea in httpx.get(f"{BASE}/lineas", headers=HEADERS).json():
    print(f"Linea {linea['numero']}: {linea['nombre']} ({linea['color']})")

# Paradas de una linea
for p in httpx.get(f"{BASE}/lineas/01/paradas", headers=HEADERS).json():
    print(f"  [s{p['sentido']}] #{p['orden']} {p['nombre']}")

# Lineas que pasan por una parada
lineas = httpx.get(f"{BASE}/paradas/889/lineas", headers=HEADERS).json()
print(f"Parada 889: lineas {', '.join(lineas)}")

# Sync (requiere API key)
# Tarda unos 15 minutos: sin ampliar el timeout, httpx corta a los 5 segundos
r = httpx.post(f"{BASE}/sync/all", headers={"X-API-Key": "tu-clave"}, timeout=1800)
print(r.json())
```

### Node.js

```javascript
const BASE = "http://localhost:8080";
const HEADERS = { "X-Device-ID": "mi-app-uuid-12345" };

// Paradas cercanas con tiempos
const params = new URLSearchParams({
  lat: 37.3891, lon: -5.9845, max_paradas: 2, bearing: 180,
});
const res = await fetch(`${BASE}/cercanas?${params}`, { headers: HEADERS });
const data = await res.json();

for (const parada of data.paradas) {
  console.log(`${parada.nombre} (${parada.distancia}m)`);
  for (const t of parada.tiempos) {
    console.log(`  Linea ${t.linea} -> ${t.destino} en ${t.tiempo_minutos} min`);
  }
}

// Tiempos de una parada
const tiempos = await fetch(`${BASE}/paradas/889/tiempos`, { headers: HEADERS });
const td = await tiempos.json();
for (const t of td.tiempos) {
  console.log(`Linea ${t.linea}: ${t.tiempo_minutos} min -> ${t.destino}`);
}

// Todas las lineas
const lineas = await (await fetch(`${BASE}/lineas`, { headers: HEADERS })).json();
for (const l of lineas) {
  console.log(`Linea ${l.numero}: ${l.nombre} (${l.color})`);
}

// Sync (requiere API key)
const sync = await fetch(`${BASE}/sync/all`, {
  method: "POST",
  headers: { "X-API-Key": "tu-clave" },
});
console.log(await sync.json());
```

### Swift

```swift
import Foundation

let base = "http://localhost:8080"
let deviceId = UIDevice.current.identifierForVendor?.uuidString ?? UUID().uuidString

// Paradas cercanas con tiempos
func fetchCercanas(lat: Double, lon: Double, bearing: Double?) async throws -> [String: Any] {
    var components = URLComponents(string: "\(base)/cercanas")!
    components.queryItems = [
        URLQueryItem(name: "lat", value: "\(lat)"),
        URLQueryItem(name: "lon", value: "\(lon)"),
        URLQueryItem(name: "max_paradas", value: "3"),
    ]
    if let bearing = bearing {
        components.queryItems?.append(URLQueryItem(name: "bearing", value: "\(bearing)"))
    }

    var request = URLRequest(url: components.url!)
    request.addValue(deviceId, forHTTPHeaderField: "X-Device-ID")

    let (data, _) = try await URLSession.shared.data(for: request)
    return try JSONSerialization.jsonObject(with: data) as! [String: Any]
}

// Uso
let result = try await fetchCercanas(lat: 37.3891, lon: -5.9845, bearing: 180)
if let paradas = result["paradas"] as? [[String: Any]] {
    for parada in paradas {
        print("\(parada["nombre"]!) (\(parada["distancia"]!)m)")
        if let tiempos = parada["tiempos"] as? [[String: Any]] {
            for t in tiempos {
                print("  Linea \(t["linea"]!) -> \(t["destino"]!) en \(t["tiempo_minutos"]!) min")
            }
        }
    }
}
```

---

## Sincronizacion Automatica

La API incluye un scheduler integrado (APScheduler) que sincroniza datos automaticamente.

**Configuracion por defecto:** cada domingo a las 11:00 UTC.

| Variable | Default | Descripcion |
|----------|---------|-------------|
| `SYNC_ENABLED` | `true` | Activar/desactivar el scheduler |
| `SYNC_DAY` | `sun` | Dia (mon, tue, wed, thu, fri, sat, sun) |
| `SYNC_HOUR` | `11` | Hora UTC (0-23) |
| `SYNC_MINUTE` | `0` | Minuto (0-59) |

El scheduler ejecuta automaticamente:

1. Sync de paradas desde la API de TUSSAM, con las lineas activas en ese momento y las nocturnas (A1 a A8) de la madrugada siguiente
2. Sync de lineas
3. Sync de relaciones parada-linea
4. Geocodificacion de paradas nuevas (Nominatim)

Las fases 1 a 3 comparten un unico recorrido de la red (unas 115 peticiones, 15 minutos). Si la fase 1 (paradas) falla, se aborta todo el sync. Las fases 2-4 son independientes: si una falla, las demas continuan.

Para desactivar: `SYNC_ENABLED=false`.

---

## Arquitectura

### Estructura del proyecto

```
TUSSAM/
├── app/
│   ├── main.py              # Endpoints FastAPI + rate limiting + auth
│   ├── database.py           # SQLite: tablas, queries, cache
│   ├── env.py                # Lectura centralizada de variables de entorno
│   ├── scheduler.py          # Sync semanal automatico (APScheduler)
│   └── services/
│       └── tussam.py         # Cliente API TUSSAM + geocodificacion Nominatim
├── data/
│   └── tussam.db             # SQLite con datos precargados (1.038 paradas, 50 lineas)
├── tests/
│   ├── conftest.py           # Fixtures compartidas
│   ├── test_database.py      # Base de datos
│   ├── test_main.py          # Endpoints
│   ├── test_tussam_service.py # Servicio
│   ├── test_scheduler.py     # Scheduler
│   ├── test_regresiones.py   # Regresiones de la auditoria 2.1.0
│   └── test_e2e.py           # End-to-end con la API real
├── docs/
│   ├── API.md                # Esta documentacion
│   └── docker.md             # Despliegue con Docker
├── docker-compose.yml
├── Dockerfile
├── pyproject.toml
├── uv.lock                   # Versiones exactas de las dependencias
└── README.md
```

### Stack tecnologico

| Componente | Tecnologia | Rol |
|------------|------------|-----|
| Framework web | FastAPI | Endpoints REST async |
| Servidor | uvicorn | ASGI server |
| HTTP client | httpx | Peticiones async a TUSSAM y Nominatim |
| Base de datos | SQLite + aiosqlite | Almacenamiento local async |
| Scheduler | APScheduler | Sync semanal automatico |
| Contenedor | Docker | Despliegue |

### Fuentes de datos

1. **API de TUSSAM** (`reddelineas.tussam.es`): paradas, lineas, tiempos de llegada en tiempo real. Bloquea la IP durante 10 minutos (`429`, `Retry-After: 600`) en torno a la peticion 11 en un minuto, contando juntos tiempos y sincronizacion (medido en diciembre de 2026; TUSSAM no lo documenta). Por eso la API:
   - no envia mas de 9 peticiones por minuto (`TUSSAM_MAX_REQUESTS_PER_MINUTE`), lo que equivale a refrescar 9 paradas distintas por minuto entre todos los clientes;
   - comparte una sola llamada entre las peticiones simultaneas a la misma parada;
   - si recibe un bloqueo, no vuelve a consultar hasta que vence, y mientras sirve cache antigua o `unavailable`.

2. **Nominatim** (OpenStreetMap): geocodificacion inversa (coordenadas GPS → calle, numero, codigo postal). Limite: 1 peticion/segundo. Los resultados se guardan en la tabla `paradas`.

### Variables de entorno

| Variable | Default | Descripcion |
|----------|---------|-------------|
| `APP_ENV` | `development` | Entorno de ejecución (`production` aplica defaults más restrictivos) |
| `SYNC_API_KEY` | *(requerida)* | API key para endpoints `/sync/*` |
| `ALLOW_UNAUTHENTICATED_SYNC` | `false` | Permite sync sin API key solo para desarrollo local explícito |
| `ENABLE_DOCS` | `true` en dev, `false` en prod | Habilitar `/docs`, `/redoc` y `/openapi.json` |
| `CORS_ORIGINS` | `*` en dev, vacío en prod | Orígenes CORS separados por coma |
| `ALLOWED_HOSTS` | vacío | Hosts permitidos separados por coma |
| `TRUSTED_PROXY_IPS` | vacío | IPs de proxy de las que se acepta `X-Forwarded-For` para el rate limiting |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | IPs de las que uvicorn confía en las cabeceras `X-Forwarded-*` |
| `LOG_LEVEL` | `INFO` | Nivel de log de la aplicación |
| `TIEMPOS_CACHE_TTL_SECONDS` | `60` | TTL de cache fresca para tiempos |
| `TIEMPOS_STALE_TTL_SECONDS` | `600` | Tiempo máximo de cache antigua si TUSSAM falla |
| `TUSSAM_MAX_CONCURRENT_REQUESTS` | `4` | Concurrencia saliente máxima hacia TUSSAM |
| `TUSSAM_MAX_REQUESTS_PER_MINUTE` | `9` | Peticiones a TUSSAM por minuto, sumando usuarios y sync. TUSSAM bloquea la IP 10 minutos si se superan unas 10 |
| `TUSSAM_SYNC_REQUEST_DELAY_SECONDS` | `8.0` | Pausa entre peticiones de sincronización |
| `SYNC_MIN_COMPLETENESS_RATIO` | `0.8` | Proporción mínima del catálogo que un sync debe recuperar para darse por bueno |
| `SYNC_ENABLED` | `true` | Activar scheduler de sync semanal |
| `SYNC_DAY` | `sun` | Dia de sincronizacion |
| `SYNC_HOUR` | `11` | Hora UTC |
| `SYNC_MINUTE` | `0` | Minuto |

---

## Licencia

PolyForm Noncommercial License 1.0.0 - [686f6c61](https://github.com/686f6c61). Uso permitido solo con fines no comerciales; ver el fichero `LICENSE`.
