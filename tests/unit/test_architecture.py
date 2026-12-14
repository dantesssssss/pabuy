"""Enforces the dependency rule from docs/ARCHITECTURE.md by inspecting imports statically."""

import ast
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[2] / "src" / "checklist_bot"

# Package path (relative to src/checklist_bot) -> modules it must never import.
FORBIDDEN_IMPORTS: dict[str, tuple[str, ...]] = {
    "domain": (
        "aiogram",
        "sqlalchemy",
        "alembic",
        "pydantic_settings",
        "checklist_bot.application",
        "checklist_bot.config",
        "checklist_bot.infrastructure",
        "checklist_bot.presentation",
    ),
    "application": (
        "aiogram",
        "sqlalchemy",
        "alembic",
        "checklist_bot.infrastructure",
        "checklist_bot.presentation",
    ),
    "infrastructure": (
        "aiogram",
        "checklist_bot.presentation",
    ),
    # Handlers talk to application services only; sessions are opened in middlewares.
    "presentation/telegram/handlers": (
        "sqlalchemy",
        "checklist_bot.infrastructure",
    ),
}


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            modules.add(node.module)
    return modules


def _is_within(module: str, package: str) -> bool:
    return module == package or module.startswith(f"{package}.")


@pytest.mark.parametrize(("layer", "forbidden"), FORBIDDEN_IMPORTS.items())
def test_layer_respects_dependency_rule(layer: str, forbidden: tuple[str, ...]) -> None:
    layer_dir = PACKAGE_ROOT / layer
    sources = sorted(layer_dir.rglob("*.py"))
    assert sources, f"No Python files found in {layer_dir}; update FORBIDDEN_IMPORTS."

    violations = [
        f"{source.relative_to(PACKAGE_ROOT)} imports {module}"
        for source in sources
        for module in sorted(_imported_modules(source))
        if any(_is_within(module, package) for package in forbidden)
    ]

    assert not violations, "Dependency rule violated:\n" + "\n".join(violations)
