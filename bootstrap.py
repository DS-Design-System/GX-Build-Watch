"""Dependencias antes de arrancar.

Lee `requirements.txt` y verifica que cada paquete esté instalado en la
versión indicada. Si falta alguno o la versión no coincide, corre
`pip install -r requirements.txt` con el mismo intérprete que ejecuta el
programa, así queda portable: se copia la carpeta a otra PC y la primera
ejecución se encarga de todo.

Solo usa biblioteca estándar: se ejecuta **antes** de importar flet o psutil,
que son justamente las dependencias que puede tener que instalar.
"""

from __future__ import annotations

import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

REQUIREMENTS = Path(__file__).resolve().parent / "requirements.txt"

# Nombre y versión opcional: "flet==1.1.2", "psutil", "paquete>=1.0" (la
# comparación de versión solo se hace cuando el requisito es exacto).
_LINE_RE = re.compile(
    r"^(?P<name>[A-Za-z0-9_.\-]+)\s*(?P<op>==|>=|<=|~=|>|<)?\s*(?P<version>[^\s;#]*)?"
)


def _requirements_path() -> Path:
    return REQUIREMENTS


def read_requirements() -> list[tuple[str, str | None, str]]:
    """Devuelve [(nombre, versión, operador)] leyendo requirements.txt."""
    path = _requirements_path()
    if not path.exists():
        return []

    items: list[tuple[str, str | None, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        match = _LINE_RE.match(line)
        if not match:
            continue
        name = match.group("name")
        operator = match.group("op") or ""
        version = match.group("version") or None
        items.append((name, version, operator))
    return items


def installed_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _is_satisfied(name: str, version: str | None, operator: str) -> bool:
    current = installed_version(name)
    if current is None:
        return False
    # Solo se valida la igualdad exacta; para rangos alcanza con que exista.
    if operator == "==" and version:
        return current == version
    return True


def pending_requirements() -> list[str]:
    """Lista legible de lo que falta o está en otra versión."""
    pending: list[str] = []
    for name, version, operator in read_requirements():
        current = installed_version(name)
        if current is None:
            pending.append(f"{name} (no instalado)")
        elif not _is_satisfied(name, version, operator):
            pending.append(f"{name} {current} -> {version}")
    return pending


def ensure_requirements() -> bool:
    """Garantiza las dependencias. Devuelve False si no se pudieron dejar."""
    pending = pending_requirements()
    if not pending:
        return True

    path = _requirements_path()
    print("GX Build Watch: faltan dependencias o hay versiones distintas:")
    for item in pending:
        print(f"  - {item}")
    print(f"Instalando desde {path} ...")

    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--upgrade",
                "--disable-pip-version-check",
                "-r",
                str(path),
            ]
        )
    except OSError as error:
        print(f"No se pudo ejecutar pip: {error}")
        return False

    if result.returncode != 0:
        print("\nNo se pudieron instalar las dependencias.")
        print(f"Probar a mano:  {sys.executable} -m pip install -r {path}")
        return False

    remaining = pending_requirements()
    if remaining:
        print("Siguen sin cumplirse: " + ", ".join(remaining))
        return False

    print("Dependencias listas.\n")
    return True
