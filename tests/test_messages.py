"""The messages made from a code (R5.5.2; "Messages an app shows" in the shared agents/CLAUDE.md): the formatter,
which is agents' own at the pin, and AppKata's one table of codes to templates (src/appkata_core/wording.py).

The words of a Trust's address and of a link were two tables, one in the module of each (`gitsig.ADDRESS_FAULTS`,
`desktop.LINK_FAULTS`), each joined to its label by an f-string where it was told. The rule (agents#49) has one
table for every message's words, made into text by one formatter, and call sites that name a code and its values
and never build words. What a second table and a call site's own f-string let slip, and what is held here for
every code there is: words written where they are said, which a translation or a change of the words then
misses; a code with no words, or words no code says; and a copy of the formatter that is no longer agents'."""

import glob
import json
import os
import re

import pytest

import written
from appkata_core import applog, catalog, desktop, gitsig, messages, sandbox, windows, wording

# (every file here is read as written, tests/written.py: in a mutation run the copy's file of a module is mutmut's)
HERE = os.path.normpath(written.root())


def _read(*parts, mode="r"):
    with open(os.path.join(HERE, *parts), mode, **({} if "b" in mode else {"encoding": "utf-8"})) as f:
        return f.read()


# ---------------------------------------------------------------- the formatter is agents', as it is at the pin
def test_the_formatter_is_agents_own_at_the_pin_byte_for_byte():
    # A build carries no submodule, so the formatter is a copy in AppKata's source, and a copy drifts: a fix made
    # here that agents never gets, or a pin that moves and leaves the copy behind. Byte for byte, so either fails.
    ours, theirs = _read("src", "appkata_core", "messages.py", mode="rb"), _read("agents", "messages", "messages.py", mode="rb")
    assert len(theirs) > 10000 and b"class Messages:" in theirs       # (the submodule is there, and is what it was)
    assert ours == theirs, "src/appkata_core/messages.py is a copy of agents/messages/messages.py: copy it again, never edit it"
    # ...and the table is in a file of AppKata's own, which the copy knows nothing of
    assert b"appkata" not in ours.lower() and "from .messages import Messages" in _read("src", "appkata_core", "wording.py")


# What agents' own test gives the cases (agents/messages/test_messages.py, whose "about" in cases.json says what
# each makes): its three types, and a number JSON can't write. A case that is refused gives the refusal's words
# (agents#52; it was `true`): what the message starts with, after the code and ": " a table puts first, with a "
# read as a '.
_TYPES = {"money": lambda value, style: f"${value}" if style is None else f"{value} USD" if style == "code" else f"{value} ({style})",
          "date": lambda value, style: f"{value[5:7]}/{value[8:10]}/{value[:4]}",
          "bad": lambda value, style: 5}


def _cases():
    data = json.loads(_read("agents", "messages", "cases.json"))
    numbers = []
    for row in data["numbers"]:
        case = {"template": "{n, number, %s}" % row["style"] if "style" in row else "{n, number}", "values": {"n": row["number"]}}
        numbers.append({**case, "error": row["error"]} if "error" in row
                       else {**case, "text": row["text"], "parts": [{"value": "n", "text": row["text"], "type": "number"}]})
    return data["cases"] + numbers


def test_the_copy_makes_every_case_agents_holds_its_formatter_to_on_the_python_appkata_runs():
    # The copy is the same bytes, and agents' CI runs them on its Python: the Python a release carries is AppKata's
    # (packaging/versions.env), and the cases are run here on whichever this run has.
    cases = _cases()
    assert len(cases) > 300 and sum(1 for c in cases if "error" in c) > 100
    for case in cases:
        given = {"tags": case.get("tags", ()), "types": {name: _TYPES[name] for name in case.get("types", ())}}
        values = {name: float(v["special"]) if isinstance(v, dict) and list(v) == ["special"] else v for name, v in case["values"].items()}
        if "error" in case:
            assert isinstance(case["error"], str) and case["error"], case["template"]
            for make in (lambda: messages.Messages({"case": case["template"]}, **given).format("case", values),
                         lambda: messages.Messages({"case": case["template"]}, **given).format_parts("case", values)):
                with pytest.raises(messages.MessageError) as refused:
                    make()
                assert str(refused.value).replace('"', "'").startswith("case: " + case["error"]), (case["template"], str(refused.value))
        else:
            table = messages.Messages({"case": case["template"]}, **given)
            assert table.format("case", values) == case["text"], case["template"]
            assert table.format_parts("case", values) == case["parts"], case["template"]


# ---------------------------------------------------------------- the one table
def _constants(module, prefix):
    return {name: value for name, value in vars(module).items() if isinstance(value, str) and name.isupper() and value.startswith(prefix)}


def test_every_code_has_its_words_in_the_one_table_and_the_table_holds_nothing_no_code_says():
    table = wording.TABLE
    labels = {wording.ADDRESS: "Address", wording.TRUST_ADDRESS: "Trust address", wording.LINK_ADDRESS: "Link address"}
    said = {**_constants(gitsig, "address-"), **_constants(desktop, "link-")}
    assert len(said) == len(set(said.values())) == 34 and len(_constants(gitsig, "address-")) == 26
    # (a line of the App log, which is no fault of a value: its words alone, with the level it names, R14.6)
    lines = _constants(applog, "app-log-")
    assert lines == {"LEVEL_SAID": "app-log-level"} and wording.MESSAGES.names("app-log-level") == {"level"}
    # (the warnings of the install dialog's Install for row, R15.7.2: no fault of a value either, each its own sentence,
    # a Trust's with the Trust's name as its one value)
    warns = _constants(windows, "installer-")
    assert len(warns) == len(set(warns.values())) == 6
    for code in warns.values():
        assert wording.MESSAGES.names(code) == ({"trust"} if code.startswith("installer-trust-") else set()), code
    assert wording.say(windows.TRUST_SAYS_NOT_ME, trust="<b>Desk</b> {x}") == "<b>Desk</b> {x} says this installer doesn't install only for you"
    assert len({wording.say(code, trust="Desk") for code in warns.values()}) == 6
    # (what is said where the run-time is still older than an app needs after its install, R15.18.3: the apps, and
    # whether they are more than one)
    runtime = _constants(windows, "msvcrt-")
    assert len(runtime) == 2 and all(wording.MESSAGES.names(code) == {"apps", "many"} for code in runtime.values())
    assert wording.say(windows.MSVCRT_NO_NEWER, apps="{Tool} <b>", many="no") == "Visual C++ run-time still older than {Tool} <b> needs: Microsoft's download has no newer one"
    assert wording.say(windows.MSVCRT_NOT_REPLACED, apps="Tool and Other", many="yes") == (
        "Visual C++ run-time still older than Tool and Other need: its install didn't replace the DLL Windows loads "
        "(repair Microsoft Visual C++ Redistributable in Windows' installed apps)")
    picks = _constants(catalog, "pick-")
    assert picks == {"PICK_FAILED": "pick-failed"} and wording.MESSAGES.names("pick-failed") == {"trust", "cause"}
    assert wording.say(catalog.PICK_FAILED, trust="<b>Desk</b>", cause="no download for Linux x86_64 in 1.0") == (
        "Settings recommended by <b>Desk</b> not shown: no download for Linux x86_64 in 1.0 (pick it again)")
    # (the install dialog's questions about the sandbox and their answers, R4.9.2: a question is `question.<subject>`,
    # and its answers are codes of one small set; each names the Trusts it speaks of)
    asked, answers = _constants(sandbox, "question."), _constants(sandbox, "answer.")
    assert {code: wording.MESSAGES.names(code) for code in asked.values()} == {
        "question.sandbox-replace": {"trust", "settings"}, "question.sandbox-less-strict-than-one": {"trust", "other"},
        "question.sandbox-less-strict-than-several": {"trust", "others"},
        # (Q3-8, B: the lines of a question's difference and the settings it names are from codes too)
        "question.sandbox-line-level": {"level", "before"}, "question.sandbox-line-without": {"things"}, "question.sandbox-line-with": {"things"},
        "question.sandbox-settings": {"template"}, "question.sandbox-settings-without": {"template", "removed"},
        "question.sandbox-settings-with": {"template", "added"}, "question.sandbox-settings-without-with": {"template", "removed", "added"}}
    wide = sandbox.apply_overrides(sandbox.resolve_template("standard"), {"folders": sandbox.parse_folders("+~/Notes")})
    tight = sandbox.apply_overrides(sandbox.resolve_template("standard"), {"folders": sandbox.parse_folders("+~/Notes:ro"), "network": False})
    assert sandbox.stricter_lines(sandbox.resolve_template("standard"), sandbox.resolve_template("strict"))[0] \
        == wording.say(sandbox.LINE_LEVEL, level="Strict", before="Standard") == "Strict instead of Standard"
    assert sandbox.stricter_lines(wide, tight) == [wording.say(sandbox.LINE_WITHOUT, things="the network"),
                                                   wording.say(sandbox.LINE_WITH, things="~/Notes (read-only)")] == ["Without the network", "With ~/Notes (read-only)"]
    assert wording.say(sandbox.LINE_WITH, things="~/{Notes} <b> (read-only)") == "With ~/{Notes} <b> (read-only)"
    assert sandbox.describe("standard", sandbox.resolve_template("standard")) == wording.say(sandbox.SETTINGS, template="Standard") == "Standard"
    assert sandbox.describe("standard", wide) == wording.say(sandbox.SETTINGS_WITH, template="Standard", added="~/Notes (read-write)")
    gone = sandbox.apply_overrides(sandbox.resolve_template("standard"), {"network": False})
    assert sandbox.describe("standard", gone) == wording.say(sandbox.SETTINGS_WITHOUT, template="Standard", removed="the network") == "Standard, without the network"
    both = sandbox.apply_overrides(gone, {"folders": sandbox.parse_folders("+~/Notes")})
    assert sandbox.describe("standard", both) == "Standard, without the network, with ~/Notes (read-write)" \
        == wording.say(sandbox.SETTINGS_WITHOUT_WITH, template="Standard", removed="the network", added="~/Notes (read-write)")
    assert sandbox.describe("off", sandbox.grants_from_config({"template": "off"})) == sandbox.TEMPLATE_LABELS["off"]
    # (no word of a line or of the settings is written where they are made: the two functions name codes alone)
    import inspect
    for made in (sandbox.stricter_lines, sandbox.describe):
        code = inspect.getsource(made).split('"""')[2]
        assert not re.findall(r"""f?["'][^"']*[A-Za-z]{3,}[^"']*["']""", code.replace('"level"', "").replace('"off"', "")), made.__name__
    assert {code: wording.MESSAGES.names(code) for code in answers.values()} == {
        "answer.yes": set(), "answer.no": set(), "answer.use-trust": {"trust"}, "answer.use-stricter": set()}
    assert wording.say(sandbox.ASK_REPLACE, trust="<b>Desk</b>", settings="Standard, without the network") == (
        "Replace the sandbox settings? <b>Desk</b> suggests Standard, without the network")
    assert wording.say(sandbox.ASK_LESS_STRICT_THAN_ONE, trust="Desk", other="Careful") == (
        "Desk's sandbox settings are not as strict as Careful's. The difference:")
    assert wording.say(sandbox.ASK_LESS_STRICT_THAN_SEVERAL, trust="Desk", others="Amy and Bob") == (
        "Desk's sandbox settings are not as strict as those of Amy and Bob together. The difference:")
    assert [wording.say(sandbox.YES), wording.say(sandbox.NO), wording.say(sandbox.USE_TRUST, trust="Desk"), wording.say(sandbox.USE_STRICTER)] == [
        "Yes", "No", "Use Desk", "Use stricter settings"]
    # each code a module names has its template, and the table has no other but the labels
    assert sorted(table) == sorted([*said.values(), *labels, *lines.values(), *warns.values(), *runtime.values(), *asked.values(),
                                    *answers.values(), *picks.values()]) and wording.MESSAGES.codes() == sorted(table)
    assert all(re.fullmatch(r"(address|link|label|app-log|installer|msvcrt|pick)(-[a-z]+)+|(question|answer)\.[a-z]+(-[a-z]+)*", code) for code in table)
    # a label is its words alone, and a fault's text is its label, given as a value, and then the fault's own words
    for code, words in labels.items():
        assert wording.MESSAGES.names(code) == set() and wording.say(code) == words == table[code]
    for code in said.values():
        assert wording.MESSAGES.names(code) == {"label"} and table[code].startswith("{label} "), code
        assert "{" not in table[code][1:].replace("'{'", "") and wording.say(code, label="X").startswith("X "), code
    assert len({wording.say(code, label="X") for code in said.values() if code.startswith("address-")}) == 26       # no two faults share words
    assert len({wording.say(code, label="X") for code in said.values() if code.startswith("link-")}) == 8
    # the order a value's faults are told in is the table's
    assert wording.codes("address-")[:2] == ("address-required", "address-no-form") and wording.codes("link-")[0] == "link-required"
    assert wording.codes("address-") + wording.codes("link-") + wording.codes("installer-") + wording.codes("msvcrt-") + wording.codes("question.") + wording.codes("answer.") + wording.codes("pick-") + wording.codes("label-") == tuple(c for c in table if c not in labels and c not in lines.values()) + tuple(labels)
    # each fault a line, after its label by its code, and never only the first
    assert wording.faults(wording.TRUST_ADDRESS, ["address-required"]) == "Trust address is required"
    assert wording.faults(wording.ADDRESS, ["address-space", "address-query"]) == 'Address must have no space\nAddress must have no "?"'
    assert wording.faults(wording.LINK_ADDRESS, []) == ""
    # a code the table doesn't have, and a value a template needs and isn't given, are errors, never a blank
    for wrong in (lambda: wording.say("address-nope", label="X"), lambda: wording.say("address-required"),
                  lambda: wording.faults("label-nope", ["address-required"])):
        with pytest.raises(messages.MessageError):
            wrong()


def test_a_templates_own_marks_are_shown_bare_and_a_value_is_text_whatever_is_in_it():
    # the one template with a <, a { and a }: written in quotes in the table, as the formatter reads them, and shown as they are
    assert wording.TABLE["link-not-in-a-url"].count("'") == 6
    assert wording.faults(wording.LINK_ADDRESS, ["link-not-in-a-url", "link-quote"]) == (
        'Link address must have no "<", ">", "\\", "^", "`", "{", "|" or "}"\n' "Link address must have no '\"'")
    # ...and a value is never read as a template or as markup: it comes out as its characters
    assert wording.say("address-required", label="<b>{x}</b> '{'") == "<b>{x}</b> '{' is required"


def test_no_words_of_a_message_in_the_table_are_written_anywhere_else_in_the_code():
    # The class: words written where they are said. Every text the table makes, for each label it can have, and each
    # fault's own words of three words or more, is in no other file of the code, Python or QML: a call site names
    # the code. (Two words, "is required", are any message's; with their label they are this table's.)
    texts = set()
    for code in (*wording.codes("address-"), *wording.codes("link-")):
        own = wording.say(code, label="\0")[2:]
        texts.update(f"{label} {own}" for label in ("Address", "Trust address", "Link address"))
        if len(own.split()) >= 3:
            texts.add(own)
    assert len(texts) > 120
    paths = sorted(glob.glob(os.path.join(HERE, "src", "appkata*", "**", "*.py"), recursive=True)
                   + glob.glob(os.path.join(HERE, "src", "appkata", "qml", "*.qml")))
    assert len(paths) > 60 and any(p.endswith("gitsig.py") for p in paths) and any(p.endswith("AddTrustDialog.qml") for p in paths)
    found = []
    for path in paths:
        rel = os.path.relpath(path, HERE).replace(os.sep, "/")
        if rel == "src/appkata_core/wording.py":
            continue
        source = _read(rel)
        found += [f"{rel}: {text}" for text in sorted(texts) if text in source]
    assert found == []
    # (the check sees one: the table's own file holds them, a template's quotes apart)
    own = _read("src", "appkata_core", "wording.py")
    assert sum(1 for text in texts if text in own) >= 20
