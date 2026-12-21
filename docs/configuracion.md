# Configuración

Toda la configuración se hace con variables de entorno. Esta es la única tabla de referencia: el resto de la documentación enlaza aquí para que los valores no se contradigan.

Un valor inválido no impide arrancar: se registra un aviso y se usa el valor por defecto. En las variables de programación, el valor inválido desactiva la sincronización semanal y queda registrado como error.

## Configuración mínima para producción

```bash
APP_ENV=production                          # desactiva /docs y activa HSTS
SYNC_API_KEY=<openssl rand -hex 32>         # protege los endpoints /sync/*
CORS_ORIGINS=https://tu-dominio.example     # vacío: ninguna web puede llamar a la API
ALLOWED_HOSTS=api.tu-dominio.example
TRUSTED_PROXY_IPS=<IP de tu proxy>          # solo si hay un proxy delante
```

Si hay un proxy y no se declara, todos los usuarios comparten el mismo límite de peticiones, porque la API solo ve la IP del proxy.

## Entorno y acceso

| Variable | Por defecto | Descripción |
|----------|-------------|-------------|
| `APP_ENV` | `development` | Con `production` se aplican valores más restrictivos |
| `SYNC_API_KEY` | *(vacía)* | Clave de los endpoints `/sync/*`. Sin ella responden `503` |
| `ALLOW_UNAUTHENTICATED_SYNC` | `false` | Permite sincronizar sin clave en desarrollo. Se rechaza en producción |
| `ENABLE_DOCS` | `true` en desarrollo, `false` en producción | Publica `/docs`, `/redoc` y `/openapi.json` |
| `CORS_ORIGINS` | `*` en desarrollo, vacío en producción | Orígenes permitidos, separados por comas |
| `ALLOWED_HOSTS` | *(vacío: todos)* | Hosts permitidos, separados por comas. `localhost` se añade siempre |
| `TRUSTED_PROXY_IPS` | *(vacío)* | IP de los proxies de los que se acepta `X-Forwarded-For`. No admite rangos |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | IP de las que uvicorn acepta las cabeceras `X-Forwarded-*` |
| `LOG_LEVEL` | `INFO` | Nivel de registro: `DEBUG`, `INFO`, `WARNING` o `ERROR` |

## Consultas a TUSSAM

TUSSAM bloquea la IP durante 10 minutos si se superan unas 10 peticiones por minuto. Subir estos límites suele empeorar el servicio.

| Variable | Por defecto | Descripción |
|----------|-------------|-------------|
| `TUSSAM_MAX_REQUESTS_PER_MINUTE` | `9` | Peticiones por minuto, sumando usuarios y sincronización |
| `TUSSAM_MAX_CONCURRENT_REQUESTS` | `4` | Peticiones simultáneas |
| `TUSSAM_SYNC_REQUEST_DELAY_SECONDS` | `8.0` | Pausa entre peticiones durante una sincronización |
| `TIEMPOS_CACHE_TTL_SECONDS` | `60` | Segundos durante los que un tiempo de llegada se considera reciente |
| `TIEMPOS_STALE_TTL_SECONDS` | `600` | Antigüedad máxima de los datos que se sirven si TUSSAM no responde |

## Sincronización

| Variable | Por defecto | Descripción |
|----------|-------------|-------------|
| `SYNC_ENABLED` | `true` | Activa la sincronización semanal |
| `SYNC_DAY` | `sun` | Día: `mon`, `tue`, `wed`, `thu`, `fri`, `sat` o `sun` |
| `SYNC_HOUR` | `11` | Hora UTC (0-23). Conviene que sea en pleno servicio diurno |
| `SYNC_MINUTE` | `0` | Minuto (0-59) |
| `SYNC_MIN_COMPLETENESS_RATIO` | `0.8` | Proporción mínima del catálogo actual que debe recuperarse para darlo por bueno |
