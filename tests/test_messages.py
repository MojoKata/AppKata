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
from appkata_core import applog, catalog, channels, desktop, gitsig, install, messages, review, sandbox, sync, windows, wording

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
    # (...and the note under that row, one for each case the row can be in, CR1 #1127: `note.<subject>`, and of an
    # installer that decides its scope itself never that no administrator rights are needed)
    notes = _constants(windows, "note.")
    assert {code: wording.MESSAGES.names(code) for code in notes.values()} == {
        "note.install-for-me": {"asked"}, "note.install-for-everyone": {"portable"}, "note.install-for-installer-me": set(),
        "note.install-for-installer-everyone": set(), "note.install-for-installer-decides": set()}
    assert windows.install_for_notes() == {
        "me": "Only you can use it. No administrator rights are needed.",
        "me-asked": "Only you can use it. No administrator rights are needed. An installer that installs only for everyone still asks for them.",
        "everyone": "Every account on this computer can use it. Windows asks for administrator rights once, for the Start-menu shortcut.",
        "everyone-asked": "Every account on this computer can use it. Windows asks for administrator rights when it installs.",
        "installer-me": "Installed for you alone by its installer", "installer-everyone": "Installed for everyone by its installer",
        "installer-decides": "The installer decides who can use it; it may ask for administrator rights"}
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
    # (the settings a line names are from codes, Q3-8, B; the install dialog's two questions about the sandbox, and
    # their answers, went with the Sandbox settings dialog that took their place: the owner's walk thru of Jan 1, item 5)
    asked, answers = _constants(sandbox, "question."), _constants(sandbox, "answer.")
    assert {code: wording.MESSAGES.names(code) for code in asked.values()} == {
        "question.sandbox-settings": {"template"}, "question.sandbox-settings-without": {"template", "removed"},
        "question.sandbox-settings-with": {"template", "added"}, "question.sandbox-settings-without-with": {"template", "removed", "added"}}
    assert answers == {} and not [code for code in wording.TABLE if code.startswith("answer.")]
    assert not [code for code in wording.TABLE if code.startswith(("question.sandbox-replace", "question.sandbox-less-strict"))]
    wide = sandbox.apply_overrides(sandbox.resolve_template("standard"), {"folders": sandbox.parse_folders("+~/Notes")})
    tight = sandbox.apply_overrides(sandbox.resolve_template("standard"), {"folders": sandbox.parse_folders("+~/Notes:ro"), "network": False})
    # (the Sandbox settings dialog's words are from codes: its cards' titles, which name a Trust, its "What changes"
    # panel and the panel's two groups, #1161; and so are the chips that say a media player's name)
    chooser = _constants(sandbox, "label.sandbox-")
    assert {code: wording.MESSAGES.names(code) for code in chooser.values()} == {
        "label.sandbox-current": set(), "label.sandbox-trust-recommends": {"trust"}, "label.sandbox-other-recommends-stricter": {"other"},
        "label.sandbox-others-recommend-stricter": set(), "label.sandbox-what-changes": set(),
        "label.sandbox-adds": set(), "label.sandbox-removes": set(), "label.sandbox-every-media-player-name": set(),
        "label.sandbox-media-player-name": {"name"}}
    assert [code for code in wording.TABLE if code.startswith("label.sandbox-")] == sorted(chooser.values(), key=list(wording.TABLE).index)
    assert [wording.say(sandbox.CARD_CURRENT), wording.say(sandbox.CARD_TRUST, trust="<b>Desk</b>"), wording.say(sandbox.CARD_OTHER_STRICTER, other="Careful"),
            wording.say(sandbox.CARD_OTHERS_STRICTER), wording.say(sandbox.WHAT_CHANGES)] == [
        "Your current settings", "<b>Desk</b> recommends", "Careful recommends stricter settings", "Other trusts recommend stricter settings", "What changes"]
    # (and what the card of a channel other Trusts link says of them, R4.9.2: one Trust's name, or how many)
    linked = _constants(channels, "label.channel-")
    assert {code: wording.MESSAGES.names(code) for code in linked.values()} == {
        "label.channel-recommended-by": {"trust"}, "label.channel-recommended-by-others": {"n"}}
    assert [wording.say(channels.RECOMMENDED_BY_OTHERS, n=n) for n in (1, 2, 12)] == [
        "Recommended by 1 other trust", "Recommended by 2 other trusts", "Recommended by 12 other trusts"]
    assert not [code for code in wording.TABLE if code.startswith("question.sandbox-line")] and not hasattr(sandbox, "stricter_lines")
    assert sandbox.difference_chips(tight, wide) == ([["~/Notes", "folder", "track"], ["Network", "globe", "track"]], [["~/Notes · read-only", "folder", "track"]])
    named = {**sandbox.resolve_template("media-player"), "mpris_name": "org.mpris.MediaPlayer2.vlc"}
    assert sandbox.difference_chips(sandbox.resolve_template("media-player"), named) \
        == ([[wording.say(sandbox.CHIP_PLAYER, name="org.mpris.MediaPlayer2.vlc"), "play", "track"]], [[wording.say(sandbox.CHIP_EVERY_PLAYER), "play", "track"]])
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
    for made in (sandbox.describe,):
        code = inspect.getsource(made).split('"""')[2]
        assert not re.findall(r"""f?["'][^"']*[A-Za-z]{3,}[^"']*["']""", code.replace('"level"', "").replace('"off"', "")), made.__name__
    # (why a Source didn't take its project's new URL, R2.10.1: an action's message, whole, with the address it names)
    # (and why Add trust added none, R7.6.2)
    moves = {**_constants(sync, "source-url-"), **_constants(sync, "trust-add-")}
    assert len(moves) == 5 and all(wording.MESSAGES.names(code) <= {"url"} for code in moves.values())
    assert [wording.say(code, url="https://github.com/acme/widget") for code in sorted(moves.values())] == [
        "Source URL not updated: the app at https://github.com/acme/widget is installed too (uninstall one of them)",
        "Source URL not updated: built in",
        "Source URL not updated: https://github.com/acme/widget is a Source already (remove this one)",
        "Trust not added: added already",
        "Trust not added: address not checked (press Check)"]
    # (that an app is taken by an uninstall or an install, which every action on it asks first: its name, then what runs)
    taken = _constants(wording, "app-taken-")
    assert taken == {"APP_UNINSTALLING": "app-taken-uninstalling", "APP_INSTALLING": "app-taken-installing"}
    assert all(wording.MESSAGES.names(code) == {"name"} for code in taken.values())
    # (what a move to the other of Just me and Everyone says where it left the app uninstalled, or its old copy in place, R15.4.1)
    scope_moves = _constants(install, "install-")
    assert wording.say(install.EARLIER_ALSO, cause="its link couldn't be removed", folder="C:\\bin\\widget.cmd") == (
        "its link couldn't be removed (delete C:\\bin\\widget.cmd)")           # (pass 5 of #1096's review, question 1: B)
    assert sorted(scope_moves.values()) == ["install-app-not-uninstalled", "install-earlier-copy-not-deleted", "install-earlier-copy-not-deleted-also",
                                            "install-earlier-copy-not-uninstalled", "install-moved-out",
                                            "install-moved-out-still-open", "install-not-recorded", "install-runtime-not-installed"]
    # (an install of the run-time or an uninstall ended by an error nothing expected: #1107's review, question Q4-2, A)
    assert wording.say(install.RUNTIME_NOT_INSTALLED, cause="Command 'powershell' timed out after 120 seconds") == (
        "Visual C++ run-time not installed: Command 'powershell' timed out after 120 seconds (the log has the details)")
    assert wording.say(install.NOT_UNINSTALLED, name="<b>Widget</b>", cause="[Errno 13] Permission denied: 'C:\\x'") == (
        "<b>Widget</b> not uninstalled: [Errno 13] Permission denied: 'C:\\x' (the log has the details)")
    assert wording.say(install.MOVED_OUT_STILL_OPEN, name="Widget") == (
        "Widget uninstalled: its new installer was still open after an hour (if it installs the app, uninstall that copy from Windows "
        "Settings → Apps, then install it again)")            # (pass 5 of #1096's review, question 3: B)
    assert wording.say(install.NOT_RECORDED, cause="database is locked") == (
        "installed, not recorded: database is locked (uninstall it from Windows Settings → Apps, then install it again)")      # (P4-5)
    assert [wording.say(install.MOVED_OUT, name="Widget", scope=scope) for scope in ("me", "everyone", "")] == [
        "Widget uninstalled: its install for you alone didn't run (install it again)",
        "Widget uninstalled: its install for everyone didn't run (install it again)",
        "Widget uninstalled: its install didn't run (install it again)"]       # (an installer that decides its scope itself: P4-6)
    assert wording.say(install.EARLIER_NOT_UNINSTALLED, cause="cancelled") == "Earlier copy not removed: cancelled (uninstall it from Windows Settings → Apps)"
    assert wording.say(install.EARLIER_NOT_DELETED, cause="in use", folder="C:\\Programs\\widget") == "Earlier copy not removed: in use (delete C:\\Programs\\widget)"
    # (that the user's own review didn't follow its Source to the new URL, R2.10.1: the cause, and the file to change it in)
    reviews = _constants(sync, "review-")
    assert reviews == {"REVIEW_NOT_MOVED": "review-not-moved", "REVIEW_AT_BOTH": "review-not-moved-at-both",
                       "REVIEW_MOVED_NOT_COMMITTED": "review-moved-not-committed", "REVIEW_MOVED_NOT_PUSHED": "review-moved-not-pushed",
                       "REVIEW_MOVED_UNSIGNED": "review-moved-not-pushed-unsigned",
                       "REVIEW_MOVED_IN_PROGRESS": "review-moved-not-committed-in-progress",
                       "REVIEW_MOVED_SIGNATURE_NOT_READ": "review-moved-not-pushed-signature-not-read"}
    assert wording.say(sync.REVIEW_MOVED_SIGNATURE_NOT_READ, commit="c0ffee1", cause="git log timed out", path="/home/jo/AppKata.md") == (
        "Review moved, not pushed: commit c0ffee1's signature not read: git log timed out (push /home/jo/AppKata.md's commit yourself)")     # (P4-11)
    assert wording.say(sync.REVIEW_MOVED_NOT_COMMITTED, cause="restart in progress", path="/home/jo/AppKata.md") == (
        "Review moved, not committed: restart in progress (commit /home/jo/AppKata.md yourself)")
    assert wording.say(sync.REVIEW_MOVED_NOT_PUSHED, cause="no route to host", path="/home/jo/AppKata.md") == (
        "Review moved, not pushed: no route to host (push /home/jo/AppKata.md's commit yourself)")
    assert wording.say(sync.REVIEW_MOVED_UNSIGNED, commit="c0ffee1") == (
        "Review moved, not pushed: commit c0ffee1 isn't signed (open the app's review for Amend with signing)")
    assert wording.MESSAGES.names("review-not-moved") == {"cause", "path"} and wording.MESSAGES.names("review-not-moved-at-both") == {"url", "old", "path"}
    assert wording.say(sync.REVIEW_AT_BOTH, url="https://github.com/acme/new", old="https://github.com/acme/old", path="/home/jo/AppKata.md") == (
        "Review not moved to the new URL: https://github.com/acme/new has one already (remove the one at https://github.com/acme/old in "
        "/home/jo/AppKata.md)")
    assert wording.say(sync.REVIEW_NOT_MOVED, cause="Permission denied", path="/home/jo/AppKata.md") == (
        "Review not moved to the new URL: Permission denied (change its Source in /home/jo/AppKata.md)")
    # (what a review's save, its commit or Amend with signing says, R8.5)
    saves = _constants(review, "review-")
    assert saves == {"NOT_SIGNED_NO_REPOSITORY": "review-commit-not-signed-no-repository", "NOT_SAVED_UNREADABLE": "review-not-saved-unreadable",
                     "NOT_SAVED": "review-not-saved", "NOT_COMMITTED_IN_PROGRESS": "review-not-committed-in-progress",
                     "NOT_SAVED_HEADING": "review-not-saved-heading", "NOT_SAVED_OWN_HEADING": "review-not-saved-own-heading"}
    assert wording.say(review.NOT_SAVED_HEADING, line=3) == (
        "Review not saved: line 3 is a first-level heading, which starts a section of its own (make it ## or lower)")      # (P5-30, question 9: A)
    assert wording.say(review.NOT_SAVED_OWN_HEADING, line=12) == (
        "Review not saved: line 12 is one of the app's own headings, which starts another part of its review (reword it)")
    assert wording.say(review.NOT_COMMITTED_IN_PROGRESS, what="a merge", repository="/home/jo/reviews") == (
        "Review not committed: a merge is in progress in /home/jo/reviews (finish it, then save again)")          # (P5-18, P5-19)
    assert wording.say(sync.REVIEW_MOVED_IN_PROGRESS, cause="a rebase is in progress in /home/jo/reviews", path="/home/jo/AppKata.md") == (
        "Review moved, not committed: a rebase is in progress in /home/jo/reviews (finish it, then commit /home/jo/AppKata.md yourself)")
    assert wording.say(review.NOT_SAVED_UNREADABLE, path="/home/jo/AppKata.md", cause="Permission denied") == (
        "Review not saved: /home/jo/AppKata.md can't be read (Permission denied)")
    assert wording.say(review.NOT_SAVED, cause="git isn't installed") == "Review not saved: git isn't installed"
    assert wording.say(review.NOT_SIGNED_NO_REPOSITORY, path="/home/jo/AppKata.md") == "Commit not signed: /home/jo/AppKata.md is in no git repository"
    scope_moves = {**scope_moves, **reviews, **saves}
    # each code a module names has its template, and the table has no other but the labels
    assert sorted(table) == sorted([*said.values(), *labels, *lines.values(), *warns.values(), *notes.values(), *runtime.values(), *asked.values(),
                                    *answers.values(), *chooser.values(), *linked.values(), *picks.values(), *moves.values(), *taken.values(),
                                    *scope_moves.values()]) and wording.MESSAGES.codes() == sorted(table)
    assert all(re.fullmatch(r"(address|link|label|app-log|installer|msvcrt|pick|app-taken|source-url|trust-add|install|review)(-[a-z]+)+"
                            r"|(question|answer|note|label)\.[a-z]+(-[a-z]+)*", code) for code in table)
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
    assert wording.codes("address-") + wording.codes("link-") + wording.codes("installer-") + wording.codes("note.") + wording.codes("msvcrt-") + wording.codes("question.") + wording.codes("answer.") + wording.codes("label.") + wording.codes("pick-") + wording.codes("label-") == tuple(c for c in table if c not in labels and c not in lines.values() and c not in moves.values() and c not in taken.values() and c not in scope_moves.values()) + tuple(labels)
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
