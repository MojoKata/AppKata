"""The mutation trial's module (docs/testing.md, "The trial"): code made only to be mutated, so that
a trial of the mutation tools ends in every outcome, each a known number of times. No part of
AppKata, and in no area: nothing loads it but its own test beside it, `trial.py`.

Each function is planted for one outcome, which `trial.py` brings about and `planted.json` counts.
The counts are of the changes mutmut makes (its pin: MUTMUT, packaging/versions.env), so they move
only with this file or with that pin; a trial fails on any other count, and says which.

A line's comment says what mutmut makes of it, or how many changes."""


def caught(a, b):
    """Killed: its test holds the value, so each change fails it."""
    return a * 2 + b  # a / 2 + b, a * 3 + b, a * 2 - b


def missed(a, b):
    """Survived: its test runs it and asks only for a number, which each change still gives."""
    return a + b + 1  # a - b + 1, a + b - 1, a + b + 2


def unreached(a):
    """No tests: no test calls it."""
    return a - 1  # a + 1, a - 2


def looping(n):
    """Timeout: counts an odd number down to nothing, and each change never gets there."""
    while n:
        n -= 1  # n = 1, n += 1, n -= 2: none of them reaches 0 from 3
    return n


def unstartable(a, b):
    """Not run: the one test that reaches it has an id pytest can't find again, so no run of its
    changes' tests starts (mutmut's exit 255). More changes than a run lets pass, so the run ends
    failed on them (MANY_UNSTARTED, scripts/mutate.py)."""
    low = a - b  # 2: the value, the sign
    high = a + b  # 2
    span = high - low + 1  # 4: the value, each sign, the number
    area = span * span  # 2
    edge = span * 4 - 4  # 5: the value, each sign, each number
    return area - edge + low * 2 - 1  # 6: each sign, each number
