"""Words the window didn't write are drawn as text, never read as markup (R5.2.2).

How it slipped past: Qt's `Text` chooses its format by the words it is given (AutoText), so every item that
showed a Trust file's, a forge's or a key's words was one `<img>` from fetching any address its author chose,
and one tag from being styled by them. #1107's first review found it in Add trust's preview and the fix named
`Text.PlainText` on that dialog's items; its second found the same fault in rows, tiles, titles, tooltips, a
placeholder and Explore's results (P2-22 to P2-27, P2-31, P2-32). The class is a fact each item decides for
itself with a default that is wrong. So the rule is held over the whole tree: an item that shows anything but
words written in its file names `Text.PlainText`, the shared components among them (a caller can't forget
what the component decides), and the few that draw markup of the window's own are listed below, each with
the names it reads and a reason. What the items then do with such words, in a window, is held by
tests/test_backend.py's tests of the same name ("... as text and fetch nothing").
"""

import re

import qmltext

# The items that draw markup or Markdown, each named by its file and a piece of its `text`: why it isn't plain
# text, and the names its `text` reads outside `Theme.asText(...)`, which are conditions and the theme's colors,
# never words it shows. A name not listed fails the test, so a word added to such a line is passed through
# `Theme.asText` or listed here on purpose.
STYLED = {
    ("AddSourceDialog.qml", "Already listed by <b>"): ("the Trusts' names in bold", {"root.p", "root.p.listedBy"}),
    ("AuditView.qml", 'modelData.actor === "system"'): ("an audit row's subject in bold", {"modelData.actor"}),
    ("ExploreDialog.qml", "No project link found."): ("a link to enter the address, and the project's address in another color",
                                                   {"modelData.url", "Theme.muted"}),
    ("InstallDialog.qml", '"Recommended by "'): ("a card's notes, the warnings in the warning color",
                                                 {"card.c.recommendedBy", "card.c.linkedSays", "card.c.channel", "card.c.updater", "card.c.state", "card.c.via", "card.c.source", "Theme.warn", "x"}),
    ("InstallDialog.qml", "<font color='\" + Theme.muted + \"'>— "): ("an update choice's name in bold and its note dimmed", {"Theme.muted"}),
    ("InstallDialog.qml", "<b>Command</b>"): ("the command's name in the monospace font", set()),
    ("InstallDialog.qml", "Pick its folder…</a>"): ("a link that opens the sandbox dialog", {"root.sbxTplEntry"}),
    ("ReviewDialog.qml", "<b>Include what I have installed</b>"): ("the window's own words, two weights", {"Theme.faint"}),
    ("ReviewDialog.qml", "<b>Include my sandbox</b>"): ("the window's own words, two weights", {"Theme.faint"}),
}
# Markdown is drawn by MarkdownText alone, and the component decides what is drawn of it: its user gives it
# `markdown`, and its own `text` is what the window's wall gave of that (backend.markdownShown: reduced, then only
# what Qt's own reader reads no image and no HTML in; R5.2.3). A user that set `text` or a format itself would
# draw what it chose, so none does. tests/test_plainmd_qt.py holds the reduction and the wall's reader over
# generated text, and tests/test_backend.py that a window drawing hostile Markdown asks no host and no file.
MARKDOWN_ITSELF = {"text": "backend.markdownShown(markdown)", "textFormat": "Text.MarkdownText"}


def _listed(item, table):
    return [key for key in table if key[0] == item.file and key[1] in (item.text or "")]


def _names_outside_as_text(expression: str) -> set:
    """The names an expression reads that aren't inside a `Theme.asText(...)` call."""
    code = qmltext.masked(expression)
    while True:
        at = code.find("Theme.asText(")
        if at < 0:
            break
        depth, end = 0, at + len("Theme.asText")
        for end in range(end, len(code)):
            depth += {"(": 1, ")": -1}.get(code[end], 0)
            if depth == 0:
                break
        code = code[:at] + " " * (end + 1 - at) + code[end + 1:]
    code = re.sub(r"\.(filter|join|indexOf)\b", " ", code)                # (an array's own methods)
    return {n for n in re.findall(r"[A-Za-z_][\w.]*", code) if not n[0].isdigit()}


def test_every_item_that_shows_words_from_elsewhere_names_plain_text():
    everything = qmltext.tree()
    assert len([i for i in everything if i.kind in qmltext.TEXT_TYPES]) > 300, "the tree's Text items were not read"
    unheld = []
    for item in qmltext.unformatted(everything):
        styled = _listed(item, STYLED)
        if item.file == "MarkdownText.qml":
            if {k: item.bindings.get(k) for k in MARKDOWN_ITSELF} != MARKDOWN_ITSELF:
                unheld.append(f"{item}: the Markdown component draws something else than the wall's answer: {item.bindings}")
        elif item.kind == "MarkdownText":
            if "markdown" not in item.bindings or "text" in item.bindings or "textFormat" in item.bindings:
                unheld.append(f"{item}: a MarkdownText is given `markdown` alone, never `text` or a format: {item.bindings}")
        elif len(styled) == 1 and item.bindings.get("textFormat") == "Text.StyledText":
            extra = _names_outside_as_text(item.text) - STYLED[styled[0]][1]
            if extra:
                unheld.append(f"{item}: shows {sorted(extra)} in a line of markup without Theme.asText")
        else:
            unheld.append(f"{item}: shows `{(item.text or item.bindings.get('ToolTip.text') or item.bindings.get('placeholderText') or '')[:80]}`"
                          " in a format Qt reads for markup (name Text.PlainText, or use Tip for a tooltip)")
    assert unheld == [], "\n".join(unheld)
    # every entry of the list is an item of the tree, once: no entry outlives its item
    for key in STYLED:
        hits = [i for i in everything if i.file == key[0] and i.kind in qmltext.TEXT_TYPES and not i.plain and not qmltext.is_literal(i.text)
                and key[1] in (i.text or "")]
        assert len(hits) == 1, (key, hits)
    assert len([i for i in everything if i.kind == "MarkdownText"]) >= 5 and [i for i in everything if i.file == "MarkdownText.qml"]


def test_no_items_text_format_is_computed():
    """P4-33: App Detail's README item had `textFormat: root.d.readme ? Text.MarkdownText : Text.PlainText`. The
    text's binding ran first when `d` changed, so moving from an app with a README to one with only a summary
    laid the summary out as Markdown for a moment, and Qt fetched what it named. How it slipped past: this file's
    rule asked whether an item names plain text, and a format that is an expression is sometimes plain. The
    class is a format decided as the item runs, so every format in the tree is one written value."""
    computed = [f"{i}: textFormat: {i.bindings['textFormat']}" for i in qmltext.tree()
                if "textFormat" in i.bindings and not re.fullmatch(r"(Text|TextEdit)\.[A-Z]\w+", i.bindings["textFormat"])]
    assert computed == [], "\n".join(computed)


def test_every_image_the_window_reads_is_its_own_file_or_the_walls_answer():
    """R5.2.3: Qt reads whatever file an `Image` is given, a file server's on Windows too, and asks a host for
    any other address. So every `source` in the tree is a file of the window's own, written there, or what the
    wall gave for a path (backend.ownImage: a file under AppKata's own folders, or none)."""
    sources = [i for i in qmltext.tree() if "source" in i.bindings]
    assert len(sources) >= 6, sources
    unheld = [f"{i}: source: {i.bindings['source']}" for i in sources
              if not re.fullmatch(r'"assets/[\w.-]+"', i.bindings["source"]) and not re.fullmatch(r"backend\.ownImage\([^()]*\)", i.bindings["source"])]
    assert unheld == [], "\n".join(unheld)
    assert len([i for i in sources if i.bindings["source"].startswith("backend.ownImage(")]) == 2        # an app's icon, its hero image


def test_a_rich_text_editor_is_the_toasts_alone():
    """`TextEdit` and `TextArea` are plain unless they say otherwise; the one that says so is the toast's, which
    escapes its words itself (Toast.qml; its own tests hold that)."""
    rich = [repr(i) for i in qmltext.tree() if i.kind in ("TextEdit", "TextArea", "TextInput", "TextField") and "textFormat" in i.bindings and not i.plain]
    assert rich == ["Toast.qml:%d TextEdit" % next(i.line for i in qmltext.tree() if i.file == "Toast.qml" and i.kind == "TextEdit")]
    toast = next(i for i in qmltext.tree() if i.file == "Toast.qml" and i.kind == "TextEdit")
    assert toast.text.startswith('"<span style=\\"white-space: pre-wrap\\">" + root.plain(root.message) + "</span>"'), toast.text


def test_the_reader_of_the_tree_tells_an_item_that_shows_outside_words(tmp_path):
    """The harness's own test: what it must flag, and what it must leave."""
    (tmp_path / "Sample.qml").write_text('''import QtQuick
import QtQuick.Controls.Basic
Item {
    // Text { text: model.commented }
    Text { text: "Written here" }
    Text { text: model.name }
    Text { textFormat: Text.PlainText; text: model.name }        // (plain)
    Text { text: model.open ? "Open { it }"
                 : "Closed" }
    Text { textFormat: Text.StyledText; text: "<b>" + model.name + "</b>" }
    Text { id: bare }
    Text {
        textFormat: Text.PlainText
        text: "a" + model.b
    }
    Rectangle { ToolTip.visible: true; ToolTip.text: model.tip }
    Rectangle { ToolTip.visible: true; ToolTip.text: "Update" }
    CheckBox { text: model.label }
    CheckBox { text: model.label; contentItem: Text { textFormat: Text.PlainText; text: parent.text } }
    TextField { placeholderText: model.hint }
    TextField { placeholderText: "host" }
    Text { text: /["{]/.test(model.x) ? "a" : "b"; onLinkActivated: { const o = { text: model.y } } }
}
''', encoding="utf-8")
    found = qmltext.items(str(tmp_path / "Sample.qml"))
    assert [(i.line, i.kind) for i in qmltext.unformatted(found)] == [(6, "Text"), (8, "Text"), (10, "Text"), (11, "Text"), (16, "Rectangle"),
                                                                     (18, "CheckBox"), (20, "TextField"), (22, "Text")]
    by_line = {i.line: i for i in found}
    assert by_line[8].text == 'model.open ? "Open { it }"\n                 : "Closed"' and by_line[7].plain and by_line[12].plain
    assert by_line[22].text == '/["{]/.test(model.x) ? "a" : "b"'
    assert _names_outside_as_text('a.b ? "x <b>" + Theme.asText(c.d + (e || "f")) + "</b>" + Theme.warn : g') == {"a.b", "Theme.warn", "g"}
