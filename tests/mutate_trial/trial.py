"""The mutation trial's own test (docs/testing.md, "The trial"): the only tests a trial runs, of the
module beside it, `faux.py`. Each brings about one outcome for one function's changes; `planted.json`
holds how many of each.

It is no part of tier 1: pytest collects a file named `test_*.py`, and this one only when it is
named (`pytest tests/mutate_trial/trial.py`, which is how the trial's run selects it, and how
tests/test_mutate.py runs it on the module as written). One of its ids isn't the same from one
process to the next, on purpose, and tier 1's lists of ids couldn't hold it."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile

import pytest

# By the name mutmut gives the module's changes, its path from the root: a change runs only in a
# module of that name. The file beside this one: in a run that is mutmut's, with every change in it.
_spec = importlib.util.spec_from_file_location(
    "tests.mutate_trial.faux", os.path.join(os.path.dirname(os.path.abspath(__file__)), "faux.py"))
faux = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(faux)


def test_caught_is_held_to_its_value():
    assert faux.caught(3, 4) == 10


def test_missed_is_run_and_not_checked():
    assert isinstance(faux.missed(1, 2), int)


def test_looping_counts_down_to_nothing():
    assert faux.looping(3) == 0


# A Python the test starts, as tier 1's tests start hundreds, somewhere that is not the run's copy. In a
# run's first pass it must find the module's code running as written, and it must have this process's
# environment, every name of it: a test that holds a program it starts to its own environment reads them
# all, and a run that changed one for its own ends failed that test in mutmut's pass alone (the name set
# back to "" where this process has "stats": #1057's trial on d815afc). It reaches no function of the
# module in this process, so no change's run includes it, and what it runs there mutmut can't count.
STARTED = ("import importlib.util, json, os, sys\n"
           "spec = importlib.util.spec_from_file_location('tests.mutate_trial.faux', sys.argv[1])\n"
           "faux = importlib.util.module_from_spec(spec)\n"
           "spec.loader.exec_module(faux)\n"
           "print(json.dumps([os.environ.get('MUTANT_UNDER_TEST'), faux.caught(3, 4)]))\n")


def test_a_python_the_test_starts_has_this_ones_environment_and_runs_the_module_as_written():
    ran = subprocess.run([sys.executable, "-c", STARTED, _spec.origin], capture_output=True, text=True, cwd=tempfile.gettempdir(), timeout=120)
    assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout) == [os.environ.get("MUTANT_UNDER_TEST"), 10]


# The id holds the process that collected the test. mutmut's first pass notes the tests that reach
# each function by their ids, in one process; each change's run is given those ids in another, where
# this test has another id. pytest can't find the one it is given and refuses the run (its exit 4),
# and the change's worker exits 255 with no test run.
@pytest.mark.parametrize("collected_by", [os.getpid()])
def test_unstartable_has_an_id_of_the_process_that_collected_it(collected_by):
    assert faux.unstartable(5, 2) == 14
