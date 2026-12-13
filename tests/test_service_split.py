"""service is a package a name moved into a submodule must be patched there, not on `service`."""

import ast
import re
from pathlib import Path

from agentic_sim_world_gen import service

ROOT = Path(__file__).resolve().parents[1]


def _defined(mod) -> set[str]:
    t = ast.parse(Path(mod.__file__).read_text())
    out = {n.name for n in t.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    out |= {g.id for n in t.body if isinstance(n, ast.Assign) for g in n.targets if isinstance(g, ast.Name)}
    return out | {n.target.id for n in t.body if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)}


SUBMODULES = (service.isaac, service.fixes, service.photos, service.edits, service.read, service.mutate)


def _imported(mod) -> set[str]:
    """Names a submodule imports from outside service and uses (not `core` / the sibling aliases)."""
    t = ast.parse(Path(mod.__file__).read_text())
    names = {a.asname or a.name for n in t.body if isinstance(n, ast.ImportFrom) and n.module != "agentic_sim_world_gen.service"
             and not (n.module or "").startswith("__") for a in n.names}
    used = {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
    return {n for n in names & used if n not in ("annotations", "core")}


def test_moved_names_are_re_exported():
    for mod in SUBMODULES:
        for name in _defined(mod):
            assert getattr(service, name) is getattr(mod, name), (mod.__name__, name)


def test_submodules_read_each_other_through_the_defining_module():
    """`core.<name>` of a name another submodule defines reads the re-exported copy: a patch of the defining
    module would not reach that call. Such names go through the module (`_photos.<name>`)."""
    where = {n: m for m in SUBMODULES for n in _defined(m)}
    bad = [f"{m.__name__}: core.{n}" for m in SUBMODULES
           for n in re.findall(r"\bcore\.(\w+)", Path(m.__file__).read_text()) if n in where]
    assert bad == []


def test_no_test_patches_a_moved_name_on_service():
    """`setattr(service, "live_available", ...)` would patch only the re-exported copy; the callers use
    service.isaac's, so the fake would be skipped without any error."""
    # also what a submodule imports and calls (solve, check, ...): it looks them up in its own namespace
    moved = "|".join(sorted(set().union(*map(_defined, SUBMODULES), *map(_imported, SUBMODULES))))
    # setattr(service, "x", ...) (also over two lines) and "agentic_sim_world_gen.service.x" for mock.patch / setattr by path
    pat = re.compile(rf"setattr\(\s*service\s*,\s*[\"']({moved})[\"']|[\"']agentic_sim_world_gen\.service\.({moved})\b")
    bad = [f"{p.name}:{p.read_text()[:m.start()].count(chr(10)) + 1}"
           for p in (ROOT / "tests").glob("*.py") if p.name != Path(__file__).name
           for m in pat.finditer(p.read_text())]
    assert bad == []


SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _own(scope) -> set[str]:
    """Names a scope binds itself (its parameters and assignments), not those of scopes nested in it."""
    out = {a.arg for a in ast.walk(scope.args) if isinstance(a, ast.arg)} if hasattr(scope, "args") else set()
    todo = list(ast.iter_child_nodes(scope))
    while todo:
        x = todo.pop()
        if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store):
            out.add(x.id)
        if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(x.name)
        if not isinstance(x, SCOPES):
            todo.extend(ast.iter_child_nodes(x))
    return out


def _free_loads(node, names: set[str], bound: frozenset = frozenset()):
    """Loads of `names` not bound by an enclosing scope (`reply` in resolve_notes(..., reply=None) is its own)."""
    if isinstance(node, SCOPES):
        bound = bound | _own(node)
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in names and node.id not in bound:
        yield node.id
    for c in ast.iter_child_nodes(node):
        yield from _free_loads(c, names, bound)


def test_init_calls_moved_names_through_their_module():
    """A bare `_auto_fix(...)` in service/__init__.py would call the re-exported copy: a patch of service.fixes
    would not reach it. The moved names are called as `_fixes._auto_fix(...)`."""
    moved = set().union(*map(_defined, SUBMODULES))
    t = ast.parse(Path(service.__file__).read_text())
    bad = sorted({f"{top.name}: {n}" for top in t.body if isinstance(top, (ast.FunctionDef, ast.ClassDef))
                  for n in _free_loads(top, moved)})
    assert bad == []


def test_isaac_scripts_exist():
    """The Isaac Sim scripts are found from service/isaac.py (one level deeper than the old service.py)."""
    for p in (service.CHECK_SCRIPT, service.FRONT_VIEWS_SCRIPT, service.RENDER_VIEW_SCRIPT, service.SDG_SCRIPT,
              service.NAV_MAP_SCRIPT):
        assert p.is_file(), p
        assert p.parent == ROOT / "scripts" / "isaac"
