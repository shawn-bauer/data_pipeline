"""AC-0.1.4: a static test fails if any production module other than the production
factory module calls ``load_config``, or touches the private construction key."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.fakes.config_dirs import REPO_ROOT

pytestmark = pytest.mark.unit

SRC = REPO_ROOT / "src" / "kras"
# The production factory module is WU3's kras/config/runtime.py (build_production_runtime).
# The package __init__ may re-export the name (an import, never a call).
ALLOWED_CALLERS = {
    SRC / "config" / "runtime.py",
    SRC / "config" / "__init__.py",
    SRC / "config" / "loader.py",
}
INIT = SRC / "config" / "__init__.py"
DEFINING_MODULE = SRC / "config" / "loader.py"
KEY_OWNERS = {SRC / "config" / "types.py", DEFINING_MODULE}


def production_modules() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def references_to_names(
    tree: ast.AST, names: frozenset[str], *, imports_allowed: bool = False
) -> list[int]:
    """Line numbers of imports, names, attribute accesses and string constants.

    String constants catch ``getattr(m, "load_config")`` and ``importlib`` style access.
    With ``imports_allowed`` (the package ``__init__`` re-export) imports and the string
    entries of ``__all__`` are fine, but any call, attribute access or bare name is not.
    """
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if not imports_allowed and any(a.name in names for a in node.names):
                lines.append(node.lineno)
        elif isinstance(node, ast.Attribute) and node.attr in names:
            lines.append(node.lineno)
        elif isinstance(node, ast.Name) and node.id in names:
            lines.append(node.lineno)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value in names
            and not imports_allowed
        ):
            lines.append(node.lineno)
    return lines


LOAD_CONFIG = frozenset({"load_config"})
ISSUE = frozenset({"_issue", "_ISSUER_KEY"})


def references_to_load_config(
    tree: ast.AST, *, imports_allowed: bool = False
) -> list[int]:
    return references_to_names(tree, LOAD_CONFIG, imports_allowed=imports_allowed)


def callers_of_load_config(paths: list[Path]) -> set[Path]:
    callers = set()
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if references_to_load_config(tree, imports_allowed=path == INIT):
            callers.add(path)
    return callers


def test_only_the_production_factory_references_load_config() -> None:
    # traces: AC-0.1.4
    offenders = callers_of_load_config(production_modules()) - ALLOWED_CALLERS
    assert (
        not offenders
    ), f"load_config called outside the production factory: {sorted(offenders)}"


def test_the_static_check_detects_callers_and_aliases(tmp_path: Path) -> None:
    # traces: AC-0.1.4
    cases = {
        "call.py": "from kras.config.loader import load_config\nload_config(1)\n",
        "attr.py": "import kras.config.loader as m\nm.load_config(1)\n",
        "alias.py": "from kras.config.loader import load_config as lc\nlc(1)\n",
        "import_only.py": "from kras.config import load_config\n",
        "assigned.py": "import kras.config as c\nf = c.load_config\n",
        "getattr.py": "import kras.config as c\nf = getattr(c, 'load_config')\n",
    }
    paths = []
    for name, source in cases.items():
        path = tmp_path / name
        path.write_text(source, encoding="utf-8")
        paths.append(path)
    clean = tmp_path / "clean.py"
    clean.write_text("import kras.config as c\nx = c.stamp_record\n", encoding="utf-8")
    assert callers_of_load_config([*paths, clean]) == set(paths)


def test_only_the_loader_touches_the_private_construction_key() -> None:
    # traces: AC-0.1.4
    offenders = []
    for path in production_modules():
        if path in KEY_OWNERS:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if references_to_names(tree, ISSUE):
            offenders.append(path)
    assert not offenders, offenders


def test_init_may_import_load_config_but_not_call_it(tmp_path: Path) -> None:
    # traces: AC-0.1.4
    reexport = ast.parse(
        "from kras.config.loader import load_config\n__all__ = ['load_config']\n"
    )
    assert references_to_load_config(reexport, imports_allowed=True) == []
    called = ast.parse("from kras.config.loader import load_config\nload_config(1)\n")
    assert references_to_load_config(called, imports_allowed=True) == [2]
    assert INIT.exists()


def test_the_key_check_detects_names_attributes_and_strings() -> None:
    # traces: AC-0.1.4
    for source in (
        "from kras.config.types import _ISSUER_KEY\n",
        "import kras.config.types as t\nt.LoadedConfig._issue(1)\n",
        "x = getattr(cls, '_issue')\n",
        "k = _ISSUER_KEY\n",
    ):
        assert references_to_names(ast.parse(source), ISSUE), source
    assert not references_to_names(ast.parse("x = 1\n"), ISSUE)


def test_production_code_never_imports_tests() -> None:
    for path in production_modules():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            assert not [
                n for n in names if n == "tests" or n.startswith("tests.")
            ], path
