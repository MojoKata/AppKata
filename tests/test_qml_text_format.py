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
                                                 {"card.c.recommendedBy", "card.c.channel", "card.c.updater", "card.c.state", "Theme.warn", "x"}),
    ("InstallDialog.qml", "<font color='\" + Theme.muted + \"'>— "): ("an update choice's name in bold and its note dimmed", {"Theme.muted"}),
    ("InstallDialog.qml", "<b>Command</b>"): ("the command's name in the monospace font", set()),
    ("InstallDialog.qml", "Pick its folder…</a>"): ("a link that opens the sandbox dialog", {"root.sbxTplEntry"}),
    ("ReviewDialog.qml", "<b>Include what I have installed</b>"): ("the window's own words, two weights", {"Theme.faint"}),
    ("ReviewDialog.qml", "<b>Include my sandbox</b>"): ("the window's own words, two weights", {"Theme.faint"}),
}
# Markdown is drawn by MarkdownText alone, and what it is given is reduced first by the backend (no image, no
# HTML: backend._plain_readme, backend.plain_review): tests/test_backend.py holds that for each.
MARKDOWN = {
    ("MarkdownText.qml", ""): "the component itself: its users give it the text",
    ("AppDetail.qml", "modelData.section"): "a review's text, reduced by backend.detail",
    ("AppDetail.qml", 'modelData.text || ""'): "an earlier review's text, reduced by backend.detail",
    ("AppDetail.qml", 'root.d.notes || ""'): "the release notes, reduced by backend.detail",
    ("AppDetail.qml", 'root.d.readme || root.d.summary || ""'): "the README, reduced by backend.detail; a summary is drawn as plain text",
    ("ReviewDialog.qml", "backend.reviewShown(editorArea.text)"): "the preview of the user's own review, reduced as a follower's view of it is",
}
# The files whose items are not yet held: each goes as its commit names the format on its items.
PENDING = ("AppDetail.qml", "AppsView.qml", "CatalogView.qml", "ConfirmDialog.qml", "HeaderBar.qml", "Main.qml",      # P2-22
           "AddSourceDialog.qml", "AuditView.qml", "InstallDialog.qml", "TrustPanel.qml",                              # P2-24, P2-25, P2-31
           "SandboxDialog.qml",                                                                                       # P2-26
           "ExploreDialog.qml",                                                                                       # P2-32
           "ReviewDialog.qml",                                                                                        # P2-23
           "LaunchCommandDialog.qml", "RemoveSourceDialog.qml", "SelfInstallDialog.qml", "SettingsDialog.qml",
           "SourceSettingsDialog.qml", "SourcesView.qml")                                                             # the rest of the tree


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
    found = [i for i in everything if i.file not in PENDING]
    unheld = []
    for item in qmltext.unformatted(found):
        styled, markdown = _listed(item, STYLED), _listed(item, MARKDOWN)
        if item.kind == "MarkdownText" or item.file == "MarkdownText.qml":
            if len(markdown) != 1:
                unheld.append(f"{item}: Markdown from a source this test doesn't list: {item.text}")
        elif len(styled) == 1 and item.bindings.get("textFormat") == "Text.StyledText":
            extra = _names_outside_as_text(item.text) - STYLED[styled[0]][1]
            if extra:
                unheld.append(f"{item}: shows {sorted(extra)} in a line of markup without Theme.asText")
        else:
            unheld.append(f"{item}: shows `{(item.text or item.bindings.get('ToolTip.text') or item.bindings.get('placeholderText') or '')[:80]}`"
                          " in a format Qt reads for markup (name Text.PlainText, or use Tip for a tooltip)")
    assert unheld == [], "\n".join(unheld)
    # every entry of the lists is an item of the tree, once: no entry outlives its item
    for table in (STYLED, MARKDOWN):
        for key in table:
            if key[0] in PENDING:
                continue
            hits = [i for i in everything if i.file == key[0] and i.kind in qmltext.TEXT_TYPES and not i.plain and not qmltext.is_literal(i.text)
                    and key[1] in (i.text or "")]
            assert len(hits) == 1, (key, hits)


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
