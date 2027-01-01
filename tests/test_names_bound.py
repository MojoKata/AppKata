"""Every name the code reads is bound somewhere: a name a function reads that nothing binds is a NameError only
when that line runs, and a line for one system runs only there.

`windows.boot_time` read `ctypes`, which `windows.py` imported only inside other functions: every test stood
the function in, the Windows run chose other tests, and on Windows the run-time's install ended its thread
there with nothing said (#1107's review, P3-2, P3-37). The project runs no linter, so this is the check for
that class: Python's own symbol tables, read for every module of src/ and scripts/ on any system, with one
pass over the module's syntax for what the tables don't tell apart.

Its limits, which no check without following the program's flow removes: a name bound under a condition
(`if sys.platform == "win32": import winreg`) counts as bound wherever it is read, and so does a name the
module's top level reads after the handler or the `del` that unbound it. The builtins are the running
system's, and `WindowsError`, which only Windows has."""

import ast
import builtins
import pathlib
import symtable

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
# what every module has without binding it, and what the interpreter adds to a scope of its own accord (a class
# body's `__qualname__` and `__module__` among them)
GIVEN = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__spec__", "__package__", "__path__", "__loader__", "__builtins__",
                               "__class__", "__conditional_annotations__", "__annotate__", "__classdict__", "__annotations__",
                               "__qualname__", "__module__", "__cached__", "WindowsError"}


def sources():
    found = sorted(p for top in ("src", "scripts") for p in (ROOT / top).rglob("*.py") if "__pycache__" not in p.parts)
    assert len(found) > 60 and ROOT / "src" / "appkata_core" / "windows.py" in found, len(found)
    return found


class _Binds(ast.NodeVisitor):
    """What a scope's own statements bind and unbind, read from the syntax: `bound` by a statement that leaves the
    name bound (an import, a def, a class, an assignment with a value, a loop's or a `with`'s target, a `:=`
    wherever it stands, a `match` capture), `weak` by one that doesn't (an annotation with no value, an
    `except … as` name, which is unbound again after its handler), `deleted` by a `del`. The symbol tables count
    all of these alike as assigned (#1107's review, P4-10). Nested functions, classes and lambdas are scopes of
    their own and aren't entered; a comprehension's own variables are its own, and a `:=` inside it is the
    scope's (PEP 572), which the tables don't say of a module."""

    def __init__(self):
        self.bound, self.weak, self.deleted, self.globals, self.stars = set(), set(), set(), set(), []

    def scope(self, body):
        for node in body:
            self.visit(node)
        return self

    def visit_FunctionDef(self, node):
        self.bound.add(node.name)
        for extra in (*node.decorator_list, *node.args.defaults, *[d for d in node.args.kw_defaults if d is not None]):
            self.visit(extra)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        self.bound.add(node.name)
        for extra in (*node.decorator_list, *node.bases, *[k.value for k in node.keywords]):
            self.visit(extra)

    def visit_Lambda(self, node):
        pass

    def visit_Import(self, node):
        self.bound |= {(a.asname or a.name).split(".")[0] for a in node.names}

    def visit_ImportFrom(self, node):
        if any(a.name == "*" for a in node.names):
            self.stars.append(f"from {'.' * node.level}{node.module or ''} import *")
        self.bound |= {a.asname or a.name for a in node.names if a.name != "*"}

    def visit_Global(self, node):
        self.globals |= set(node.names)

    def visit_AnnAssign(self, node):
        if node.value is None:
            self.weak |= {n.id for n in ast.walk(node.target) if isinstance(n, ast.Name)}
        else:
            self.generic_visit(node)

    def visit_ExceptHandler(self, node):
        if node.name:
            self.weak.add(node.name)
        self.generic_visit(node)

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Store):
            self.bound.add(node.id)
        elif isinstance(node.ctx, ast.Del):
            self.deleted.add(node.id)

    def _captures(self, node):
        if getattr(node, "name", None):
            self.bound.add(node.name)
        if getattr(node, "rest", None):
            self.bound.add(node.rest)
        self.generic_visit(node)

    visit_MatchAs = visit_MatchStar = visit_MatchMapping = _captures

    def _comprehension(self, node):
        inner = _Binds().scope([*[g.iter for g in node.generators], *[i for g in node.generators for i in g.ifs],
                                *([node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt])])
        own = {n.id for g in node.generators for n in ast.walk(g.target) if isinstance(n, ast.Name)}
        self.bound |= inner.bound - own         # (a `:=` target inside it; its own variables stay its own)
        self.stars += inner.stars

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _comprehension


def unbound(source: str, name: str = "<source>") -> list:
    """(scope, name) for each name `source` reads as a global and nothing leaves bound: not the module's top (an
    import, an assignment, a def, a class), not a `global` statement's assignment in a function, and no builtin.
    A function reads the module's names when it is called, so for it a name is bound only by a statement that
    leaves it so: an annotation with no value, an `except … as` name and a name the top level deletes are none.
    The top level, and a class's body, read as they run: there the tables' own reading stands (see the module's
    words for what that lets through). A module with `import *` binds names this can't see, and fails by name."""
    tree = ast.parse(source, name)
    top_binds = _Binds().scope(tree.body)
    assert not top_binds.stars, f"{name}: `{top_binds.stars[0]}` binds names this check can't see"
    by_global = set()                           # what a function binds in the module by a `global` statement
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            inside = _Binds().scope(node.body)
            assert not inside.stars, f"{name}: `{inside.stars[0]}` binds names this check can't see"
            by_global |= inside.bound & inside.globals
    left_bound = (top_binds.bound - top_binds.deleted) | by_global
    top = symtable.symtable(source, name, "exec")
    scopes, walk = [], [top]
    while walk:
        table = walk.pop()
        scopes.append(table)
        walk.extend(table.get_children())

    def binds(symbol):
        return symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace() or symbol.is_parameter()
    as_it_runs = ({s.get_name() for s in top.get_symbols() if binds(s)} | top_binds.bound | by_global) - (top_binds.weak - top_binds.bound - {
        handler.name for handler in ast.walk(tree) if isinstance(handler, ast.ExceptHandler) and handler.name})
    return sorted({(table.get_name(), s.get_name()) for table in scopes for s in table.get_symbols()
                   if s.is_referenced() and (s.is_global() or table is top) and not (table is not top and s.is_local())
                   and s.get_name() not in (left_bound if table.get_type() == "function" else as_it_runs) and s.get_name() not in GIVEN})


def test_the_check_finds_a_name_bound_only_inside_another_function():
    """The check itself, on the bug's own shape and on what must pass."""
    assert unbound("import os\n\ndef a():\n    import ctypes\n    return ctypes.windll\n\ndef boot_time():\n    return ctypes.windll, os.name\n") \
        == [("boot_time", "ctypes")]
    assert unbound("x = nope\n") == [("top", "nope")]
    assert {n for _, n in unbound("class A:\n    y = missing\n    def m(self):\n        return [gone for _ in self.y]\n")} == {"missing", "gone"}
    passes = ("import os\nfrom a import b as c\nX = 1\n\ndef f(p, *a, k=2, **kw):\n    global LATE\n    LATE = 1\n    q = [i for i in a]\n"
              "    def g():\n        nonlocal q\n        q = len(q) + X + LATE\n        return c, os, p, k, kw, __file__, __name__\n    return g\n\n"
              "class K(Exception):\n    z: int = 3\n    def m(self):\n        return __class__, K, f, self.z\n\ntry:\n    pass\nexcept OSError as e:\n    print(e)\n"
              "with open(__file__) as fh:\n    pass\nfor n in ():\n    pass\nlam = lambda v: v + X\nmatch X:\n    case [first, *rest]:\n        print(first, rest)\n")
    assert unbound(passes) == []
    # P4-10: the shapes the tables alone got wrong, each way. What must pass:
    assert unbound("data = [(y := i) for i in range(3)]\n\ndef f():\n    return y, data\n") == []                    # a `:=` in a comprehension binds at the module
    assert unbound("class A:\n    q = __qualname__\n    m = __module__\n\nprint(__cached__)\n") == []             # what a class body and a module are given
    assert unbound("def f():\n    try:\n        pass\n    except WindowsError:\n        pass\n") == []             # Windows' own builtin, read on any system
    assert unbound("for n in (1, 2):\n    print(n)\ndel n\n\ntry:\n    pass\nexcept OSError as e:\n    print(e)\n") == []    # read at the top before it is unbound
    assert unbound("def g():\n    global LATE\n    LATE = 1\n\ndef f():\n    return LATE\n") == []
    # ...and what must fail: a name nothing leaves bound, read by a function
    assert unbound("x: int\n\ndef f():\n    return x\n") == [("f", "x")] and unbound("x: int\nprint(x)\n") == [("top", "x")]      # an annotation alone
    assert unbound("zz = 1\ndel zz\n\ndef f():\n    return zz\n") == [("f", "zz")]                               # bound, then deleted
    assert unbound("def g():\n    global G\n    del G\n\ndef f():\n    return G\n") == [("f", "G")]               # a function that only deletes it
    assert unbound("try:\n    pass\nexcept OSError as e:\n    pass\n\ndef f():\n    return e\n") == [("f", "e")]   # unbound again after its handler
    # a star import is refused by its own name, in a function too (no symbol says it is there)
    for star in ("from os import *\n\ndef f():\n    return getcwd()\n", "def f():\n    pass\n\nif True:\n    from .a import *\n"):
        with pytest.raises(AssertionError, match=r"import \*` binds names this check can't see"):
            unbound(star, "m.py")


def test_every_name_a_module_reads_is_bound_in_it():
    found = {str(path.relative_to(ROOT)): names for path in sources() if (names := unbound(path.read_text(encoding="utf-8"), str(path)))}
    assert found == {}, found
