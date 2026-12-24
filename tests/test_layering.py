"""Ratchet for backend dependency direction: imports must point down the layer order."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "xuntu"
# Stable cores first, volatile shells last. Top-level modules (main, data_migration, peer_sync,
# desktop_sidecar) and the migration/ package form the application shell and may import anything.
LAYERS = ["core", "parsing", "library", "reader", "knowledge", "agent"]

# Known upward imports, frozen so the debt cannot grow. Delete an entry when its import
# is removed; never add one.
KNOWN_UPWARD = {
    ("core/settings.py", "parsing"),
    ("library/zotero_import_enricher.py", "knowledge"),
    ("library/zotero_import_enricher.py", "reader"),
    ("reader/paper_reader.py", "knowledge"),
    ("reader/pdf_annotations.py", "knowledge"),
}


def layer_files(root: Path = SRC) -> list[Path]:
    return [p for p in root.rglob("*.py") if p.relative_to(root).parts[0] in LAYERS]


def _absolute(name: str, level: int, package: tuple[str, ...]) -> str:
    """`name` with `level` leading dots, imported from a module of `package`."""
    if not level:
        return name
    base = package[: len(package) - level + 1]
    return ".".join([*base, name] if name else base)


def _argument(call: ast.Call, index: int, keyword: str) -> ast.expr | None:
    if len(call.args) > index:
        return call.args[index]
    return next((k.value for k in call.keywords if k.arg == keyword), None)


def _dynamic_target(call: ast.Call, loader: str, package: tuple[str, ...]) -> str | None:
    """What import_module(name, package) / __import__(name, …, level) loads, if it is literal."""
    name = _argument(call, 0, "name")
    if not (isinstance(name, ast.Constant) and isinstance(name.value, str)):
        return None
    if loader == "__import__":  # relative through `level`, from the calling module's package
        level = _argument(call, 4, "level")
        if level is None:
            return name.value
        if not (isinstance(level, ast.Constant) and isinstance(level.value, int)):
            return None
        return _absolute(name.value, level.value, package)
    dots = len(name.value) - len(name.value.lstrip("."))
    if not dots:
        return name.value
    anchor = _argument(call, 1, "package")  # relative to `package`, or this file's by default
    if isinstance(anchor, ast.Constant) and isinstance(anchor.value, str):
        package = tuple(anchor.value.split("."))
    elif not (anchor is None or (isinstance(anchor, ast.Name) and anchor.id == "__package__")):
        return None
    return _absolute(name.value[dots:], dots, package)


def imported_modules(tree: ast.AST, package: tuple[str, ...]) -> Iterator[str]:
    """Every module name a file imports that can be known without running it."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = _absolute(node.module or "", node.level, package)
            yield module
            # `from xuntu import agent`: an imported name may be a module itself.
            yield from (f"{module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Call) and (
            loader := getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        ) in {"import_module", "__import__"}:
            if (module := _dynamic_target(node, loader, package)) is None:
                continue
            yield module
            # __import__(name, globals, locals, fromlist): like `from name import …`.
            fromlist = _argument(node, 3, "fromlist")
            if isinstance(fromlist, ast.List | ast.Tuple):
                yield from (
                    f"{module}.{item.value}"
                    for item in fromlist.elts
                    if isinstance(item, ast.Constant) and isinstance(item.value, str)
                )
        # ponytail: not read statically: a name built or held at run time (variable, f-string;
        # B6), a module reached by attribute after `import xuntu` (B1), and other loaders such as
        # pkgutil.resolve_name (B7).


def upward_imports(root: Path = SRC) -> set[tuple[str, str]]:
    shell = {p.stem for p in root.iterdir() if p.suffix == ".py" or p.is_dir()} - set(LAYERS)
    found: set[tuple[str, str]] = set()
    for path in layer_files(root):
        rel = path.relative_to(root)
        rank = LAYERS.index(rel.parts[0])
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name in imported_modules(tree, ("xuntu", *rel.parts[:-1])):
            parts = name.split(".")
            if parts[0] != "xuntu" or len(parts) < 2:
                continue
            target = parts[1]
            if target in LAYERS and LAYERS.index(target) <= rank:
                continue
            if target in LAYERS or target in shell - {"__init__", "__pycache__"}:
                found.add((rel.as_posix(), target))
    return found


def test_backend_imports_point_down_the_layer_order() -> None:
    assert len(layer_files()) >= 50, "the layer directories moved: the scan would find nothing"
    actual = upward_imports()
    new = sorted(actual - KNOWN_UPWARD)
    assert not new, "\n".join(
        f"src/xuntu/{file} [layering] imports xuntu.{target}: depend on a lower layer instead"
        for file, target in new
    )
    assert KNOWN_UPWARD - actual == set(), "debt paid: remove these entries from KNOWN_UPWARD"


def test_an_upward_import_is_caught(tmp_path: Path) -> None:
    """Golden negative: parsing/parse_jobs.py line 21 as it was before 5a101c8 (#37)."""
    (tmp_path / "parsing").mkdir()
    (tmp_path / "parsing" / "parse_jobs.py").write_text(
        "from xuntu.core.limits import MAX_UPLOAD_BYTES\n"
        "from xuntu.library.paper_store import open_verified_pdf, source_pdf_path\n",
        encoding="utf-8",
    )
    assert upward_imports(tmp_path) - KNOWN_UPWARD == {("parsing/parse_jobs.py", "library")}


@pytest.mark.parametrize(
    ("source", "target"),
    [
        ("from ..agent import pi_agent", "agent"),
        ("from xuntu import agent", "agent"),
        ("from xuntu import main", "main"),
        ("import importlib\n_m = importlib.import_module('xuntu.agent.pi_agent')", "agent"),
        ("_m = __import__('xuntu.knowledge')", "knowledge"),
        ("import importlib\n_m = importlib.import_module(name='xuntu.agent')", "agent"),
        ("_m = __import__('xuntu', fromlist=['agent'])", "agent"),
        ("from .. import agent", "agent"),
        ("import importlib\n_m = importlib.import_module('.pi_agent', 'xuntu.agent')", "agent"),
        ("import importlib\n_m = importlib.import_module('.x', package='xuntu.reader')", "reader"),
        ("_m = __import__('agent', globals(), locals(), [], 2)", "agent"),
        ("_m = __import__('', globals(), locals(), ['agent'], level=2)", "agent"),
        (
            "from importlib import import_module\n_m = import_module('..reader', __package__)",
            "reader",
        ),
    ],
)
def test_every_static_import_form_is_caught(tmp_path: Path, source: str, target: str) -> None:
    (tmp_path / "core").mkdir()
    (tmp_path / "main.py").write_text("", encoding="utf-8")
    (tmp_path / "core" / "probe.py").write_text(source + "\n", encoding="utf-8")
    assert upward_imports(tmp_path) == {("core/probe.py", target)}


def test_downward_and_unknowable_imports_are_not_flagged(tmp_path: Path) -> None:
    (tmp_path / "reader").mkdir()
    (tmp_path / "reader" / "probe.py").write_text(
        "from . import web_reader\n"
        "from ..core import limits\n"
        "from xuntu import __version__\n"
        "import importlib\n"
        "_m = importlib.import_module(name)\n"
        "_m = importlib.import_module('..main', 'other_pkg.sub')\n",
        encoding="utf-8",
    )
    assert upward_imports(tmp_path) == set()


def test_custom_field_storage_does_not_serve_http() -> None:
    """Tables, rules and projection stay in custom_fields; routes and share packs moved out."""
    tree = ast.parse((SRC / "library" / "custom_fields.py").read_text(encoding="utf-8"))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert imported & {"APIRouter", "Request", "run_in_threadpool"} == set()
    routes = ast.parse((SRC / "library" / "custom_fields_routes.py").read_text(encoding="utf-8"))
    defined = {node.name for node in routes.body if isinstance(node, ast.FunctionDef)}
    assert "create_custom_fields_router" in defined
