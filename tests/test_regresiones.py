"""
Pruebas de regresión de la auditoría de la versión 2.1.0.

Cada caso reproduce un defecto confirmado en la 2.0.0. El origen se simula con
``httpx.MockTransport`` para ejercitar el código real de extremo a extremo.
"""

import asyncio
import gc

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import database, main, scheduler
from app.services.tussam import tussam_service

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


async def test_locks_por_parada_se_liberan(db_ready, upstream):
    """Recorrer códigos inventados no debe acumular locks."""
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


async def test_sync_all_con_origen_caido_informa_por_fase(db_ready, client, upstream, monkeypatch):
    """/sync/all conserva su informe por fases aunque no haya conexión."""
    monkeypatch.setenv("SYNC_API_KEY", SYNC_KEY)
    upstream(_caido)
    r = client.post("/sync/all", headers={"X-API-Key": SYNC_KEY})
    assert r.status_code == 200
    assert r.json()["message"] == "Sincronización parcial"
    assert r.json()["lineas"].startswith("error:")


@pytest.mark.parametrize("payload", [
    [],
    {"result": {"descripcion": None, "posicion": None, "lineasCoincidentes": None}},
    {"result": {"lineasCoincidentes": [{"labelLinea": "01", "estimaciones": None}]}},
    {"result": {"lineasCoincidentes": [{"labelLinea": "01", "estimaciones": [{"segundos": "x"}]}]}},
])
async def test_tiempos_malformados_no_provocan_500(db_with_paradas, client, upstream, payload):
    """Un payload inesperado equivale a «sin tiempos»."""
    upstream(lambda req: httpx.Response(200, json=payload))
    r = client.get("/paradas/43/tiempos")
    assert r.status_code == 200
    assert r.json()["tiempos"] == []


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


# ── Scheduler ────────────────────────────────────────────────────────

def test_sync_day_invalido_no_tumba_el_arranque(monkeypatch):
    """Una errata en SYNC_DAY desactiva el scheduler, no la API."""
    monkeypatch.setenv("SYNC_ENABLED", "1")
    monkeypatch.setenv("SYNC_DAY", "domingo")
    scheduler.start_scheduler()
    assert not scheduler.scheduler.running
