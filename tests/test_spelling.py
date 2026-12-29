"""US English in every tracked text file (scripts/spelling.py, the owner's rule): the check itself, and
its matcher on case, the parts of an identifier, word boundaries, the "cancelled" exception and the
allow list.

How British forms got in: the text was written in them from the start, code, documents and UI alike,
and nothing read it for spelling. The class: a convention of the whole text that no check holds, so
each new line follows the lines around it. The sweep moved the text once; this reads every file git
tracks, so a merge of work begun before the sweep, or a new line, fails here with the place."""

import json
import os
import subprocess
import sys

import pytest

import written  # noqa: E402

# the files as written: in a mutation run, the checkout, not mutmut's copy (tests/written.py)
ROOT = written.root()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import spelling  # noqa: E402

RULES = spelling.load()


def _rules(**parts):
    base = {"words": {"centre": "center"}, "stems": [], "keep": [], "allow": [], "exclude": []}
    return spelling.Rules({**base, **parts})


def _words(line, rel="a.py", rules=RULES):
    return [(word, us) for _, _, word, us in rules.hits(line, rel)]


def _tracked():
    try:
        return spelling.tracked(ROOT)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git work tree (the Windows VM's copy of the sources)")


def test_no_british_form_in_any_tracked_file():
    found, unused = spelling.check(RULES, ROOT, _tracked())
    left = "\n".join(f"{rel}:{line}:{word} ({us})" for rel, line, word, us in found)
    assert not found, f"British forms (`python3 scripts/spelling.py fix` rewrites them):\n{left}"
    assert not unused, f"scripts/spelling.json allows texts that no file has any more: {unused}"


def test_every_exclusion_still_names_a_file():
    files = _tracked()
    for pattern, reason in RULES.exclude:
        assert any(spelling.fnmatch.fnmatchcase(rel, pattern) for rel in files), pattern
    assert RULES.excluded("tests/durations/docs.json") and RULES.excluded("docs/hardening/mutation/survivors/trust.json")
    assert not RULES.excluded("docs/testing.md") and not RULES.excluded("tests/test_backend.py")


def test_a_form_keeps_its_case():
    assert _words("the behaviour, Behaviour and BEHAVIOUR") == [
        ("behaviour", "behavior"), ("Behaviour", "Behavior"), ("BEHAVIOUR", "BEHAVIOR")]
    assert RULES.fixed("Colour: grey. Licence? CENTRE")[0] == "Color: gray. License? CENTER"


def test_an_identifier_is_read_in_its_parts():
    for name, us in (("labelColour", "labelColor"), ("label_colour", "label_color"), ("LABEL_COLOUR", "LABEL_COLOR"),
                     ("XMLColourMap", "XMLColorMap"), ("test_files_are_totalled_by_area", "test_files_are_totaled_by_area"),
                     ("colour2", "color2"), ("isCentred", "isCentered"), ("off-centre", "off-center")):
        assert RULES.fixed(name) == (us, 1), name


def test_a_form_is_matched_whole():
    for text in ("cancellation", "colourblindx", "a tour of four hours", "emphasis", "the analyses", "a promise",
                 "an optimist", "advertised and exercised", "installed, spelled and called", "the organism",
                 "de minimis", "photos géolocalisées", "LABELCOLOUR", "greyhound"):
        assert _words(text) == [], text
    # a letter of another alphabet beside it makes it another language's word
    assert _words("localisé") == [] and _words("localise") == [("localise", "localize")]


def test_a_stem_takes_its_endings_and_prefixes():
    for british, us in (("recognise", "recognize"), ("recognised", "recognized"), ("recognises", "recognizes"),
                        ("recognising", "recognizing"), ("serialisation", "serialization"),
                        ("unrecognised", "unrecognized"), ("deserialiser", "deserializer"),
                        ("reinitialise", "reinitialize"), ("misbehaviours", "misbehaviors"),
                        ("behavioural", "behavioral"), ("neighbouring", "neighboring"), ("favourite", "favorite"),
                        ("honourable", "honorable"), ("colourful", "colorful"), ("flavoured", "flavored")):
        assert _words(british) == [(british, us)]
    for british, us in (("labelled", "labeled"), ("labelling", "labeling"), ("travelled", "traveled"),
                        ("modelling", "modeling"), ("centre", "center"), ("licence", "license"), ("grey", "gray"),
                        ("catalogue", "catalog"), ("artefact", "artifact"), ("whilst", "while")):
        assert _words(british) == [(british, us)]


def test_an_escape_before_a_form_isnt_part_of_it():
    assert RULES.fixed('"one\\noptimise\\tcolour"')[0] == '"one\\noptimize\\tcolor"'
    assert _words("noptimise") == []


def test_cancelled_and_cancelling_stay():
    for text in ("cancelled", "Cancelling…", "ERROR_CANCELLED", "wasCancelled", "test_a_cancelled_install"):
        assert _words(text) == [], text
    assert set(RULES.keep) == {"cancelled", "cancelling"} and all(RULES.keep.values())
    with pytest.raises(ValueError, match="keep"):
        _rules(words={"cancelled": "canceled"}, keep=[{"word": "cancelled", "reason": "the exception"}])


def test_an_allowed_text_keeps_its_spelling_and_only_there():
    rules = _rules(allow=[{"text": "Fitness Centre Pro", "reason": "a product's name"},
                          {"text": "city centre", "path": "docs/*", "reason": "a quoted message"}])
    used = set()
    assert rules.hits('name = "Fitness Centre Pro"  # in the centre', "a.py", used) == [(38, 44, "centre", "center")]
    assert used == {0}
    assert rules.hits("the city centre", "docs/a.md", used) == [] and used == {0, 1}
    assert _words("the city centre", "src/a.py", rules) == [("centre", "center")]
    assert _words("Fitness centre pro", rules=rules) == [("centre", "center")]
    # the one text allowed today, in a file that shows it and beside a form of AppKata's own
    line = '"A note taking and to-do application with synchronisation", its colour'
    assert _words(line, "scripts/demo_data.py") == [("colour", "color")]


def test_check_reads_paths_and_lines_and_names_an_allowed_text_nothing_has(tmp_path):
    rules = _rules(allow=[{"text": "Old Centre", "reason": "a name"}], exclude=[{"path": "out/*", "reason": "recorded"}])
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "a.txt").write_text("the centre\n")
    (tmp_path / "centre.txt").write_text("one\nthe Centre and the centre\n")
    (tmp_path / "bin.dat").write_bytes(b"centre\0centre")
    (tmp_path / "latin1.txt").write_bytes(b"centre \xe9")
    (tmp_path / "sub").mkdir()                                   # a submodule: a path that is a folder
    files = ["out/a.txt", "centre.txt", "bin.dat", "latin1.txt", "sub", "gone.txt"]
    assert spelling.check(rules, str(tmp_path), files) == (
        [("centre.txt", 0, "centre", "center"), ("centre.txt", 2, "Centre", "Center"), ("centre.txt", 2, "centre", "center")],
        ["Old Centre"])


def test_fix_rewrites_what_check_finds_and_nothing_else(tmp_path):
    rules = _rules(allow=[{"text": "Old Centre", "reason": "a name"}], exclude=[{"path": "out/*", "reason": "recorded"}])
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "a.txt").write_text("the centre\n")
    (tmp_path / "a.txt").write_bytes(b"the Centre of Old Centre\r\ncentre, no newline")
    (tmp_path / "b.txt").write_text("nothing\n")
    (tmp_path / "bin.dat").write_bytes(b"centre\0")
    files = ["out/a.txt", "a.txt", "b.txt", "bin.dat"]
    assert spelling.fix(rules, str(tmp_path), files) == {"a.txt": 2}
    assert (tmp_path / "a.txt").read_bytes() == b"the Center of Old Centre\r\ncenter, no newline"
    assert (tmp_path / "out" / "a.txt").read_text() == "the centre\n" and (tmp_path / "bin.dat").read_bytes() == b"centre\0"
    assert spelling.check(rules, str(tmp_path), files) == ([], [])


def test_the_command_reports_and_fixes(tmp_path, monkeypatch, capsys):
    (tmp_path / "a.txt").write_text("the colour\n")
    (tmp_path / "b.txt").write_text("the centre\n")
    monkeypatch.setattr(spelling, "tracked", lambda root: ["a.txt", "b.txt"])
    monkeypatch.setattr(spelling, "load", lambda: _rules(words={"centre": "center", "colour": "color"}))
    assert spelling.main(["check"], str(tmp_path)) == 1
    out = capsys.readouterr()
    assert out.out == "a.txt:1:colour (color)\nb.txt:1:centre (center)\n" and "2 British forms" in out.err
    assert spelling.main(["fix", str(tmp_path / "a.txt")], str(tmp_path)) == 0
    assert capsys.readouterr().out == "a.txt: 1\n1 forms in 1 files\n"
    assert (tmp_path / "b.txt").read_text() == "the centre\n"
    assert spelling.main(["fix"], str(tmp_path)) == 0 and (tmp_path / "b.txt").read_text() == "the center\n"
    capsys.readouterr()
    assert spelling.main(["check"], str(tmp_path)) == 0 and capsys.readouterr().out == ""
    monkeypatch.setattr(spelling, "load", lambda: _rules(allow=[{"text": "Old Centre", "reason": "a name"}]))
    assert spelling.main(["check"], str(tmp_path)) == 1
    assert capsys.readouterr().out == "scripts/spelling.json: allow: nothing has 'Old Centre' any more\n"
    for argv in ([], ["check", "a.txt"], ["hash"]):
        assert spelling.main(argv, str(tmp_path)) == 2
        assert "spelling.py check" in capsys.readouterr().err


def test_run_as_a_script_it_checks_the_repository():
    _tracked()
    run = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "scripts", "spelling.py"), "check"],
                         capture_output=True, text=True)
    assert (run.returncode, run.stdout) == (0, ""), run.stdout + run.stderr


def test_the_list_is_checked_as_it_is_read(tmp_path):
    for parts, message in (
            ({"words": {"centre": "centre"}}, "becomes itself"),
            ({"words": {"centre": "center", "center": "centre"}}, "a US form and a British one"),
            ({"words": {"Centre": "center"}}, "lower-case letters"),
            ({"words": {"centre": 1}}, "words"),
            ({"words": ["centre"]}, "words"),
            ({"stems": {"a": "b"}}, "stems"),
            ({"stems": [{"stems": {"colour": "color"}, "endings": [], "prefixes": [""]}]}, "endings"),
            ({"stems": [{"stems": {"centr": "cent"}, "endings": ["e"], "prefixes": [""]}]}, "two things"),
            ({"keep": [{"word": "cancelled"}]}, "reason"),
            ({"allow": [{"text": "Old Centre", "reason": " "}]}, "reason"),
            ({"exclude": [{"reason": "recorded"}]}, "path")):
        with pytest.raises(ValueError, match=message):
            _rules(**parts)
    with pytest.raises(ValueError, match="words"):
        spelling.Rules([])
    path = tmp_path / "spelling.json"
    path.write_text(json.dumps({"words": {"centre": "center"}, "stems": [], "keep": [], "allow": [], "exclude": []}))
    assert spelling.load(str(path)).forms == {"centre": "center"}
