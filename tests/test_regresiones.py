"""
Pruebas de regresión de la auditoría de la versión 2.1.0.

Cada caso reproduce un defecto confirmado en la 2.0.0. El origen se simula con
``httpx.MockTransport`` para ejercitar el código real de extremo a extremo.
"""

import asyncio
import gc
import sqlite3
from datetime import datetime

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import database, main, scheduler
from app.services.tussam import OrigenLimitadoError, tussam_service

SYNC_KEY = "clave-de-prueba"


@pytest.fixture
def client():
    """Cliente sin lifespan que devuelve los 500 en lugar de propagarlos."""
    return TestClient(main.app, raise_server_exceptions=False)


@pytest.fixture
def upstream(monkeypatch):
    """Sustituye el origen por una función ``request -> Response`` configurable."""
    def install(handler):
        transport = httpx.MockTransport(handler)
        monkeypatch.setattr(tussam_service, "client", httpx.AsyncClient(transport=transport))
    return install


@pytest.fixture
def sin_espera(monkeypatch):
    """Sustituye las pausas por un registro de su duración."""
    pausas = []

    async def _sleep(seconds):
        pausas.append(seconds)
    monkeypatch.setattr("app.services.tussam.asyncio.sleep", _sleep)
    return pausas


def _limited_client(monkeypatch, ip_limit=3):
    """App mínima con el rate limiting real y ``testclient`` como proxy de confianza."""
    monkeypatch.setattr(main, "TRUSTED_PROXY_IPS", frozenset({"testclient", "10.0.0.1"}))
    app = FastAPI()
    app.add_middleware(main.RateLimitMiddleware, ip_limit=ip_limit)
    app.get("/")(lambda: {})
    return TestClient(app)


# ── Seguridad ────────────────────────────────────────────────────────

def test_xff_falsificado_no_evade_el_limite(monkeypatch):
    """Rotar la parte izquierda de X-Forwarded-For no debe dar cuota nueva."""
    client = _limited_client(monkeypatch)
    codes = [
        client.get("/", headers={"X-Forwarded-For": f"1.2.3.{i}, 203.0.113.7, 10.0.0.1"}).status_code
        for i in range(5)
    ]
    assert codes == [200, 200, 200, 429, 429]


def test_xff_en_cabeceras_repetidas(monkeypatch):
    """Si el proxy añade una segunda cabecera, manda la última."""
    client = _limited_client(monkeypatch)
    codes = [
        client.get("/", headers=[("X-Forwarded-For", f"1.2.3.{i}"), ("X-Forwarded-For", "203.0.113.7")]).status_code
        for i in range(4)
    ]
    assert codes[-1] == 429


def test_xff_distingue_clientes_reales(monkeypatch):
    """Dos clientes tras el mismo proxy tienen cuotas independientes."""
    client = _limited_client(monkeypatch, ip_limit=1)
    assert client.get("/", headers={"X-Forwarded-For": "203.0.113.7"}).status_code == 200
    assert client.get("/", headers={"X-Forwarded-For": "203.0.113.8"}).status_code == 200


def test_cubos_activos_no_superan_el_tope(monkeypatch):
    """Muchas IPs activas a la vez no deben hacer crecer la memoria sin fin."""
    monkeypatch.setattr(main, "MAX_BUCKETS", 20)
    client = _limited_client(monkeypatch)
    for i in range(100):
        client.get("/", headers={"X-Forwarded-For": f"203.0.113.{i}"})
    middleware = client.app.middleware_stack
    while not isinstance(middleware, main.RateLimitMiddleware):
        middleware = middleware.app
    assert len(middleware.buckets) <= 21


def test_api_key_no_ascii_devuelve_403(client, monkeypatch):
    """compare_digest lanzaba TypeError (500) con caracteres no ASCII."""
    monkeypatch.setenv("SYNC_API_KEY", SYNC_KEY)
    r = client.post("/sync/lineas", headers={"X-API-Key": "ñ".encode("latin-1")})
    assert r.status_code == 403


def test_429_incluye_cabeceras_cors(client, monkeypatch):
    """Sin CORS en el 429, el navegador lo presenta como un error de red."""
    monkeypatch.setattr(main, "TRUSTED_PROXY_IPS", frozenset({"testclient"}))
    headers = {"Origin": "https://ejemplo.es", "X-Forwarded-For": "198.51.100.1"}
    for _ in range(main.IP_RATE_LIMIT):
        client.get("/", headers=headers)
    r = client.get("/", headers=headers)
    assert r.status_code == 429
    assert r.headers["access-control-allow-origin"] == "*"
    assert "Retry-After" in r.headers["access-control-expose-headers"]


async def test_locks_por_parada_se_liberan(db_ready, upstream, monkeypatch):
    """Recorrer códigos inventados no debe acumular locks."""
    monkeypatch.setattr("app.services.tussam.TUSSAM_WINDOW_SECONDS", 0)
    upstream(lambda req: httpx.Response(200, json={"result": []}))
    for i in range(20):
        await tussam_service.get_tiempos_parada(str(9_000_000 + i))
    gc.collect()
    assert len(tussam_service._tiempos_locks) == 0


# ── Origen caído o con respuestas malformadas ────────────────────────

def _caido(request):
    raise httpx.ConnectError("caído")


@pytest.mark.parametrize("handler", [
    _caido,
    lambda req: httpx.Response(200, text="<html>"),
    lambda req: httpx.Response(200, json=[]),
    lambda req: httpx.Response(200, json={"result": None}),
])
@pytest.mark.parametrize("path", ["/sync/paradas", "/sync/lineas", "/sync/paradas-lineas"])
async def test_sync_con_origen_roto_devuelve_502(db_ready, client, upstream, monkeypatch, handler, path):
    """Un fallo del origen es un 502, no un 500 genérico."""
    monkeypatch.setenv("SYNC_API_KEY", SYNC_KEY)
    upstream(handler)
    assert client.post(path, headers={"X-API-Key": SYNC_KEY}).status_code == 502


async def test_sync_all_con_origen_caido_devuelve_502_por_fase(db_ready, client, upstream, monkeypatch):
    """Si fallan todas las fases, la respuesta es un error y explica cada una."""
    monkeypatch.setenv("SYNC_API_KEY", SYNC_KEY)
    upstream(_caido)
    r = client.post("/sync/all", headers={"X-API-Key": SYNC_KEY})
    assert r.status_code == 502
    assert set(r.json()["detail"]) == {"paradas", "lineas", "paradas_lineas"}


async def test_sync_no_borra_lineas_con_nodos_ilegibles(db_with_relations, upstream, monkeypatch):
    """Un 200 sin `result` en nodosLinea es un fallo, no una línea sin paradas."""
    monkeypatch.setattr(tussam_service, "sync_request_delay_seconds", 0)
    upstream(lambda req: httpx.Response(200, json=(
        {"result": {"lineasDisponibles": [{"linea": 1, "labelLinea": "01"}]}}
        if "/lineas/" in req.url.path else {"error": True}
    )))
    with pytest.raises(RuntimeError, match="incompleto"):
        await tussam_service.sync_paradas_lineas_from_api()
    assert await database.count_paradas_lineas() == len(db_with_relations)


async def test_primera_carga_parcial_se_aborta(db_ready, upstream, monkeypatch):
    """Sin catálogo previo, una carga con fallos no debe darse por buena."""
    monkeypatch.setattr(tussam_service, "sync_request_delay_seconds", 0)
    def handler(req):
        if "/lineas/" in req.url.path:
            return httpx.Response(200, json={"result": {"lineasDisponibles": [{"linea": 1, "labelLinea": "01"}]}})
        if "/nodosLinea/1/1/" in req.url.path:
            return httpx.Response(200, json={"result": [
                {"codigo": 43, "posicion": {"latitudE6": 37389663, "longitudE6": -5984265}},
            ]})
        return httpx.Response(404)
    upstream(handler)
    with pytest.raises(RuntimeError, match="Primera carga"):
        await tussam_service.sync_paradas_from_api()
    assert await database.count_paradas() == 0


ILEGIBLES = [
    httpx.Response(200, text="<html>"),
    httpx.Response(200, json=[]),
    httpx.Response(200, json={"error": True}),
    httpx.Response(200, json={"result": {"lineasCoincidentes": [None]}}),
    httpx.Response(200, json={"result": {"lineasCoincidentes": [
        {"labelLinea": "01", "estimaciones": [None, {"segundos": "120"}]},
    ]}}),
]


@pytest.mark.parametrize("response", ILEGIBLES)
async def test_respuesta_ilegible_es_unavailable(db_with_paradas, client, upstream, response):
    """«No lo sabemos» no debe presentarse como «no hay buses»."""
    upstream(lambda req: response)
    r = client.get("/paradas/43/tiempos")
    assert r.status_code == 200
    assert r.json()["upstream_status"] == "unavailable"
    geo = client.get("/cercanas?lat=37.389663&lon=-5.984265&max_paradas=1&formato=geojson").json()
    assert geo["features"][0]["properties"]["tiempos_status"] == "unavailable"


@pytest.mark.parametrize("result", [
    [],
    {"descripcion": None, "posicion": None, "lineasCoincidentes": None},
    {"lineasCoincidentes": [{"labelLinea": "01", "estimaciones": None}]},
])
async def test_ausencia_de_buses_es_una_respuesta_valida(db_with_paradas, client, upstream, result):
    """Los campos opcionales nulos equivalen a «sin buses»."""
    upstream(lambda req: httpx.Response(200, json={"result": result}))
    r = client.get("/paradas/43/tiempos")
    assert r.status_code == 200
    assert r.json()["tiempos"] == []
    assert "upstream_status" not in r.json()


async def test_campos_nulos_se_normalizan(db_with_paradas, client, upstream):
    """Un color nulo o una etiqueta numérica no deben romper la validación."""
    upstream(lambda req: httpx.Response(200, json={"result": {"lineasCoincidentes": [
        {"labelLinea": 1, "color": None, "estimaciones": [{"segundos": 60}]},
    ]}}))
    tiempo = client.get("/paradas/43/tiempos").json()["tiempos"][0]
    assert (tiempo["linea"], tiempo["color"]) == ("1", "#000000")


async def test_fallo_de_cache_no_impide_responder(db_with_paradas, client, upstream, monkeypatch):
    """Con el disco lleno se sirven igualmente los tiempos recién obtenidos."""
    async def _lleno(*args):
        raise sqlite3.OperationalError("database or disk is full")
    monkeypatch.setattr(database, "save_tiempos_cache", _lleno)
    upstream(_tiempos)
    assert len(client.get("/paradas/43/tiempos").json()["tiempos"]) == 10


# ── Ritmo de consultas a TUSSAM ──────────────────────────────────────

async def test_bloqueo_de_cloudflare_detiene_las_consultas(db_with_paradas, client, upstream):
    """Tras un Retry-After de 10 minutos no se vuelve a llamar al origen."""
    llamadas = []

    def handler(req):
        llamadas.append(req.url.path)
        return httpx.Response(429, headers={"Retry-After": "600"})
    upstream(handler)
    for codigo in ("43", "44", "252"):
        assert client.get(f"/paradas/{codigo}/tiempos").json()["upstream_status"] == "unavailable"
    assert len(llamadas) == 1


async def test_parada_inexistente_no_consulta_el_origen(db_with_paradas, client, upstream):
    """Los códigos inventados no deben gastar el cupo compartido."""
    upstream(lambda req: pytest.fail("no debía consultarse TUSSAM"))
    assert client.get("/paradas/9999999/tiempos").status_code == 404


async def test_respuesta_sin_buses_se_cachea(db_with_paradas, client, upstream):
    """Una parada sin servicio no debe gastar un turno en cada consulta."""
    llamadas = []

    def handler(req):
        llamadas.append(req)
        return httpx.Response(200, json={"result": []})
    upstream(handler)
    for _ in range(3):
        assert client.get("/paradas/43/tiempos").json()["tiempos"] == []
    assert len(llamadas) == 1


async def test_ritmo_de_salida_acotado(upstream, sin_espera):
    """Agotado el cupo, la siguiente petición espera a que se libere la ventana."""
    upstream(lambda req: httpx.Response(200, json={}))
    for _ in range(tussam_service.max_requests_per_minute):
        await tussam_service._get_with_retry("https://origen/")
    assert sin_espera == []
    await tussam_service._get_with_retry("https://origen/", max_wait=300)
    assert len(sin_espera) == 1 and 59 < sin_espera[0] <= 60


async def test_exceso_de_consultas_no_deja_al_usuario_colgado(upstream, sin_espera):
    """Con la cola llena se responde enseguida en vez de acumular esperas."""
    upstream(lambda req: httpx.Response(200, json={}))
    for _ in range(tussam_service.max_requests_per_minute):
        await tussam_service._get_with_retry("https://origen/")
    with pytest.raises(OrigenLimitadoError):
        await tussam_service._get_with_retry("https://origen/")


async def test_sync_all_recorre_la_red_una_sola_vez(db_ready, client, upstream, monkeypatch, sin_espera):
    """Las tres fases comparten las respuestas; una línea vacía no las aborta."""
    monkeypatch.setenv("SYNC_API_KEY", SYNC_KEY)
    llamadas = []

    def handler(req):
        llamadas.append(req.url.path)
        if "/lineas/" in req.url.path:
            return httpx.Response(200, json={"result": {"lineasDisponibles": [
                {"linea": 1, "labelLinea": "01"}, {"linea": 60, "labelLinea": "60"},
            ]}})
        nodos = [{"codigo": 43, "posicion": {"latitudE6": 37389663, "longitudE6": -5984265}}]
        return httpx.Response(200, json={"result": nodos if "/nodosLinea/1/" in req.url.path else []})
    upstream(handler)
    r = client.post("/sync/all", headers={"X-API-Key": SYNC_KEY})
    assert r.json() == {
        "message": "Sincronización completa", "paradas": 1, "lineas": 2, "paradas_lineas": 2,
    }
    assert len(llamadas) == 6  # Líneas de día y de noche + 2 líneas x 2 sentidos.


async def test_sync_incluye_las_lineas_nocturnas(db_ready, upstream, monkeypatch, sin_espera):
    """Las nocturnas solo tienen paradas si se consultan en su horario."""
    def handler(req):
        de_noche = "T01:00:00" in req.url.path
        if "/lineas/" in req.url.path:
            lineas = [{"linea": 29, "labelLinea": "29"}]
            lineas.append({"linea": 101, "labelLinea": "A1"} if de_noche else {"linea": 1, "labelLinea": "01"})
            return httpx.Response(200, json={"result": {"lineasDisponibles": lineas}})
        es_nocturna = "/nodosLinea/101/" in req.url.path
        nodo = {"codigo": 43, "posicion": {"latitudE6": 37389663, "longitudE6": -5984265}}
        return httpx.Response(200, json={"result": [nodo] if es_nocturna == de_noche else []})
    upstream(handler)
    # Se fija el «ahora» para que la prueba no dependa de la hora a la que se ejecute.
    original = tussam_service._format_datetime
    monkeypatch.setattr(
        tussam_service, "_format_datetime",
        lambda dt=None: original(dt or datetime(2026, 12, 22, 12)),
    )
    assert await tussam_service.sync_paradas_from_api() == 1
    assert await tussam_service.sync_lineas_from_api() == 3
    await tussam_service.sync_paradas_lineas_from_api()
    assert await database.get_lineas_de_parada("43") == ["01", "29", "A1"]


# ── Contrato documentado ─────────────────────────────────────────────

def _tiempos(request):
    """12 buses de la 01 antes que el único de la C4."""
    return httpx.Response(200, json={"result": {
        "descripcion": {"texto": "Recaredo"},
        "lineasCoincidentes": [
            {"labelLinea": "01", "estimaciones": [{"segundos": 60 * i} for i in range(12)]},
            {"labelLinea": "C4", "estimaciones": [{"segundos": 1800}]},
        ],
    }})


async def test_filtro_de_linea_ve_mas_alla_de_los_diez_primeros(db_with_relations, client, upstream):
    """El límite de resultados se aplica después de filtrar."""
    upstream(_tiempos)
    r = client.get("/cercanas?lat=37.389663&lon=-5.984265&max_paradas=1&lineas=C4")
    assert [t["linea"] for t in r.json()["paradas"][0]["tiempos"]] == ["C4"]


async def test_tiempos_limita_a_diez_y_conserva_sentido_nulo(db_with_relations, client, upstream):
    """La línea 01 pasa por la 43 en ambos sentidos: ``sentido`` es ``null``."""
    upstream(_tiempos)
    tiempos = client.get("/paradas/43/tiempos").json()["tiempos"]
    assert len(tiempos) == 10
    assert tiempos[0]["sentido"] is None


async def test_filtro_de_sentido_conserva_los_ambiguos(db_with_relations, client, upstream):
    """Los buses con ``sentido`` nulo pasan siempre el filtro (docs/API.md)."""
    upstream(_tiempos)
    r = client.get("/cercanas?lat=37.389663&lon=-5.984265&max_paradas=1&sentido=2&lineas=01")
    assert len(r.json()["paradas"][0]["tiempos"]) == 5


# ── Integridad de la base de datos ───────────────────────────────────

async def test_lote_fallido_se_revierte(db_ready):
    """Una fila inválida no debe dejar las anteriores pendientes de confirmar."""
    with pytest.raises(Exception, match="NOT NULL"):
        await database.save_paradas_batch([
            {"codigo": "1", "nombre": "ok", "latitud": 1, "longitud": 1},
            {"codigo": "2", "nombre": None, "latitud": 1, "longitud": 1},
        ])
    await database.save_tiempos_cache("9", {})
    assert not await database.parada_exists("1")


async def test_lecturas_durante_el_reemplazo_nunca_ven_huecos(db_with_relations):
    """Mientras se sustituyen las relaciones, la parada conserva sus líneas."""
    nuevas = [
        {"parada_codigo": "43", "linea_numero": "01", "sentido": 1, "orden": 7},
        {"parada_codigo": "43", "linea_numero": "C4", "sentido": 1, "orden": 1},
    ] + [{"parada_codigo": str(i), "linea_numero": "01", "sentido": 1, "orden": i} for i in range(1000, 1200)]
    tarea = asyncio.create_task(database.save_paradas_lineas_batch(nuevas))
    while not tarea.done():
        assert await database.get_lineas_de_parada("43") == ["01", "C4"]
    await tarea
    assert await database.get_lineas_de_parada("252") == []
    assert await database.count_paradas_lineas() == len(nuevas)


async def test_reemplazo_con_una_lectura_abierta(db_with_relations):
    """Un cursor abierto en la misma conexión no debe bloquear el sync."""
    db = await database.get_db()
    async with db.execute("SELECT codigo FROM paradas") as cursor:
        await cursor.fetchone()
        for _ in range(2):  # La segunda vez, la tabla temporal ya existe.
            await database.save_paradas_lineas_batch(
                [{"parada_codigo": "44", "linea_numero": "01", "sentido": 1, "orden": 1}]
            )
    assert await database.get_lineas_de_parada("44") == ["01"]


async def test_reemplazo_conserva_lineas_no_recibidas(db_with_relations):
    """Una línea que TUSSAM no lista en ese momento conserva sus paradas."""
    await database.save_paradas_lineas_batch(
        [{"parada_codigo": "44", "linea_numero": "01", "sentido": 1, "orden": 1}]
    )
    assert await database.get_lineas_de_parada("43") == ["C4"]


# ── Scheduler ────────────────────────────────────────────────────────

def test_sync_day_invalido_no_tumba_el_arranque(monkeypatch):
    """Una errata en SYNC_DAY desactiva el scheduler, no la API."""
    monkeypatch.setenv("SYNC_ENABLED", "1")
    monkeypatch.setenv("SYNC_DAY", "domingo")
    scheduler.start_scheduler()
    assert not scheduler.scheduler.running
