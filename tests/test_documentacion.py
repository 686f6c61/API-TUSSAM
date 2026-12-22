"""
Comprueba que la documentación cubre todo lo que expone la API.

Si falla al añadir una ruta, un campo o una variable de entorno, falta documentarlo.
"""

import re
import runpy
from pathlib import Path

import pytest

from app.main import app

RAIZ = Path(__file__).parent.parent
ESQUEMA = app.openapi()
OPERACIONES = [
    pytest.param(ruta, operacion, id=f"{metodo.upper()} {ruta}")
    for ruta, metodos in ESQUEMA["paths"].items()
    for metodo, operacion in metodos.items()
]


@pytest.mark.parametrize("ruta, operacion", OPERACIONES)
def test_cada_ruta_describe_su_uso(ruta, operacion):
    """Título, descripción, grupo, respuesta correcta y errores."""
    grupos = {tag["name"] for tag in ESQUEMA["tags"]}
    assert set(operacion["tags"]) <= grupos
    assert operacion["description"]
    # FastAPI genera los títulos por defecto a partir del nombre de la función.
    titulo_por_defecto = operacion["operationId"].split("_" + ruta.strip("/").split("/")[0])[0]
    assert operacion["summary"].lower() != titulo_por_defecto.replace("_", " ")
    assert operacion["responses"]["200"]["content"]["application/json"]["schema"]
    assert set(operacion["responses"]) & {"429", "503"}


def test_cada_campo_tiene_descripcion():
    """Los modelos propios documentan todos sus campos."""
    sin_describir = [
        f"{modelo}.{campo}"
        for modelo, esquema in ESQUEMA["components"]["schemas"].items()
        if modelo.endswith("Out")
        for campo, propiedades in esquema["properties"].items()
        if "description" not in propiedades
    ]
    assert sin_describir == []


@pytest.mark.parametrize("fichero", ["README.md", "docs/API.md"])
def test_las_guias_mencionan_todas_las_rutas(fichero):
    """Cada ruta aparece en el README y en la referencia."""
    texto = (RAIZ / fichero).read_text(encoding="utf-8")
    rutas = {ruta.replace("{linea_numero}", "{numero}") for ruta in ESQUEMA["paths"]}
    assert {ruta for ruta in rutas if f"{ruta}`" not in texto} == set()


def test_todas_las_variables_estan_en_configuracion():
    """La tabla de docs/configuracion.md es la única referencia y está completa."""
    codigo = "".join(f.read_text(encoding="utf-8") for f in (RAIZ / "app").rglob("*.py"))
    variables = set(re.findall(r'(?:env_\w+|getenv)\(\s*"([A-Z_]+)"', codigo))
    tabla = (RAIZ / "docs/configuracion.md").read_text(encoding="utf-8")
    assert {v for v in variables if f"| `{v}` |" not in tabla} == set()


def test_los_enlaces_entre_documentos_existen():
    """Ni ficheros ni secciones enlazadas pueden faltar."""
    documentos = [RAIZ / "README.md", *(RAIZ / "docs").glob("*.md")]
    rotos = []
    for documento in documentos:
        for enlace in re.findall(r"\]\((?!https?:)([^)]+)\)", documento.read_text(encoding="utf-8")):
            fichero, _, ancla = enlace.partition("#")
            destino = (documento.parent / fichero) if fichero else documento
            if not destino.exists() or (ancla and ancla not in _anclas(destino)):
                rotos.append(f"{documento.name}: {enlace}")
    assert rotos == []


def test_la_wiki_se_genera_sin_perder_secciones():
    """El generador falla si hay secciones sin página o enlaces rotos."""
    paginas = runpy.run_path(str(RAIZ / "scripts/build_wiki.py"))["build"]()
    assert {"Home", "_Sidebar", "_Footer", "Referencia-de-endpoints"} <= set(paginas)
    assert all(texto.count("```") % 2 == 0 for texto in paginas.values())


def _anclas(documento: Path) -> set[str]:
    """Anclas que GitHub genera para los títulos de un documento."""
    titulos = re.findall(r"^#{1,4} (.+)$", documento.read_text(encoding="utf-8"), re.M)
    return {re.sub(r"[^\w\- ]", "", t.lower()).replace(" ", "-") for t in titulos}
