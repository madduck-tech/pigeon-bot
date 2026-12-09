"""Executable code rules from CLAUDE.md (ADR-0023). Run: python -m tools.check_rules."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

SERVICES = Path(__file__).resolve().parents[1] / "src" / "pigeon" / "services"
WALL_CLOCK_CALLS = {"now", "utcnow", "today"}


def _root_name(node: ast.expr) -> str | None:
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def violations(path: Path, source: str) -> list[str]:
    tree = ast.parse(source, filename=str(path))
    modules: set[str] = set()
    classes: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "datetime":
                    modules.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "datetime":
            for alias in node.names:
                classes.add(alias.asname or alias.name)

    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "aiogram":
                    found.append(f"{path}:{node.lineno}: services must not import aiogram")
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "aiogram":
            found.append(f"{path}:{node.lineno}: services must not import aiogram")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in WALL_CLOCK_CALLS
        ):
            value = node.func.value
            hit = isinstance(value, ast.Name) and value.id in classes
            hit = hit or _root_name(value) in modules
            if hit:
                found.append(
                    f"{path}:{node.lineno}: services must use the injected clock, not wall time"
                )
    return found


def main() -> int:
    found = []
    files = sorted(SERVICES.rglob("*.py"))
    for path in files:
        found.extend(violations(path, path.read_text()))
    for line in found:
        print(line)
    print(f"check_rules: {len(files)} files, {len(found)} violation(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
