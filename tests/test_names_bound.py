"""Every name the code reads is bound somewhere: a name a function reads that nothing binds is a NameError only
when that line runs, and a line for one system runs only there.

`windows.boot_time` read `ctypes`, which `windows.py` imported only inside other functions: every test stood
the function in, the Windows run chose other tests, and on Windows the run-time's install ended its thread
there with nothing said (#1107's review, P3-2, P3-37). The project runs no linter, so this is the check for
that class: Python's own symbol tables, read for every module of src/ and scripts/ on any system."""

import builtins
import pathlib
import symtable

ROOT = pathlib.Path(__file__).resolve().parent.parent
# what every module has without binding it, and what the interpreter adds to a scope of its own accord
GIVEN = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__spec__", "__package__", "__path__", "__loader__", "__builtins__",
                               "__class__", "__conditional_annotations__", "__annotate__", "__classdict__", "__annotations__"}


def sources():
    found = sorted(p for top in ("src", "scripts") for p in (ROOT / top).rglob("*.py") if "__pycache__" not in p.parts)
    assert len(found) > 60 and ROOT / "src" / "appkata_core" / "windows.py" in found, len(found)
    return found


def unbound(source: str, name: str = "<source>") -> list:
    """(scope, name) for each name `source` reads as a global and never binds: not at the module's top (an
    import, an assignment, a def, a class), not by a `global` statement's assignment in a function, and no
    builtin. A module with `import *` binds names this can't see, so it is refused rather than passed."""
    top = symtable.symtable(source, name, "exec")
    scopes, walk = [], [top]
    while walk:
        table = walk.pop()
        scopes.append(table)
        walk.extend(table.get_children())

    def binds(symbol):
        return symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace() or symbol.is_parameter()
    bound = {s.get_name() for s in top.get_symbols() if binds(s)}
    bound |= {s.get_name() for table in scopes for s in table.get_symbols() if s.is_declared_global() and binds(s)}
    assert "*" not in bound, f"{name}: import * binds names this check can't see"
    return sorted({(table.get_name(), s.get_name()) for table in scopes for s in table.get_symbols()
                   if s.is_referenced() and (s.is_global() or table is top) and not (table is not top and s.is_local())
                   and s.get_name() not in bound and s.get_name() not in GIVEN})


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


def test_every_name_a_module_reads_is_bound_in_it():
    found = {str(path.relative_to(ROOT)): names for path in sources() if (names := unbound(path.read_text(encoding="utf-8"), str(path)))}
    assert found == {}, found
