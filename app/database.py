"""
TUSSAM API - Módulo de Base de Datos
=====================================

Gestión de SQLite para almacenar:
- Paradas de TUSSAM (código, nombre, coordenadas GPS, dirección)
- Líneas de autobús
- Relaciones parada-línea (N:M con sentido y orden)
- Cache de tiempos de llegada (TTL: 1 minuto)

Usa una conexión persistente en modo WAL para mejor rendimiento en lecturas concurrentes.

Autor: 686f6c61 (https://github.com/686f6c61)
Versión: 2.2.1
Licencia: PolyForm Noncommercial 1.0.0 (uso no comercial)
"""

import asyncio
import json
import logging
import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import aiosqlite

from app.env import env_int

logger = logging.getLogger("tussam.database")


# Configuración
DATABASE_URL = "data/tussam.db"
CACHE_TTL_SECONDS = env_int("TIEMPOS_CACHE_TTL_SECONDS", 60)
STALE_CACHE_TTL_SECONDS = env_int("TIEMPOS_STALE_TTL_SECONDS", 600)

# Conexión persistente (se inicializa en startup, se cierra en shutdown)
_db: aiosqlite.Connection | None = None

# Lock global de escritura.
#
# aiosqlite serializa las sentencias en un único hilo, pero la conexión comparte
# una transacción implícita entre todas las corrutinas. Sin este lock, un
# `commit()` de una petición cualquiera puede confirmar a medias una transacción
# multi-sentencia en curso (p. ej. el reemplazo de las relaciones
# parada-línea), dejando la base de datos en un estado parcial imposible de
# revertir. Serializar toda escritura bajo un único lock garantiza que cada
# transacción completa sea atómica frente a las demás.
_write_lock: asyncio.Lock | None = None


def _get_write_lock() -> asyncio.Lock:
    """Devuelve el lock de escritura, creándolo de forma perezosa.

    Se crea dentro del event loop en ejecución para evitar vincularlo a un bucle
    equivocado (relevante en los tests, que crean un loop por caso).
    """
    global _write_lock
    if _write_lock is None:
        _write_lock = asyncio.Lock()
    return _write_lock


@asynccontextmanager
async def _write_transaction() -> AsyncIterator[aiosqlite.Connection]:
    """Ejecuta un bloque de escrituras como una transacción completa.

    Confirma al salir y revierte ante cualquier fallo. Como toda la aplicación
    comparte una conexión, una transacción fallida sin revertir quedaría abierta
    y la confirmaría a medias el siguiente ``commit()`` de otra petición. Se
    captura ``BaseException`` para cubrir también la cancelación de la tarea.

    Yields:
        La conexión compartida, con el lock de escritura adquirido.
    """
    db = await get_db()
    async with _get_write_lock():
        try:
            yield db
            await db.commit()
        except BaseException:
            await db.rollback()
            raise


PARADA_COLUMNS = (
    "codigo, nombre, latitud, longitud, calle, numero, codigo_postal, "
    "municipio, provincia, comunidad_autonoma, direccion_completa, updated_at"
)


def _now_iso() -> str:
    """SQLite no necesita adaptadores de datetime si guardamos ISO explícito.

    Se usa UTC de forma consistente en toda la aplicación (el scheduler también
    razona en UTC), evitando saltos de una hora en el TTL de cache por cambios
    de horario de verano o despliegues en zonas distintas.
    """
    return datetime.now(UTC).isoformat(timespec="seconds")


async def get_db() -> aiosqlite.Connection:
    """
    Devuelve la conexión persistente a SQLite (singleton).
    
    Se crea una sola vez al iniciar la aplicación y se reutiliza en todas
    las queries. Esto evita el coste de abrir/cerrar conexiones por petición.
    
    SQLite en modo WAL (Write-Ahead Logging) permite lecturas concurrentes
    sin bloquearse entre sí. El busy_timeout de 5s evita errores "database
    is locked" cuando coinciden una escritura y una lectura.

    Las consultas de varias filas deben usar ``execute_fetchall``: con ``execute``
    y ``fetchall`` por separado, una escritura puede colarse entre ambos y alterar
    las filas de un cursor abierto (se han visto columnas a ``None``).
    """
    global _db
    if _db is None:
        _db = await aiosqlite.connect(DATABASE_URL)
        await _db.execute("PRAGMA journal_mode=WAL")
        await _db.execute("PRAGMA busy_timeout=5000")
        _db.row_factory = aiosqlite.Row  # Acceso a columnas por nombre
    return _db


async def close_db():
    """Cierra la conexión persistente y resetea el lock de escritura."""
    global _db, _write_lock
    if _db is not None:
        await _db.close()
        _db = None
    # El lock queda ligado al event loop en su primer uso; al cerrar la
    # aplicación lo descartamos para que un arranque posterior (o un test con
    # otro bucle) obtenga uno nuevo y válido.
    _write_lock = None


async def db_health() -> bool:
    """Verifica que la base de datos responde.

    Registra la causa del fallo: sin log, un contenedor marcado como *unhealthy*
    no da ninguna pista al operador de por qué la base de datos no responde.
    """
    try:
        db = await get_db()
        await db.execute("SELECT 1")
        return True
    except Exception:
        logger.exception("Health check de base de datos fallido")
        return False


async def init_db():
    """
    Inicializa la base de datos creando las tablas necesarias.
    Se ejecuta automáticamente al iniciar la aplicación.
    """
    db = await get_db()

    # Tabla de paradas de TUSSAM
    await db.execute("""
        CREATE TABLE IF NOT EXISTS paradas (
            codigo TEXT PRIMARY KEY,
            nombre TEXT NOT NULL,
            latitud REAL NOT NULL,
            longitud REAL NOT NULL,
            calle TEXT,
            numero TEXT,
            codigo_postal TEXT,
            municipio TEXT,
            provincia TEXT,
            comunidad_autonoma TEXT,
            direccion_completa TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Migración: añadir columnas de dirección si no existen
    for col, col_type in [
        ("codigo_postal", "TEXT"),
        ("municipio", "TEXT"),
        ("provincia", "TEXT"),
        ("comunidad_autonoma", "TEXT"),
        ("direccion_completa", "TEXT"),
    ]:
        try:
            await db.execute(f"ALTER TABLE paradas ADD COLUMN {col} {col_type}")
        except Exception as e:
            if "duplicate column name" not in str(e).lower():
                raise

    # Tabla de líneas de TUSSAM
    await db.execute("""
        CREATE TABLE IF NOT EXISTS lineas (
            numero TEXT PRIMARY KEY,
            nombre TEXT NOT NULL,
            color TEXT NOT NULL,
            sublinea INTEGER,
            hora_inicio_ida TEXT,
            hora_fin_ida TEXT,
            hora_inicio_vuelta TEXT,
            hora_fin_vuelta TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Migración: añadir columnas de horarios si no existen.
    #
    # `sublinea` se declara INTEGER para ser coherente con el CREATE TABLE; el
    # resto son TEXT. Solo se ignora el error de "columna duplicada" (la columna
    # ya existe); cualquier otro error —disco lleno, fichero de solo lectura,
    # base bloqueada— debe propagarse en el arranque en lugar de dejar la app
    # funcionando con un esquema incompleto que reventaría en cada consulta.
    for col, col_type in [
        ("sublinea", "INTEGER"),
        ("hora_inicio_ida", "TEXT"),
        ("hora_fin_ida", "TEXT"),
        ("hora_inicio_vuelta", "TEXT"),
        ("hora_fin_vuelta", "TEXT"),
    ]:
        try:
            await db.execute(f"ALTER TABLE lineas ADD COLUMN {col} {col_type}")
        except Exception as e:
            if "duplicate column name" not in str(e).lower():
                raise

    # Relación N:M entre paradas y líneas
    await db.execute("""
        CREATE TABLE IF NOT EXISTS paradas_lineas (
            parada_codigo TEXT NOT NULL,
            linea_numero TEXT NOT NULL,
            sentido INTEGER NOT NULL,
            orden INTEGER NOT NULL,
            PRIMARY KEY (parada_codigo, linea_numero, sentido),
            FOREIGN KEY (parada_codigo) REFERENCES paradas(codigo),
            FOREIGN KEY (linea_numero) REFERENCES lineas(numero)
        )
    """)

    # Cache de tiempos de llegada
    await db.execute("""
        CREATE TABLE IF NOT EXISTS tiempos_cache (
            parada_codigo TEXT PRIMARY KEY,
            tiempos_json TEXT NOT NULL,
            cached_at TIMESTAMP NOT NULL
        )
    """)

    await db.commit()


# ---------------------------------------------------------------------------
# Paradas
# ---------------------------------------------------------------------------

async def get_all_paradas_from_db() -> list[dict]:
    """Obtiene todas las paradas de la base de datos."""
    db = await get_db()
    db.row_factory = aiosqlite.Row
    rows = await db.execute_fetchall(
        f"SELECT {PARADA_COLUMNS} FROM paradas ORDER BY codigo"
    )
    return [dict(row) for row in rows]


async def count_paradas() -> int:
    """Cuenta paradas sin cargar la tabla completa."""
    db = await get_db()
    async with db.execute("SELECT COUNT(*) FROM paradas") as cursor:
        row = await cursor.fetchone()
        return int(row[0])


async def count_lineas() -> int:
    """Cuenta líneas sin cargar la tabla completa."""
    db = await get_db()
    async with db.execute("SELECT COUNT(*) FROM lineas") as cursor:
        row = await cursor.fetchone()
        return int(row[0])


async def count_paradas_lineas() -> int:
    """Cuenta relaciones parada-línea sin cargar la tabla completa."""
    db = await get_db()
    async with db.execute("SELECT COUNT(*) FROM paradas_lineas") as cursor:
        row = await cursor.fetchone()
        return int(row[0])


async def save_parada(
    codigo: str,
    nombre: str,
    latitud: float,
    longitud: float,
    calle: str | None = None,
    numero: str | None = None,
):
    """Guarda una sola parada en la base de datos."""
    async with _write_transaction() as db:
        await db.execute(
            """
            INSERT OR REPLACE INTO paradas (codigo, nombre, latitud, longitud, calle, numero, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
            (codigo, nombre, latitud, longitud, calle, numero, _now_iso()),
        )


async def save_paradas_batch(paradas: list[dict]):
    """
    Guarda múltiples paradas. Preserva las columnas de dirección
    si la parada ya existe y la nueva no trae calle.
    """
    async with _write_transaction() as db:
        for p in paradas:
            calle = p.get("calle")
            if calle:
                await db.execute(
                    """
                    INSERT INTO paradas (codigo, nombre, latitud, longitud, calle, numero, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(codigo) DO UPDATE SET
                        nombre = excluded.nombre,
                        latitud = excluded.latitud,
                        longitud = excluded.longitud,
                        calle = excluded.calle,
                        numero = excluded.numero,
                        updated_at = excluded.updated_at
                    """,
                    (p["codigo"], p["nombre"], p["latitud"], p["longitud"],
                     calle, p.get("numero"), _now_iso()),
                )
            else:
                await db.execute(
                    """
                    INSERT INTO paradas (codigo, nombre, latitud, longitud, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(codigo) DO UPDATE SET
                        nombre = excluded.nombre,
                        latitud = excluded.latitud,
                        longitud = excluded.longitud,
                        updated_at = excluded.updated_at
                """,
                    (p["codigo"], p["nombre"], p["latitud"], p["longitud"], _now_iso()),
                )


async def get_parada_by_codigo(codigo: str) -> dict | None:
    """Obtiene una parada específica por su código."""
    db = await get_db()
    db.row_factory = aiosqlite.Row
    async with db.execute(
        f"SELECT {PARADA_COLUMNS} FROM paradas WHERE codigo = ?", (codigo,)
    ) as cursor:
        row = await cursor.fetchone()
        return dict(row) if row else None


# ---------------------------------------------------------------------------
# Líneas
# ---------------------------------------------------------------------------

async def get_lineas_from_db() -> list[dict]:
    """Obtiene todas las líneas con horarios y sublinea."""
    db = await get_db()
    db.row_factory = aiosqlite.Row
    rows = await db.execute_fetchall(
        "SELECT numero, nombre, color, sublinea, "
        "hora_inicio_ida, hora_fin_ida, "
        "hora_inicio_vuelta, hora_fin_vuelta, "
        "updated_at FROM lineas ORDER BY numero"
    )
    return [dict(row) for row in rows]


async def save_lineas_batch(lineas: list[dict]):
    """Guarda múltiples líneas con horarios y sublinea."""
    async with _write_transaction() as db:
        for linea in lineas:
            await db.execute(
                """
                INSERT OR REPLACE INTO lineas
                (numero, nombre, color, sublinea,
                 hora_inicio_ida, hora_fin_ida, hora_inicio_vuelta, hora_fin_vuelta,
                 updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    linea["numero"], linea["nombre"], linea["color"],
                    linea.get("sublinea"),
                    linea.get("hora_inicio_ida"), linea.get("hora_fin_ida"),
                    linea.get("hora_inicio_vuelta"), linea.get("hora_fin_vuelta"),
                    _now_iso(),
                ),
            )


# ---------------------------------------------------------------------------
# Geografía: Haversine y bounding box
#
# La fórmula de Haversine calcula la distancia ortodrómica (línea recta sobre
# la esfera terrestre). El bounding box es un prefiltro rápido que descarta
# paradas fuera de un rectángulo antes de aplicar el cálculo exacto.
# ---------------------------------------------------------------------------

# Aproximación: 1 grado de latitud ≈ 111 320 m en el ecuador
_LAT_M_PER_DEG = 111_320


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    Distancia en metros entre dos puntos geográficos (fórmula de Haversine).

    A diferencia de la distancia euclídea, tiene en cuenta la curvatura terrestre.
    Para Sevilla (lat ~37.4°), el error de simplificar es < 0.01% dado que el
    radio de búsqueda máximo es 2 km.

    Returns:
        Distancia en metros
    """
    R = 6_371_000  # Radio medio de la Tierra en metros
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)

    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    return 2 * R * math.asin(math.sqrt(a))


def bounding_box(lat: float, lon: float, radio_m: float) -> tuple:
    """
    Caja delimitadora rectangular para un radio dado.

    En lugar de calcular Haversine para las 1.055 paradas, primero filtramos
    por coordenadas (2 comparaciones numéricas vs 6 funciones trigonométricas).
    Esto descarta ~85% de las paradas en una búsqueda típica de 300m.

    El radio se multiplica por 1.1 para cubrir paradas en las esquinas de la caja
    que podrían quedar fuera por la diferencia entre círculo y cuadrado.

    Returns:
        (lat_min, lat_max, lon_min, lon_max)
    """
    delta_lat = radio_m / _LAT_M_PER_DEG
    delta_lon = radio_m / (_LAT_M_PER_DEG * math.cos(math.radians(lat)))
    return (lat - delta_lat, lat + delta_lat, lon - delta_lon, lon + delta_lon)


# ---------------------------------------------------------------------------
# Cache de tiempos
# ---------------------------------------------------------------------------

async def get_cached_tiempos(parada_codigo: str) -> dict | None:
    """
    Obtiene los tiempos de llegada cacheados para una parada.
    Devuelve None si no existe o ha expirado.
    """
    return await _get_tiempos_cache(
        parada_codigo,
        max_age_seconds=CACHE_TTL_SECONDS,
        include_metadata=False,
    )


async def get_stale_cached_tiempos(
    parada_codigo: str,
    max_age_seconds: int = STALE_CACHE_TTL_SECONDS,
) -> dict | None:
    """
    Obtiene cache expirada como fallback si TUSSAM no responde.

    La respuesta incluye metadatos para que los clientes puedan distinguir datos
    antiguos de una consulta fresca.
    """
    cached = await _get_tiempos_cache(
        parada_codigo,
        max_age_seconds=max_age_seconds,
        include_metadata=True,
    )
    if cached is None:
        return None
    cached["stale"] = True
    return cached


async def _get_tiempos_cache(
    parada_codigo: str,
    max_age_seconds: int,
    include_metadata: bool,
) -> dict | None:
    db = await get_db()
    db.row_factory = aiosqlite.Row
    async with db.execute(
        "SELECT * FROM tiempos_cache WHERE parada_codigo = ?", (parada_codigo,)
    ) as cursor:
        row = await cursor.fetchone()
        if row:
            cached_at = datetime.fromisoformat(row["cached_at"])
            # Retrocompatibilidad: las filas escritas antes de migrar a UTC son
            # naive; se interpretan como UTC para poder compararlas sin error.
            if cached_at.tzinfo is None:
                cached_at = cached_at.replace(tzinfo=UTC)
            if datetime.now(UTC) - cached_at <= timedelta(seconds=max_age_seconds):
                try:
                    data = json.loads(row["tiempos_json"])
                    if include_metadata:
                        data["cached_at"] = row["cached_at"]
                    return data
                except json.JSONDecodeError:
                    logger.error("Cache corrupto para parada %s, eliminando", parada_codigo)
                    async with _write_transaction():
                        await db.execute(
                            "DELETE FROM tiempos_cache WHERE parada_codigo = ?", (parada_codigo,)
                        )
    return None


async def save_tiempos_cache(parada_codigo: str, tiempos: dict):
    """Guarda los tiempos de llegada en el cache."""
    async with _write_transaction() as db:
        await db.execute(
            """
            INSERT OR REPLACE INTO tiempos_cache (parada_codigo, tiempos_json, cached_at)
            VALUES (?, ?, ?)
        """,
            (parada_codigo, json.dumps(tiempos), _now_iso()),
        )


async def purge_tiempos_cache(max_age_seconds: int = STALE_CACHE_TTL_SECONDS) -> int:
    """Elimina del cache las filas más antiguas que ``max_age_seconds``.

    Sin esta limpieza la tabla ``tiempos_cache`` crecería indefinidamente si se
    consultan códigos de parada distintos (incluidos los inexistentes). Se
    invoca desde el scheduler tras cada sincronización.

    Returns:
        Número de filas eliminadas.
    """
    cutoff = (
        datetime.now(UTC) - timedelta(seconds=max_age_seconds)
    ).isoformat(timespec="seconds")
    async with _write_transaction() as db:
        cursor = await db.execute(
            "DELETE FROM tiempos_cache WHERE cached_at < ?", (cutoff,)
        )
        return cursor.rowcount if cursor.rowcount is not None else 0


# ---------------------------------------------------------------------------
# Geocodificación de direcciones
# ---------------------------------------------------------------------------

async def get_paradas_sin_direccion() -> list[dict]:
    """Obtiene paradas que no tienen calle asignada."""
    db = await get_db()
    db.row_factory = aiosqlite.Row
    rows = await db.execute_fetchall(
        "SELECT codigo, nombre, latitud, longitud FROM paradas WHERE calle IS NULL OR calle = ''"
    )
    return [dict(row) for row in rows]


async def update_parada_direccion(
    codigo: str, calle: str, numero: str,
    codigo_postal: str, municipio: str, provincia: str,
    comunidad_autonoma: str, direccion_completa: str,
):
    """Actualiza todos los campos de dirección de una parada."""
    async with _write_transaction() as db:
        await db.execute(
            """
            UPDATE paradas
            SET calle = ?, numero = ?, codigo_postal = ?,
                municipio = ?, provincia = ?, comunidad_autonoma = ?,
                direccion_completa = ?
            WHERE codigo = ?
        """,
            (calle, numero, codigo_postal, municipio, provincia,
             comunidad_autonoma, direccion_completa, codigo),
        )


# ---------------------------------------------------------------------------
# Relaciones parada-línea
# ---------------------------------------------------------------------------

async def save_paradas_lineas_batch(relaciones: list[dict]):
    """Reemplaza las relaciones parada-línea por las recibidas.

    Las lecturas concurrentes usan la misma conexión y, por tanto, ven los
    cambios aún sin confirmar. Por eso no se vacía la tabla antes de rellenarla:
    se prepara el nuevo contenido en una tabla temporal, se vuelca encima del
    actual y solo entonces se borran las relaciones que ya no existen. Entre
    sentencias, un lector ve como mucho relaciones de más, nunca de menos.

    Solo se borran relaciones de las líneas recibidas: TUSSAM lista únicamente las
    que están en servicio, así que la ausencia de una línea no implica su baja.
    """
    if not relaciones:
        logger.warning("save_paradas_lineas_batch llamado con lista vacía")
        return

    async with _write_transaction() as db:
        # Se vacía en vez de usar DROP: SQLite rechaza el DROP («database table is
        # locked») si otra corrutina tiene una lectura abierta en esta conexión.
        await db.execute("""
            CREATE TEMP TABLE IF NOT EXISTS nuevas_relaciones (
                parada_codigo TEXT, linea_numero TEXT, sentido INTEGER, orden INTEGER,
                PRIMARY KEY (parada_codigo, linea_numero, sentido)
            )
        """)
        await db.execute("DELETE FROM nuevas_relaciones")
        await db.executemany(
            """
            INSERT OR IGNORE INTO nuevas_relaciones
            VALUES (:parada_codigo, :linea_numero, :sentido, :orden)
            """,
            relaciones,
        )
        await db.execute("""
            INSERT OR REPLACE INTO paradas_lineas (parada_codigo, linea_numero, sentido, orden)
            SELECT parada_codigo, linea_numero, sentido, orden FROM nuevas_relaciones
        """)
        await db.execute("""
            DELETE FROM paradas_lineas
            WHERE linea_numero IN (SELECT linea_numero FROM nuevas_relaciones)
            AND (parada_codigo, linea_numero, sentido) NOT IN (
                SELECT parada_codigo, linea_numero, sentido FROM nuevas_relaciones
            )
        """)


async def parada_exists(codigo: str) -> bool:
    """Comprueba si una parada existe en el catálogo."""
    db = await get_db()
    async with db.execute(
        "SELECT 1 FROM paradas WHERE codigo = ? LIMIT 1", (codigo,)
    ) as cursor:
        return await cursor.fetchone() is not None


async def linea_exists(linea_numero: str) -> bool:
    """Comprueba si una línea existe en el catálogo."""
    db = await get_db()
    async with db.execute(
        "SELECT 1 FROM lineas WHERE numero = ? LIMIT 1", (linea_numero,)
    ) as cursor:
        return await cursor.fetchone() is not None


async def get_lineas_de_parada(parada_codigo: str) -> list[str]:
    """Obtiene las líneas que pasan por una parada."""
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT DISTINCT linea_numero FROM paradas_lineas WHERE parada_codigo = ? ORDER BY linea_numero",
        (parada_codigo,),
    )
    return [row[0] for row in rows]


async def get_sentidos_for_parada(parada_codigo: str) -> dict:
    """
    Devuelve los sentidos de cada línea en una parada.

    Returns:
        Dict {linea_numero: [sentido, ...]} ej: {"01": [1], "C4": [1, 2]}
    """
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT linea_numero, sentido FROM paradas_lineas WHERE parada_codigo = ? ORDER BY linea_numero, sentido",
        (parada_codigo,),
    )
    result = {}
    for linea, sentido in rows:
        result.setdefault(linea, []).append(sentido)
    return result


async def get_paradas_de_linea(linea_numero: str) -> list[dict]:
    """Obtiene las paradas de una línea ordenadas por sentido y orden."""
    db = await get_db()
    db.row_factory = aiosqlite.Row
    rows = await db.execute_fetchall(
        """
        SELECT
            pl.sentido, pl.orden,
            p.codigo, p.nombre, p.latitud, p.longitud,
            p.calle, p.numero, p.codigo_postal, p.municipio,
            p.provincia, p.comunidad_autonoma,
            p.direccion_completa, p.updated_at
        FROM paradas_lineas pl
        JOIN paradas p ON p.codigo = pl.parada_codigo
        WHERE pl.linea_numero = ?
        ORDER BY pl.sentido, pl.orden
    """,
        (linea_numero,),
    )
    return [dict(row) for row in rows]
