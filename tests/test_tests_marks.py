"""The marks on the tests themselves: none is written twice on one test.

#1107's review, P4-15: round 3 pasted new tests between a decorator and the function it stood on, three times.
`@linux_files` and a section's comment ended up on the test pasted under them, which then had the mark twice,
and the test they belonged to had none. The mark skips a test on Windows, and the Windows tier skips that file
whole today, so nothing failed. The class is a test put between a decorator and its function: what it leaves
behind, every time, is a function with one decorator twice, which this finds in every test file.
"""

import ast
import os

TESTS = os.path.dirname(os.path.abspath(__file__))


def twice(source: str) -> list:
    """(function, decorator) for each function of `source` that has the same decorator more than once, a
    parametrize apart (two of those with different arguments are two marks)."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            seen = [ast.unparse(d) for d in node.decorator_list]
            found += [(node.name, d) for d in sorted(set(seen)) if seen.count(d) > 1]
    return found


def test_no_test_has_the_same_mark_twice():
    found = []
    for name in sorted(os.listdir(TESTS)):
        if name.endswith(".py"):
            with open(os.path.join(TESTS, name), encoding="utf-8") as f:
                found += [f"{name}: {function} has {mark} twice" for function, mark in twice(f.read())]
    assert found == [], "\n".join(found)


def test_the_check_finds_a_mark_written_twice_and_leaves_two_different_ones():
    assert twice("@linux_files\n# a comment\n@linux_files\ndef test_a(): pass\n") == [("test_a", "linux_files")]
    assert twice("@pytest.mark.parametrize('a', [1])\n@pytest.mark.parametrize('a', [1])\ndef test_b(a): pass\n") == [
        ("test_b", "pytest.mark.parametrize('a', [1])")]
    assert twice("@linux_files\n@pytest.mark.parametrize('a', [1])\n@pytest.mark.parametrize('b', [1])\ndef test_c(a, b): pass\n"
                 "@linux_files\ndef test_d(): pass\n") == []
