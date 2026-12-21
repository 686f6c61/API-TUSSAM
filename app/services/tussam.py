"""
TUSSAM API - Servicio de TUSSAM
==============================

Cliente para la API de TUSSAM y Nominatim (OpenStreetMap).
Gestiona:
- Obtención de paradas desde la API de TUSSAM
- Obtención de tiempos de llegada
- Geocodificación de coordenadas a direcciones
- Sincronización de datos

Autor: 686f6c61 (https://github.com/686f6c61)
Versión: 2.2.0
Licencia: PolyForm Noncommercial 1.0.0 (uso no comercial)
"""

import asyncio
import json
import logging
import math
import sqlite3
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from weakref import WeakValueDictionary
from zoneinfo import ZoneInfo

import httpx

import app.database as db
from app.env import env_float, env_int

# La configuración del logging es responsabilidad del arranque de la aplicación
# (o del servidor: uvicorn/gunicorn). Llamar a logging.basicConfig al importar
# un módulo sobreescribiría esa configuración global de forma inesperada.
logger = logging.getLogger(__name__)

# URLs de las APIs externas
BASE_URL = "https://reddelineas.tussam.es"
NOMINATIM_API_URL = "https://nominatim.openstreetmap.org/reverse"

# La API de TUSSAM interpreta la fecha de la consulta en hora local de Sevilla,
# mientras que el contenedor corre en UTC.
TUSSAM_TIMEZONE = ZoneInfo("Europe/Madrid")

# Cloudflare bloquea la IP 10 minutos en torno a la petición 11 de una ventana de
# más de 20 segundos (medido el 21-12-2026); se asume que es de un minuto.
TUSSAM_WINDOW_SECONDS = 60.0
# Espera máxima por un turno: un usuario prefiere una respuesta sin tiempos a una
# petición colgada; un sync puede aguardar.
MAX_ESPERA_USUARIO_SECONDS = 10.0
MAX_ESPERA_SYNC_SECONDS = 300.0
# Un Retry-After mayor no se espera: se deja de consultar hasta que venza.
MAX_RETRY_AFTER_SECONDS = 60
# Tiempo durante el que las fases de un sync comparten el mismo recorrido.
RECORRIDO_TTL_SECONDS = 600


def _texto(campo: object) -> str:
    """Extrae ``campo["texto"]`` tolerando nulos o tipos inesperados del origen."""
    texto = campo.get("texto") if isinstance(campo, dict) else None
    return texto if isinstance(texto, str) else ""


class RespuestaInvalidaError(httpx.HTTPError):
    """TUSSAM respondió, pero con un contenido que no se puede interpretar.

    Hereda de ``httpx.HTTPError`` para que reciba el mismo trato que un fallo de
    red (cache antigua o ``unavailable``) y nunca se confunda con «no hay buses».
    """


class OrigenLimitadoError(httpx.HTTPError):
    """No se consulta TUSSAM para no provocar o prolongar un bloqueo de la IP."""


@dataclass(frozen=True)
class RecorridoRed:
    """Resultado de recorrer todas las líneas de TUSSAM en ambos sentidos.

    Attributes:
        lineas: Líneas disponibles, con el formato original.
        nodos: Paradas de cada recorrido, como ``(línea, sentido, paradas)``.
        fallos: Número de consultas de nodos que no se pudieron completar.
    """

    lineas: list[dict]
    nodos: list[tuple[str, int, list[dict]]]
    fallos: int


class TussamService:
    """
    Servicio principal para interactuar con la API de TUSSAM.

    Maneja:
    - Peticiones a la API de TUSSAM (tiempos, paradas, líneas)
    - Geocodificación con Nominatim (OpenStreetMap)
    - Cacheo de resultados
    """

    def __init__(self):
        self.max_concurrent_tussam_requests = env_int(
            "TUSSAM_MAX_CONCURRENT_REQUESTS", 4
        )
        self.sync_request_delay_seconds = env_float(
            "TUSSAM_SYNC_REQUEST_DELAY_SECONDS", 8.0
        )
        # Turnos de salida ya concedidos (reloj monótono), los más recientes al final.
        self.max_requests_per_minute = env_int("TUSSAM_MAX_REQUESTS_PER_MINUTE", 9)
        self._turnos: deque[float] = deque(maxlen=self.max_requests_per_minute)
        self._bloqueado_hasta = 0.0
        self._recorrido: tuple[float, RecorridoRed] | None = None
        # Guardián de completitud del sync. La API de TUSSAM solo lista las líneas
        # ACTIVAS en el instante de la consulta, así que un sync en una franja de
        # baja actividad (madrugada) devuelve una fracción de la red. Si los datos
        # recibidos son menores que esta proporción del catálogo ya almacenado, el
        # sync se aborta sin tocar nada, para no degradar la red guardada. Con 0.8
        # se exige recuperar al menos el 80 % de lo que ya se conoce.
        self.sync_min_completeness_ratio = env_float(
            "SYNC_MIN_COMPLETENESS_RATIO", 0.8, minimum=0.0
        )
        self._tussam_semaphore = asyncio.Semaphore(
            self.max_concurrent_tussam_requests
        )
        # Referencias débiles: cada lock desaparece cuando nadie lo usa. Con un
        # dict normal, recorrer códigos de parada inventados agotaría la memoria.
        self._tiempos_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        # Lock de sincronización compartido entre los endpoints /sync/* y el job
        # del scheduler, para que un sync manual y el semanal no se solapen sobre
        # el mismo catálogo. Perezoso para ligarlo al event loop correcto.
        self._sync_lock: asyncio.Lock | None = None
        # follow_redirects=False: la ruta hacia el upstream incorpora el código
        # de parada. Seguir redirecciones a ciegas podría llevar la petición a un
        # host no previsto (SSRF) si el origen o un intermediario devolviera un
        # 3xx. La API de TUSSAM responde directamente sin redirigir.
        self.client = httpx.AsyncClient(
            timeout=30.0,
            follow_redirects=False,
            headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:120.0) Gecko/20100101 Firefox/120.0",
                "Accept": "application/json",
                "Referer": "https://reddelineas.tussam.es/",
            },
        )
        self.base_url = BASE_URL

    def _guard_completeness(self, entidad: str, recibidos: int, actuales: int) -> None:
        """Aborta el sync si los datos recibidos son sospechosamente incompletos.

        Compara la cantidad recuperada del origen con la ya almacenada. Si hay
        catálogo previo (``actuales > 0``) y lo recibido no alcanza la proporción
        mínima configurada, lanza ``RuntimeError`` para preservar el último estado
        bueno en lugar de sustituirlo por una foto parcial (típico de sincronizar
        en una franja horaria con pocas líneas en servicio).

        Args:
            entidad: Nombre legible de lo que se sincroniza (para el mensaje).
            recibidos: Elementos obtenidos del origen en este sync.
            actuales: Elementos ya presentes en la base de datos.
        """
        if actuales <= 0:
            return  # Primera carga: no hay nada que proteger.
        minimo = actuales * self.sync_min_completeness_ratio
        if recibidos < minimo:
            raise RuntimeError(
                f"Sync de {entidad} incompleto: {recibidos} recibidos frente a "
                f"{actuales} almacenados (mínimo exigido {minimo:.0f}). "
                f"Probable sincronización en franja de baja actividad; "
                f"no se reemplaza el catálogo."
            )

    def get_sync_lock(self) -> asyncio.Lock:
        """Devuelve el lock de sincronización, creándolo de forma perezosa.

        Compartido por los endpoints /sync/* y el scheduler para garantizar que
        solo se ejecuta una sincronización a la vez en todo el proceso.
        """
        if self._sync_lock is None:
            self._sync_lock = asyncio.Lock()
        return self._sync_lock

    async def close(self):
        """Cierra el cliente HTTP al apagar la aplicación."""
        await self.client.aclose()

    def _format_datetime(self, dt: datetime | None = None) -> str:
        """
        Formatea la fecha para la API de TUSSAM.

        Formato: DD-MM-AAAATHH:MM:SS (con : encodeado como %3A)
        """
        if dt is None:
            dt = datetime.now(TUSSAM_TIMEZONE)
        return dt.strftime("%d-%m-%YT%H:%M:%S").replace(":", "%3A")

    def _coords_to_tussam(self, lat: float, lon: float) -> tuple:
        """
        Convierte coordenadas a formato de TUSSAM (multiplicado por 10^6).
        """
        lat_int = int(lat * 1000000)
        lon_int = int(lon * 1000000)
        return lat_int, lon_int

    async def _fetch_lineas_disponibles(self, fh: str) -> list[dict]:
        """Obtiene la lista de líneas del origen, punto de partida de todo sync.

        Args:
            fh: Fecha ya formateada con ``_format_datetime``.

        Returns:
            Lista no vacía de líneas, con el formato original de TUSSAM.

        Raises:
            RuntimeError: Si el origen no responde, devuelve algo que no es JSON
                (p. ej. HTML de Cloudflare) o no lista ninguna línea. Unificar el
                tipo permite a los endpoints responder 502 en lugar de 500.
        """
        try:
            response = await self._get_with_retry(
                f"{self.base_url}/API/infotus-ui/lineas/{fh}",
                max_wait=MAX_ESPERA_SYNC_SECONDS,
            )
            lineas = response.json()["result"]["lineasDisponibles"]
        except OrigenLimitadoError as e:
            raise RuntimeError(str(e)) from e
        except httpx.HTTPError as e:
            raise RuntimeError(f"TUSSAM no disponible ({type(e).__name__})") from e
        except (ValueError, KeyError, TypeError) as e:
            raise RuntimeError("TUSSAM devolvió una respuesta no válida") from e
        if not isinstance(lineas, list) or not lineas:
            raise RuntimeError("TUSSAM no devolvió líneas disponibles; se aborta el sync")
        if not all(isinstance(linea, dict) for linea in lineas):
            raise RuntimeError("TUSSAM devolvió una respuesta no válida")
        return lineas

    async def _fetch_red_completa(self) -> list[tuple[dict, str]]:
        """Obtiene las líneas diurnas y nocturnas junto a la fecha con que consultarlas.

        TUSSAM solo lista las líneas que circulan en la fecha pedida, y devuelve sus
        paradas vacías fuera de ella. Las nocturnas (A1 a A8) se piden para la
        madrugada siguiente. Una línea presente en ambas usa la fecha actual.

        Returns:
            Pares ``(línea, fecha)``, con la fecha ya formateada.

        Raises:
            RuntimeError: Si falla cualquiera de las dos consultas.
        """
        madrugada = (datetime.now(TUSSAM_TIMEZONE) + timedelta(days=1)).replace(
            hour=1, minute=0, second=0
        )
        red: dict[str, tuple[dict, str]] = {}
        for fh in (self._format_datetime(), self._format_datetime(madrugada)):
            for linea in await self._fetch_lineas_disponibles(fh):
                red.setdefault(str(linea.get("labelLinea") or ""), (linea, fh))
        return list(red.values())

    async def _fetch_nodos(self, linea_num: int, sentido: int, fh: str) -> list[dict]:
        """Obtiene las paradas de una línea en un sentido, en orden de recorrido.

        Raises:
            httpx.HTTPError: Si el origen falla o la respuesta no trae una lista.
                Tratar su ausencia como «sin paradas» haría que el sync borrase
                las relaciones de la línea dándolo por bueno.
        """
        resp = await self._get_with_retry(
            f"{self.base_url}/API/infotus-ui/nodosLinea/{linea_num}/{sentido}/{fh}",
            max_wait=MAX_ESPERA_SYNC_SECONDS,
        )
        data = resp.json()
        nodos = data.get("result") if isinstance(data, dict) else None
        if not isinstance(nodos, list) or not all(isinstance(n, dict) for n in nodos):
            raise RespuestaInvalidaError("respuesta sin lista de nodos")
        return nodos

    def _recorrido_vigente(self) -> RecorridoRed | None:
        """Devuelve el último recorrido completo si aún es reciente."""
        if self._recorrido is None:
            return None
        obtenido, recorrido = self._recorrido
        return recorrido if time.monotonic() - obtenido < RECORRIDO_TTL_SECONDS else None

    async def _recorrer_red(self) -> RecorridoRed:
        """Consulta las paradas de todas las líneas (unas 115 peticiones, ~15 min).

        Paradas y relaciones se obtienen de las mismas respuestas, así que un
        recorrido sin fallos se reutiliza en las siguientes fases del sync.

        Raises:
            RuntimeError: Si no se obtienen las líneas o TUSSAM bloquea la IP.
        """
        if recorrido := self._recorrido_vigente():
            return recorrido

        red = await self._fetch_red_completa()
        logger.info("Recorriendo %d líneas de TUSSAM", len(red))

        nodos: list[tuple[str, int, list[dict]]] = []
        fallos = 0
        for linea, fh in red:
            linea_num = linea.get("linea")
            label = str(linea.get("labelLinea") or "")
            if not linea_num or not label:
                continue
            for sentido in (1, 2):  # 1 = ida, 2 = vuelta
                await asyncio.sleep(self.sync_request_delay_seconds)
                try:
                    nodos.append((label, sentido, await self._fetch_nodos(linea_num, sentido, fh)))
                except OrigenLimitadoError as e:
                    raise RuntimeError(str(e)) from e
                except (httpx.HTTPError, ValueError) as e:
                    fallos += 1
                    logger.warning("Error en nodos de línea %s sentido %d: %s", label, sentido, e)

        recorrido = RecorridoRed([linea for linea, _ in red], nodos, fallos)
        if not fallos:
            self._recorrido = (time.monotonic(), recorrido)
        return recorrido

    async def sync_paradas_from_api(self) -> int:
        """
        Sincroniza el catálogo de paradas.

        TUSSAM no expone un listado de paradas, así que se reconstruye a partir
        de las líneas (ver ``_recorrer_red``), sin repetir las compartidas.

        Returns:
            Número de paradas sincronizadas
        """
        recorrido = await self._recorrer_red()
        fallos = recorrido.fallos

        todas_paradas: dict[str, dict] = {}
        for _, _, nodos in recorrido.nodos:
            for nodo in nodos:
                codigo = str(nodo.get("codigo") or "")
                posicion = nodo.get("posicion") or {}
                lat = (posicion.get("latitudE6") or 0) / 1000000
                lon = (posicion.get("longitudE6") or 0) / 1000000
                if codigo and lat and lon:
                    todas_paradas.setdefault(codigo, {
                        "codigo": codigo,
                        "nombre": _texto(nodo.get("descripcion")),
                        "latitud": lat,
                        "longitud": lon,
                    })

        logger.info(
            "Total unique paradas found: %d (%d fallos de nodos)",
            len(todas_paradas), fallos,
        )
        # Si no se recuperó ninguna parada pese a haber líneas, el sync ha
        # fallado de facto: no machacamos el catálogo con una lista vacía.
        if not todas_paradas:
            raise RuntimeError(
                f"Sync de paradas sin resultados ({fallos} fallos de nodos); no se guarda nada"
            )
        actuales = await db.count_paradas()
        # En la primera carga no hay catálogo con el que comparar, así que
        # cualquier fallo deja una red incompleta que nadie detectaría.
        if fallos and not actuales:
            raise RuntimeError(
                f"Primera carga de paradas incompleta ({fallos} fallos de nodos); no se guarda nada"
            )
        if fallos:
            logger.warning("Sync de paradas con %d consultas de nodos fallidas", fallos)
        # Aborta si la foto es sospechosamente parcial (sync en franja de baja
        # actividad), para no refrescar solo un subconjunto del catálogo.
        self._guard_completeness("paradas", len(todas_paradas), actuales)
        await db.save_paradas_batch(list(todas_paradas.values()))
        return len(todas_paradas)

    async def get_all_paradas(self) -> list[dict]:
        """Obtiene todas las paradas de la base de datos."""
        return await db.get_all_paradas_from_db()

    def _calculate_bearing(
        self, lat1: float, lon1: float, lat2: float, lon2: float
    ) -> float:
        """
        Calcula el rumbo (bearing) entre dos puntos usando la fórmula del
        ángulo azimutal sobre una esfera.

        El bearing indica hacia dónde está la parada respecto al usuario:
        - 0° = Norte, 90° = Este, 180° = Sur, 270° = Oeste

        Args:
            lat1, lon1: Punto de origen (ubicación del usuario)
            lat2, lon2: Punto de destino (parada)

        Returns:
            Rumbo en grados normalizado a [0, 360)
        """
        # Convertir grados a radianes
        lat1_r, lat2_r = math.radians(lat1), math.radians(lat2)
        dlon_r = math.radians(lon2 - lon1)

        # Componentes del vector de dirección
        x = math.sin(dlon_r) * math.cos(lat2_r)
        y = math.cos(lat1_r) * math.sin(lat2_r) - math.sin(lat1_r) * math.cos(
            lat2_r
        ) * math.cos(dlon_r)

        # atan2 devuelve [-180, 180], lo normalizamos a [0, 360)
        bearing = math.degrees(math.atan2(x, y))
        return (bearing + 360) % 360

    def _bearing_diff(self, bearing1: float, bearing2: float) -> float:
        """
        Calcula la diferencia mínima entre dos rumbos.

        Maneja el caso especial de 0° vs 360°.
        """
        diff = abs(bearing1 - bearing2)
        return min(diff, 360 - diff)

    async def get_paradas_cercanas(
        self,
        lat: float,
        lon: float,
        radio: int = 500,
        bearing: float | None = None,
        bearing_tolerance: float = 60,
    ) -> list[dict]:
        """
        Obtiene las paradas cercanas a una ubicación.

        Usa bounding box para pre-filtrar antes de aplicar Haversine,
        reduciendo el coste de O(n) a O(k) donde k << n.

        Args:
            lat, lon: Coordenadas del usuario
            radio: Radio de búsqueda en metros
            bearing: Orientación del usuario (0-360°)
            bearing_tolerance: Tolerancia en grados para filtrar por orientación

        Returns:
            Lista de paradas ordenadas por distancia (o bearing si se especifica)
        """
        all_paradas = await db.get_all_paradas_from_db()

        # Pre-filtrado por bounding box (descarta ~85% de paradas)
        lat_min, lat_max, lon_min, lon_max = db.bounding_box(lat, lon, radio * 1.1)

        cercanas = []
        for parada in all_paradas:
            plat, plon = parada["latitud"], parada["longitud"]

            # Filtro rápido de caja
            if not (lat_min <= plat <= lat_max and lon_min <= plon <= lon_max):
                continue

            # Haversine exacto sobre el subconjunto
            distancia = db.haversine(lat, lon, plat, plon)
            if distancia <= radio:
                parada_copy = parada.copy()
                parada_copy["distancia"] = round(distancia)

                if bearing is not None:
                    parada_bearing = self._calculate_bearing(lat, lon, plat, plon)
                    parada_copy["bearing"] = round(parada_bearing)
                    parada_copy["bearing_diff"] = round(
                        self._bearing_diff(bearing, parada_bearing)
                    )

                cercanas.append(parada_copy)

        if bearing is not None:
            return sorted(cercanas, key=lambda x: x.get("bearing_diff", 999))
        return sorted(cercanas, key=lambda x: x["distancia"])

    async def get_parada_by_codigo(self, codigo: str) -> dict | None:
        """Obtiene una parada por su código."""
        return await db.get_parada_by_codigo(codigo)

    async def sync_lineas_from_api(self) -> int:
        """
        Sincroniza las líneas desde la API de TUSSAM.

        Returns:
            Número de líneas sincronizadas
        """
        recorrido = self._recorrido_vigente()
        result = (
            recorrido.lineas if recorrido
            else [linea for linea, _ in await self._fetch_red_completa()]
        )

        lineas = []
        for item in result:
            destinos = item.get("destinos") or []
            # Primer destino = ida (sentido 1), segundo = vuelta (sentido 2)
            ida = next((d for d in destinos if d.get("sentido") == 1), {})
            vuelta = next((d for d in destinos if d.get("sentido") == 2), {})

            lineas.append({
                "numero": str(item.get("labelLinea", "")),
                "nombre": _texto(item.get("descripcion")),
                "color": str(item.get("color") or "#000000"),
                "sublinea": item.get("sublinea"),
                "hora_inicio_ida": ida.get("horaInicio"),
                "hora_fin_ida": ida.get("horaFin"),
                "hora_inicio_vuelta": vuelta.get("horaInicio"),
                "hora_fin_vuelta": vuelta.get("horaFin"),
            })

        # Aborta si el origen devolvió muchas menos líneas de las conocidas
        # (franja de baja actividad), en vez de refrescar solo las activas.
        self._guard_completeness("líneas", len(lineas), await db.count_lineas())
        await db.save_lineas_batch(lineas)
        return len(lineas)

    def _comprobar_bloqueo(self) -> None:
        """Lanza ``OrigenLimitadoError`` mientras TUSSAM tenga bloqueada esta IP."""
        restante = self._bloqueado_hasta - time.monotonic()
        if restante > 0:
            raise OrigenLimitadoError(
                f"TUSSAM ha limitado las peticiones; reintenta en {math.ceil(restante)} s"
            )

    async def _esperar_turno(self, max_wait: float) -> None:
        """Espera hasta poder consultar TUSSAM sin superar su límite de ritmo.

        El turno se reserva antes de esperar y sin ceder el control, por lo que no
        hace falta un lock entre corrutinas.

        Raises:
            OrigenLimitadoError: Si la espera superaría ``max_wait`` segundos o si
                TUSSAM ha bloqueado la IP.
        """
        self._comprobar_bloqueo()
        ahora = time.monotonic()
        turno = ahora
        if len(self._turnos) == self._turnos.maxlen:
            turno = max(ahora, self._turnos[0] + TUSSAM_WINDOW_SECONDS)
        if turno - ahora > max_wait:
            raise OrigenLimitadoError("Demasiadas consultas simultáneas a TUSSAM")
        self._turnos.append(turno)
        if turno > ahora:
            await asyncio.sleep(turno - ahora)
            self._comprobar_bloqueo()  # Pudo llegar un bloqueo durante la espera.

    async def _get_with_retry(
        self,
        url: str,
        max_retries: int = 3,
        max_wait: float = MAX_ESPERA_USUARIO_SECONDS,
    ) -> httpx.Response:
        """
        GET con reintentos y backoff exponencial para manejar rate limits (429).

        Args:
            url: URL a la que hacer la petición
            max_retries: Número máximo de reintentos (default: 3)
            max_wait: Segundos que se puede esperar por cada turno de salida

        Returns:
            httpx.Response con la respuesta exitosa

        Raises:
            httpx.HTTPStatusError: Si falla tras todos los reintentos
            OrigenLimitadoError: Si TUSSAM bloquea la IP o no hay turno a tiempo
        """
        retryable = {429, 500, 502, 503, 504}
        last_response = None
        for attempt in range(max_retries):
            await self._esperar_turno(max_wait)
            async with self._tussam_semaphore:
                resp = await self.client.get(url)
            last_response = resp
            retry_after = self._retry_after_seconds(resp)
            if resp.status_code == 429 and retry_after and retry_after > MAX_RETRY_AFTER_SECONDS:
                self._bloqueado_hasta = time.monotonic() + retry_after
                logger.error(
                    "TUSSAM ha bloqueado esta IP: sin consultas durante %d s", retry_after
                )
                self._comprobar_bloqueo()
            if resp.status_code in retryable:
                if attempt == max_retries - 1:
                    break
                wait = min(retry_after or 2 ** (attempt + 1), MAX_RETRY_AFTER_SECONDS)
                logger.warning(
                    "HTTP %d de %s, reintentando en %ds (%d/%d)",
                    resp.status_code, url, wait, attempt + 1, max_retries,
                )
                await asyncio.sleep(wait)
                continue
            resp.raise_for_status()
            return resp
        if last_response is None:
            raise httpx.HTTPError(f"No se intentó la petición a {url}")
        logger.error(
            "Reintentos agotados para %s (último: %d)",
            url,
            last_response.status_code,
        )
        last_response.raise_for_status()
        return last_response

    def _retry_after_seconds(self, response: httpx.Response) -> int | None:
        """Lee ``Retry-After`` en segundos, o None si falta o no es un entero positivo."""
        value = response.headers.get("Retry-After", "")
        return int(value) or None if value.isascii() and value.isdigit() else None

    async def sync_paradas_lineas_from_api(self) -> int:
        """
        Sincroniza la relación paradas ↔ líneas desde la API de TUSSAM.

        Recorre todas las líneas y sus nodos (sentidos 1 y 2) para construir
        la tabla de relación N:M.

        Returns:
            Número de relaciones sincronizadas
        """
        recorrido = await self._recorrer_red()
        fallos = recorrido.fallos

        relaciones = [
            {
                "parada_codigo": str(nodo["codigo"]),
                "linea_numero": label,
                "sentido": sentido,
                "orden": orden,
            }
            for label, sentido, nodos in recorrido.nodos
            for orden, nodo in enumerate(nodos)
            if nodo.get("codigo")
        ]
        # No es un fallo: hay líneas listadas sin recorrido publicado. Conservan las
        # relaciones que tuvieran, porque solo se reemplazan las de líneas recibidas.
        vacias = {label for label, _, _ in recorrido.nodos} - {
            relacion["linea_numero"] for relacion in relaciones
        }
        if vacias:
            logger.warning("Líneas sin paradas en TUSSAM: %s", ", ".join(sorted(vacias)))

        # save_paradas_lineas_batch borra las relaciones que no recibe. Si hubo
        # fallos, `relaciones` está incompleta y persistirla borraría las
        # relaciones de las líneas que fallaron. Abortamos para preservar el
        # último estado bueno; la tabla no se toca.
        if fallos:
            raise RuntimeError(
                f"Sync de relaciones incompleto: {fallos} fallos de nodos, "
                f"{len(relaciones)} relaciones parciales. No se reemplaza la tabla."
            )

        # Guardián de completitud: esta es la operación destructiva (elimina lo
        # que no venga en el lote). Si el origen listó pocas líneas activas (franja de baja
        # actividad), `relaciones` sería una fracción de la red y el reemplazo la
        # dejaría mutilada. Abortamos si no alcanza el mínimo del catálogo actual.
        self._guard_completeness(
            "relaciones parada-línea", len(relaciones), await db.count_paradas_lineas()
        )

        await db.save_paradas_lineas_batch(relaciones)
        logger.info(f"Synced {len(relaciones)} parada-linea relations")
        return len(relaciones)

    async def get_lineas_de_parada(self, parada_codigo: str) -> list[str]:
        """Obtiene las líneas que pasan por una parada."""
        return await db.get_lineas_de_parada(parada_codigo)

    async def get_paradas_de_linea(self, linea_numero: str) -> list[dict]:
        """Obtiene las paradas de una línea."""
        return await db.get_paradas_de_linea(linea_numero)

    async def get_lineas(self) -> list[dict]:
        """Obtiene todas las líneas de la base de datos."""
        return await db.get_lineas_from_db()

    async def get_tiempos_parada(
        self, codigo_parada: str, force_refresh: bool = False
    ) -> dict:
        """
        Obtiene los tiempos de llegada para una parada.

        Args:
            codigo_parada: Código de la parada
            force_refresh: Si True, ignora el cache y obtiene datos frescos

        Returns:
            Dict con tiempos de llegada
        """
        if not force_refresh:
            cached = await db.get_cached_tiempos(codigo_parada)
            if cached:
                logger.debug("Returning cached tiempos for parada %s", codigo_parada)
                return cached

        # La variable local mantiene vivo el lock mientras haya peticiones usándolo.
        lock = self._tiempos_locks.setdefault(codigo_parada, asyncio.Lock())
        async with lock:
            if not force_refresh:
                cached = await db.get_cached_tiempos(codigo_parada)
                if cached:
                    logger.debug(
                        "Returning cached tiempos after wait for parada %s",
                        codigo_parada,
                    )
                    return cached

            return await self._fetch_and_cache_tiempos(codigo_parada)

    async def _fetch_and_cache_tiempos(self, codigo_parada: str) -> dict:
        """Consulta TUSSAM para una parada y guarda la respuesta en cache."""
        url = f"{self.base_url}/API/infotus-ui/tiempos/{codigo_parada}"
        stale = await db.get_stale_cached_tiempos(codigo_parada)
        try:
            max_retries = 1 if stale else 3
            response = await self._get_with_retry(url, max_retries=max_retries)
            result_data = await self._parse_tiempos(response, codigo_parada)
        except httpx.HTTPError:
            if stale:
                logger.warning(
                    "TUSSAM no disponible o respuesta inválida para parada %s; "
                    "devolviendo cache stale",
                    codigo_parada,
                )
                return stale
            raise

        # También se cachea «sin buses»: es una respuesta válida (las ilegibles lanzan
        # un error) y, sin cache, cada consulta gastaría un turno compartido.
        try:
            await db.save_tiempos_cache(codigo_parada, result_data)
        except sqlite3.Error:
            # Los tiempos ya se tienen: un disco lleno no debe impedir servirlos.
            logger.exception("No se pudo cachear la parada %s", codigo_parada)
        return result_data

    async def _parse_tiempos(
        self, response: httpx.Response, codigo_parada: str
    ) -> dict:
        """Convierte la respuesta de TUSSAM al formato público de tiempos.

        Args:
            response: Respuesta 200 del origen.
            codigo_parada: Código de la parada consultada.

        Returns:
            Los tiempos ordenados, junto con los datos de la parada.

        Raises:
            RespuestaInvalidaError: Si el contenido no es interpretable.
        """
        try:
            data = response.json()
        except ValueError as e:  # P. ej. un 200 con HTML de Cloudflare.
            raise RespuestaInvalidaError("la respuesta no es JSON") from e
        if not isinstance(data, dict):
            raise RespuestaInvalidaError("la respuesta no es un objeto JSON")
        result = self._normalize_tiempos_result(data.get("result"), codigo_parada)

        parada_info = _texto(result.get("descripcion"))
        posicion = result.get("posicion") or {}

        lineas = result.get("lineasCoincidentes") or []

        # Obtener sentidos de cada línea en esta parada
        sentidos_map = await db.get_sentidos_for_parada(codigo_parada)

        tiempos = []
        descartadas = 0
        for linea in lineas:
            if not isinstance(linea, dict):
                descartadas += 1
                continue
            label = str(linea.get("labelLinea") or "")
            color = str(linea.get("color") or "#000000")
            estimaciones = linea.get("estimaciones") or []

            # Resolver sentido para esta línea en esta parada
            sentidos = sentidos_map.get(label, [])
            sentido = sentidos[0] if len(sentidos) == 1 else None

            for est in estimaciones:
                # Una estimación sin `segundos` no se puede interpretar. Si la
                # tratáramos como 0 minutos, el bucle la mostraría como "el bus
                # llega ya" y el orden por tiempo la pondría la primera,
                # desplazando estimaciones reales. Mejor descartarla.
                segundos = est.get("segundos") if isinstance(est, dict) else None
                if not isinstance(segundos, (int, float)):
                    descartadas += 1
                    continue
                tiempo_min = int(segundos // 60)
                destino = _texto(est.get("destino"))

                tiempos.append({
                    "linea": label,
                    "color": color,
                    "tiempo_minutos": tiempo_min,
                    "destino": destino,
                    "distancia_metros": est.get("distancia"),
                    "vehiculo": est.get("vehiculo"),
                    "atributos": est.get("atributos") or [],
                    "sentido": sentido,
                })

        if descartadas:
            logger.warning(
                "Parada %s: %d estimaciones ilegibles descartadas", codigo_parada, descartadas
            )
            if not tiempos:
                raise RespuestaInvalidaError("ninguna estimación es legible")

        # latitudE6/longitudE6 ausentes deben quedar como None, no como (0, 0)
        # —que situaría la parada en el golfo de Guinea—.
        lat_e6 = posicion.get("latitudE6")
        lon_e6 = posicion.get("longitudE6")
        return {
            "parada": codigo_parada,
            "nombre": parada_info,
            "latitud": lat_e6 / 1000000 if lat_e6 else None,
            "longitud": lon_e6 / 1000000 if lon_e6 else None,
            # Sin recortar: /cercanas filtra por línea y sentido, y truncar antes
            # de filtrar ocultaría buses. Cada endpoint aplica su propio límite.
            "tiempos": sorted(tiempos, key=lambda x: x["tiempo_minutos"]),
        }

    def _normalize_tiempos_result(self, result, codigo_parada: str) -> dict:
        """
        TUSSAM no documenta el contrato y a veces devuelve `result` como lista.

        Una lista vacía significa «sin tiempos disponibles».

        Raises:
            RespuestaInvalidaError: Si falta ``result`` o tiene otro tipo.
        """
        if isinstance(result, dict):
            return result
        if isinstance(result, list):
            if not result:
                logger.info("TUSSAM sin tiempos para parada %s", codigo_parada)
                return {}
            first = result[0]
            if isinstance(first, dict):
                logger.warning(
                    "TUSSAM devolvió lista para parada %s; usando primer elemento",
                    codigo_parada,
                )
                return first
        raise RespuestaInvalidaError(f"result inesperado: {type(result).__name__}")

    async def _geocode_nominatim_single(
        self, codigo: str, nombre: str, lat: float, lon: float
    ) -> tuple:
        """Geocodifica una parada con Nominatim. Usa nombre como fallback si no hay calle."""
        try:
            r = await self.client.get(
                NOMINATIM_API_URL,
                params={
                    "lat": lat, "lon": lon, "format": "json",
                    "addressdetails": 1, "zoom": 21, "layer": "address",
                },
                headers={"User-Agent": "TUSSAM-API/1.0"},
            )
            if r.status_code == 200:
                addr = r.json().get("address", {})
                calle = addr.get("road") or addr.get("footway") or addr.get("path") or ""
                numero = addr.get("house_number", "")
                cp = addr.get("postcode", "")
                municipio = addr.get("city") or addr.get("town") or addr.get("municipality", "")
                provincia = addr.get("county") or addr.get("state_district", "Sevilla")
                comunidad = addr.get("state", "")

                # Fallback: usar nombre de la parada si Nominatim no da calle.
                # Se registra explícitamente porque es un dato de menor calidad
                # que quedará fijado (get_paradas_sin_direccion no lo reprocesa).
                if not calle:
                    logger.info(
                        "Geocode %s sin calle en Nominatim; usando nombre de parada como fallback",
                        codigo,
                    )
                    calle = nombre
                    numero = ""

                if calle:
                    return (
                        codigo, calle, numero, cp, municipio, provincia,
                        comunidad, f"{calle} {numero}".strip(),
                    )
            else:
                # Un 403/429 de Nominatim (política de User-Agent, rate limit)
                # pasaría inadvertido sin este log, y toda la geocodificación
                # fallaría en silencio.
                logger.warning(
                    "Geocode %s: Nominatim devolvió HTTP %d", codigo, r.status_code
                )
        except (httpx.HTTPError, httpx.TimeoutException) as e:
            logger.warning("Geocode %s: error de red con Nominatim: %s", codigo, e)
        except (json.JSONDecodeError, ValueError) as e:
            logger.warning("Geocode %s: respuesta no parseable de Nominatim: %s", codigo, e)
        except Exception:
            logger.exception("Geocode %s: error inesperado", codigo)
        return (codigo, None, None, None, None, None, None, None)

    async def sync_direcciones_all(self) -> dict:
        """
        Geocodifica paradas sin dirección usando Nominatim.

        Procesa secuencialmente a 1 req/s (límite de Nominatim).
        Solo procesa paradas que no tienen calle asignada.

        Returns:
            Dict con estadísticas del proceso
        """
        paradas = await db.get_paradas_sin_direccion()

        if not paradas:
            logger.info("All paradas already have addresses")
            return {"total": 0, "ok": 0, "errors": 0}

        logger.info(f"Geocoding {len(paradas)} paradas with Nominatim")

        ok = errors = 0
        for i, p in enumerate(paradas):
            codigo, calle, numero, cp, muni, prov, ccaa, completa = (
                await self._geocode_nominatim_single(
                    p["codigo"], p.get("nombre", ""), p["latitud"], p["longitud"]
                )
            )

            if calle:
                await db.update_parada_direccion(
                    codigo, calle, numero, cp, muni, prov, ccaa, completa
                )
                ok += 1
            else:
                errors += 1

            if (i + 1) % 10 == 0:
                logger.info(f"Geocoded {i + 1}/{len(paradas)} paradas")

            # Rate limit Nominatim: 1 req/s
            if i + 1 < len(paradas):
                await asyncio.sleep(1.1)

        stats = {"total": len(paradas), "ok": ok, "errors": errors}
        logger.info(f"Geocoding complete: {stats}")
        return stats


# Instancia singleton del servicio
tussam_service = TussamService()
