# Despliegue con Docker

Guía para levantar la API de TUSSAM con Docker. El repositorio incluye `Dockerfile` y `docker-compose.yml` listos para usar.

## Requisitos

- [Docker](https://docs.docker.com/get-docker/) >= 20.10
- [Docker Compose](https://docs.docker.com/compose/install/) >= 2.0

## Inicio rápido

```bash
git clone https://github.com/686f6c61/API-TUSSAM.git
cd API-TUSSAM

# Configurar API key para endpoints de sync
export SYNC_API_KEY=$(openssl rand -hex 32)

# Arrancar
docker compose up -d

# Verificar
curl http://localhost:8081/health
# {"status":"ok","db":"connected","paradas_en_db":1038,"version":"2.1.1"}
```

La API estará disponible en `http://localhost:8081`. La base de datos incluida (`data/tussam.db`) ya contiene 1.038 paradas, 50 líneas y 2.009 relaciones.

### Sin clonar el repositorio

La imagen publicada admite amd64 y arm64 e incluye la base de datos:

```bash
docker run -d --name tussam-api -p 8081:8080 \
  --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
  -e SYNC_API_KEY="$SYNC_API_KEY" \
  -v tussam-data:/app/data \
  --restart unless-stopped \
  ghcr.io/686f6c61/api-tussam:latest
```

Con `--read-only`, el volumen es imprescindible: sin él, SQLite no puede escribir y la API no arranca.

## Configuración del contenedor

La definición completa está en [`docker-compose.yml`](../docker-compose.yml) y [`Dockerfile`](../Dockerfile). Estas son las decisiones que conviene conocer al desplegar:

| Aspecto | Configuración | Motivo |
|---------|---------------|--------|
| Puerto | `8081` del host al `8080` del contenedor | Un puerto alto no exige privilegios |
| Datos | `./data` montado en `/app/data` | La base de datos sobrevive a reinicios y reconstrucciones |
| Usuario | `tussam` (UID 100, GID 101) | El proceso no se ejecuta como root |
| Sistema de ficheros | Solo lectura, salvo `/app/data` y `/tmp` | Un fallo explotado no puede modificar el código |
| Capacidades | Ninguna, con `no-new-privileges` | La API no necesita ninguna |
| Salud | `HEALTHCHECK` en la imagen, cada 30 s | También funciona con `docker run`, sin Compose |

## Variables de entorno

| Variable | Default | Descripción |
|----------|---------|-------------|
| `APP_ENV` | `development` | Entorno de ejecución (`production` aplica defaults más restrictivos) |
| `SYNC_API_KEY` | *(requerida)* | Clave para proteger `/sync/*` |
| `ALLOW_UNAUTHENTICATED_SYNC` | `false` | Permite sync sin API key solo para desarrollo local explícito |
| `ENABLE_DOCS` | `true` en dev, `false` en prod | Habilitar `/docs`, `/redoc` y `/openapi.json` |
| `CORS_ORIGINS` | `*` en dev, vacío en prod | Orígenes CORS separados por coma |
| `ALLOWED_HOSTS` | vacío | Hosts permitidos separados por coma |
| `TRUSTED_PROXY_IPS` | vacío | IPs de proxy de las que se acepta `X-Forwarded-For` para el rate limiting |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | IPs de las que uvicorn confía en las cabeceras `X-Forwarded-*` |
| `TIEMPOS_CACHE_TTL_SECONDS` | `60` | TTL de cache fresca para tiempos de llegada |
| `TIEMPOS_STALE_TTL_SECONDS` | `600` | Tiempo máximo para devolver cache antigua si TUSSAM falla |
| `TUSSAM_MAX_CONCURRENT_REQUESTS` | `4` | Límite de concurrencia saliente hacia TUSSAM |
| `TUSSAM_MAX_REQUESTS_PER_MINUTE` | `9` | Peticiones a TUSSAM por minuto, sumando usuarios y sync. TUSSAM bloquea la IP 10 minutos si se superan unas 10 |
| `TUSSAM_SYNC_REQUEST_DELAY_SECONDS` | `8.0` | Pausa entre peticiones de sincronización a TUSSAM |
| `SYNC_MIN_COMPLETENESS_RATIO` | `0.8` | Proporción mínima del catálogo que un sync debe recuperar para darse por bueno |
| `SYNC_ENABLED` | `true` | Activar sincronización semanal automática |
| `SYNC_DAY` | `sun` | Día de la semana (`mon`-`sun`) |
| `SYNC_HOUR` | `11` | Hora UTC (0-23) |
| `SYNC_MINUTE` | `0` | Minuto (0-59) |
| `LOG_LEVEL` | `INFO` | Nivel de log de la aplicación |

```bash
# Opción 1: variable de entorno
export SYNC_API_KEY=$(openssl rand -hex 32)
docker compose up -d

# Opción 2: archivo .env (no subir al repo)
echo "SYNC_API_KEY=$(openssl rand -hex 32)" > .env
docker compose up -d
```

## Persistencia de datos

El volumen `./data:/app/data` garantiza que la DB sobreviva a rebuilds y reinicios.

```bash
# Backup (con el servicio parado: en modo WAL puede haber datos fuera del .db)
docker compose stop
cp data/tussam.db data/tussam.db.backup
docker compose start

# Restaurar
docker compose down
cp data/tussam.db.backup data/tussam.db
docker compose up -d
```

## Comandos útiles

```bash
docker compose logs -f tussam     # logs en tiempo real
docker compose ps                  # estado del contenedor
docker compose restart tussam      # reiniciar
docker compose down                # parar
docker compose up -d --build       # rebuild tras cambios de código
docker compose exec tussam bash    # shell dentro del contenedor
```

## Verificar que funciona

```bash
# Health check
curl http://localhost:8081/health

# Paradas cercanas a Puerta de Carmona
curl "http://localhost:8081/cercanas?lat=37.3886&lon=-5.9850&max_paradas=2"

# Sincronización manual (requiere API key; tarda unos 13 minutos)
curl -X POST http://localhost:8081/sync/all -H "X-API-Key: $SYNC_API_KEY"
```

## Cambiar el puerto

```yaml
ports:
  - "3000:8080"
```

```bash
docker compose down && docker compose up -d
```

## Actualizar a una nueva versión

```bash
# Con Compose
git pull
docker compose build --pull   # actualiza también la imagen base
docker compose up -d

# Con la imagen publicada: descarga la nueva y recrea el contenedor
docker pull ghcr.io/686f6c61/api-tussam:latest
docker rm -f tussam-api   # los datos siguen en el volumen tussam-data
```

El volumen conserva tu base de datos: una imagen nueva no reemplaza los datos ya existentes.

## Troubleshooting

### Puerto en uso

```bash
lsof -i :8081
```

Cambiar el puerto en `docker-compose.yml`.

### Health check falla (`unhealthy`)

```bash
docker compose exec tussam python3 -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8080/health').read())"
docker compose logs --tail 50 tussam
```

### La base de datos no se puede escribir (`readonly database`, `unable to open database file`)

En Linux, la carpeta `data` del host debe pertenecer al usuario del contenedor. SQLite crea ficheros auxiliares junto a la base de datos, así que hace falta permiso sobre la carpeta, no solo sobre el fichero.

```bash
sudo chown -R 100:101 data
docker compose restart tussam
```

---

Para la documentación completa de endpoints, parámetros y ejemplos, ver [API.md](API.md).
