"""
Genera las páginas de la wiki de GitHub a partir de la documentación del repositorio.

La fuente única son README.md, CHANGELOG.md y docs/: la wiki no se edita a mano,
porque la siguiente generación sobrescribiría los cambios. Cada página reúne una
o varias secciones y los enlaces se reescriben para que funcionen en la wiki.

Uso:
    python scripts/build_wiki.py <carpeta de destino>

Termina con error si una sección no está asignada a ninguna página o si un enlace
interno no lleva a ninguna parte, para que nada desaparezca sin avisar.
"""

import re
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
REPO_URL = "https://github.com/686f6c61/API-TUSSAM"

README, API, DOCKER = "README.md", "docs/API.md", "docs/docker.md"
CONFIG, CHANGELOG = "docs/configuracion.md", "CHANGELOG.md"

# Página -> (resumen para la portada, [(fichero, secciones de nivel 2)]).
# ``None`` toma el documento entero.
PAGES: dict[str, tuple[str, list[tuple[str, list[str] | None]]]] = {
    "Primeros pasos": (
        "Instalar la API y hacer la primera consulta",
        [(README, ["Instalación", "Uso", "Parámetros del endpoint principal"])],
    ),
    "Despliegue con Docker": ("Contenedor, datos, copias de seguridad y actualizaciones", [(DOCKER, None)]),
    "Configuración": ("Todas las variables de entorno", [(CONFIG, None)]),
    "Referencia de endpoints": (
        "Rutas, parámetros, respuestas, autenticación y errores",
        [(API, ["Autenticación", "Límites de peticiones", "Referencia de endpoints", "Códigos de error"])],
    ),
    "Filtros y formatos": (
        "Orientación, líneas, sentido y GeoJSON",
        [(API, ["Filtros avanzados", "Formatos de respuesta"])],
    ),
    "Ejemplos de código": ("cURL, Python, Node.js y Swift", [(API, ["Ejemplos completos"])]),
    "Datos y sincronización": (
        "Catálogo incluido, actualización semanal y datos de TUSSAM",
        [
            (README, ["Base de datos", "Sincronización y geocodificación"]),
            (API, ["Sincronización automática", "Estructura de datos de la API de TUSSAM"]),
        ],
    ),
    "Arquitectura": (
        "Componentes, flujo de una petición y fuentes de datos",
        [(README, ["Flujo de una petición"]), (API, ["Flujo de datos", "Arquitectura"])],
    ),
    "Seguridad": ("Protecciones y límites de peticiones", [(README, ["Seguridad", "Límites de peticiones"])]),
    "Desarrollo": (
        "Estructura del código, tecnologías y pruebas",
        [(README, ["Estructura del proyecto", "Tecnologías", "Tests", "Web: landing, documentación y mapa"])],
    ),
    "Registro de cambios": ("Novedades de cada versión", [(CHANGELOG, None)]),
}

# Secciones que no necesitan página: están en la portada o repiten otra.
OMITTED = {
    (README, "¿Por qué esta API?"),
    (README, "Arquitectura"),
    (README, "Variables de entorno"),
    (README, "Licencia"),
    (API, "Índice"),
    (API, "Despliegue"),
    (API, "Licencia"),
}


def slugify(title: str) -> str:
    """Devuelve el ancla que GitHub genera para un título."""
    return re.sub(r"[^\w\- ]", "", title.lower()).strip().replace(" ", "-")


def headings(text: str) -> list[tuple[int, int, str]]:
    """Localiza los títulos, ignorando los comentarios ``#`` de los bloques de código.

    Returns:
        Tuplas ``(posición, nivel, título)`` en orden de aparición.
    """
    found, offset, in_code = [], 0, False
    for line in text.splitlines(keepends=True):
        if line.startswith("```"):
            in_code = not in_code
        elif not in_code and (match := re.match(r"(#{1,6}) (.+)", line)):
            found.append((offset, len(match[1]), match[2].strip()))
        offset += len(line)
    return found


def sections(text: str) -> dict[str, str]:
    """Divide un documento en sus secciones de nivel 2, sin separadores finales."""
    starts = [(pos, title) for pos, level, title in headings(text) if level == 2]
    ends = [pos for pos, _ in starts[1:]] + [len(text)]
    return {
        title: re.sub(r"(\n+---)+\s*$", "", text[pos:end].rstrip())
        for (pos, title), end in zip(starts, ends, strict=True)
    }


def page_url(page: str, anchor: str = "") -> str:
    """URL absoluta de una página; las relativas fallan desde la portada."""
    url = f"{REPO_URL}/wiki/{quote(page.replace(' ', '-'))}"
    return f"{url}#{quote(anchor)}" if anchor else url


def build() -> dict[str, str]:
    """Compone todas las páginas.

    Returns:
        Contenido de cada página, indexado por su nombre de fichero sin extensión.

    Raises:
        SystemExit: Si hay secciones sin asignar o enlaces rotos.
    """
    docs = {name: (ROOT / name).read_text(encoding="utf-8") for name in (README, API, DOCKER, CONFIG, CHANGELOG)}
    parts = {name: sections(text) for name, text in docs.items()}
    errors: list[str] = []

    # Dónde acaba cada ancla y cada documento, para reescribir los enlaces.
    anchors: dict[tuple[str, str], str] = {}
    main_page = {DOCKER: "Despliegue con Docker", CONFIG: "Configuración", API: "Referencia de endpoints",
                 CHANGELOG: "Registro de cambios", README: "Home"}
    used = set(OMITTED)
    contents: dict[str, list[tuple[str, str]]] = {}
    for page, (_, sources) in PAGES.items():
        contents[page] = []
        for name, wanted in sources:
            if wanted is None:
                # El título ya lo muestra la wiki.
                blocks = [re.sub(r"\A# .+\n+", "", docs[name])]
            else:
                blocks = [parts[name][title] for title in wanted]
                used |= {(name, title) for title in wanted}
            for block in blocks:
                contents[page].append((name, block))
                for _, _, title in headings(block):
                    anchors.setdefault((name, slugify(title)), page)

    for name in (README, API):
        errors += [f"{name}: sección sin asignar «{t}»" for t in parts[name] if (name, t) not in used]

    def rewrite(name: str, text: str) -> str:
        def replace(match: re.Match) -> str:
            target = match[1]
            if re.match(r"[a-z]+:", target):
                return match[0]
            path, _, anchor = target.partition("#")
            source = (ROOT / name).parent.joinpath(path).resolve().relative_to(ROOT).as_posix() if path else name
            if anchor and (source, anchor) in anchors:
                return f"]({page_url(anchors[source, anchor], anchor)})"
            if not anchor and source in main_page:
                return f"]({page_url(main_page[source])})"
            if not anchor and (ROOT / source).exists():
                return f"]({REPO_URL}/blob/main/{source})"
            errors.append(f"{name}: enlace roto {target}")
            return match[0]

        return re.sub(r"\]\(([^)\s]+)\)", replace, text)

    pages = {
        page.replace(" ", "-"): "\n\n".join(rewrite(name, block).strip() for name, block in blocks) + "\n"
        for page, blocks in contents.items()
    }
    why = rewrite(README, parts[README]["¿Por qué esta API?"])
    intro = docs[README].split("\n\n")[1]
    index = "\n".join(f"| [{page}]({page_url(page)}) | {summary} |" for page, (summary, _) in PAGES.items())
    pages["Home"] = (
        f"{intro}\n\n"
        f"**[Mapa de paradas](https://tussam.686f6c61.dev/paradas.html)** · "
        f"**[Repositorio]({REPO_URL})** · **[Última versión]({REPO_URL}/releases/latest)**\n\n"
        f"```bash\ndocker pull ghcr.io/686f6c61/api-tussam:latest\n```\n\n"
        f"## Contenido\n\n| Página | Qué encontrarás |\n|--------|-----------------|\n{index}\n\n{why}\n"
    )
    pages["_Sidebar"] = f"**[Inicio]({REPO_URL}/wiki)**\n\n" + "\n".join(
        f"- [{page}]({page_url(page)})" for page in PAGES
    ) + "\n"
    pages["_Footer"] = (
        f"Generada a partir de la [documentación del repositorio]({REPO_URL}/tree/main/docs): "
        "los cambios se proponen allí, no en la wiki. "
        "Proyecto independiente sin relación con TUSSAM. Licencia PolyForm Noncommercial 1.0.0.\n"
    )
    if errors:
        raise SystemExit("\n".join(errors))
    return pages


def main() -> None:
    """Escribe la wiki en la carpeta indicada y retira las páginas que ya no existen."""
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    target = Path(sys.argv[1])
    pages = build()
    target.mkdir(parents=True, exist_ok=True)
    for old in target.glob("*.md"):
        if old.stem not in pages:
            old.unlink()
    for name, text in pages.items():
        (target / f"{name}.md").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
