"""Reading the window's QML for the items that draw words: what each shows and in which text format.

Qt's `Text` reads its words for markup unless its `textFormat` says otherwise (the default, AutoText, takes any
string that looks like HTML as rich text, and rich text fetches an `<img>` from any host). So an item that
shows words from outside the app, a Trust file's, a forge's, a key's, must name `Text.PlainText`. This module
finds every such item in `src/appkata/qml` without Qt: tests/test_qml_text_format.py holds the rule over it.
"""

import os
import re

QML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "appkata", "qml")

# The items that draw their `text` with a format Qt chooses by the words: `Text` itself, the window's own
# component made of it, and the Controls whose label is a `Text` (their `text`, or `placeholderText`).
TEXT_TYPES = ("Text", "MarkdownText")
LABELED_CONTROLS = ("Label", "CheckBox", "Switch", "Button", "RadioButton", "ToolTip", "MenuItem", "TabButton", "ToolButton", "GroupBox")
_OPERATOR_BEFORE_REGEX = "(,=:[!&|?{};+-*%<>~^\n"
_CONTINUES = ("+", "?", ":", ".", "&&", "||", ")", "]", ",")
_OPEN_END = ("+", "?", ":", "(", "[", ",", "&&", "||", "=")


def masked(source: str) -> str:
    """The source with every string's, comment's and regular expression's characters replaced by spaces (its
    quotes kept, its newlines too), so that braces, colons and names found in it are the code's own."""
    out, i, n = list(source), 0, len(source)
    last = "\n"                                 # the last character of code before this one, spaces apart
    while i < n:
        c = source[i]
        if c == "/" and source[i:i + 2] == "//":
            j = source.find("\n", i)
            j = n if j < 0 else j
            out[i:j] = " " * (j - i)
            i = j
            continue
        if c == "/" and source[i:i + 2] == "/*":
            j = source.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out[i:j] = [ch if ch == "\n" else " " for ch in source[i:j]]
            i = j
            continue
        if c in "\"'`" or (c == "/" and last in _OPERATOR_BEFORE_REGEX):
            j, inside = i + 1, False            # (inside: a regular expression's [...] class, where / is a character)
            while j < n and (source[j] != c or inside) and not (source[j] == "\n" and c != "`"):
                if source[j] == "\\":
                    j += 1
                elif c == "/" and source[j] in "[]":
                    inside = source[j] == "["
                j += 1
            out[i + 1:j] = [ch if ch == "\n" else " " for ch in source[i + 1:j]]
            i, last = j + 1, c
            continue
        if not c.isspace() or c == "\n":
            last = c
        i += 1
    return "".join(out)


def _close(code: str, at: int) -> int:
    """Where the brace opened at `at` closes."""
    depth = 0
    for i in range(at, len(code)):
        if code[i] == "{":
            depth += 1
        elif code[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    raise ValueError("a brace never closes")


def _value(source: str, code: str, at: int, end: int) -> str:
    """The expression a binding that starts at `at` gives its property: up to the `;`, the item's end, or the end of
    a line that the next line doesn't carry on."""
    depth, i = 0, at
    while i < end:
        c = code[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif c == ";" and depth == 0:
            break
        elif c == "\n" and depth == 0:
            before, after = code[at:i].rstrip(), code[i + 1:end].lstrip()
            if not before.endswith(_OPEN_END) and not after.startswith(_CONTINUES):
                break
        i += 1
    return source[at:at + len(code[at:i].rstrip())].strip()          # (without a comment at its end)


class Item:
    """One item of a file: its type, its line, and the values its own bindings give (not its children's)."""

    def __init__(self, file: str, kind: str, line: int, start: int, end: int, bindings: dict, source: str):
        self.file, self.kind, self.line, self.start, self.end, self.bindings, self.source = file, kind, line, start, end, bindings, source

    def __repr__(self):
        return f"{self.file}:{self.line} {self.kind}"

    @property
    def text(self):
        return self.bindings.get("text")

    @property
    def plain(self) -> bool:
        return self.bindings.get("textFormat") in ("Text.PlainText", "TextEdit.PlainText")


def is_literal(value) -> bool:
    """Whether a binding's value is one string written in the file, the app's own words."""
    return value is not None and re.fullmatch(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'', value) is not None


def items(path: str) -> list:
    """Every item of a QML file whose type starts with a capital, with its own bindings of `text`, `textFormat`,
    `placeholderText`, `contentItem`, `markdown`, `source` and the attached `ToolTip.text`."""
    with open(path, encoding="utf-8") as f:
        source = f.read()
    code, found = masked(source), []
    opens = [(m.start(), m.group(1), m.end() - 1) for m in re.finditer(r"(?<![\w.])([A-Z]\w*)\s*\{", code)]
    spans = [(at, kind, brace, _close(code, brace)) for at, kind, brace in opens]
    for at, kind, brace, close in spans:
        own = list(code[brace + 1:close])               # the item's own code: its children's replaced by spaces
        for other, _, b, c in spans:
            if brace < other and c < close:
                own[other - brace - 1:c - brace] = [ch if ch == "\n" else " " for ch in code[other:c + 1]]
        own = "".join(own)
        bindings, depth = {}, 0
        for m in re.finditer(r"[{}]|(?<![\w.])(ToolTip\.text|text|textFormat|placeholderText|contentItem|markdown|source)\s*:", own):
            if m.group(0) in "{}":
                depth += 1 if m.group(0) == "{" else -1
            elif depth == 0 and m.group(1) not in bindings:
                start = brace + 1 + m.end()
                bindings[m.group(1)] = _value(source, code, start, close)
        found.append(Item(os.path.basename(path), kind, source.count("\n", 0, at) + 1, at, close, bindings, source[at:close + 1]))
    return found


def tree() -> list:
    return [i for name in sorted(os.listdir(QML)) if name.endswith(".qml") for i in items(os.path.join(QML, name))]


def unformatted(found: list) -> list:
    """The items that may draw words from outside the app as markup: a `Text` that shows anything but one written
    string and doesn't name `Text.PlainText`; a Control whose label is such words and that gives no item of its
    own to draw it; an attached tooltip (Qt's own item draws it) of such words."""
    out = []
    for i in found:
        if i.kind in TEXT_TYPES and not i.plain and not is_literal(i.text):
            out.append(i)
        elif i.kind in LABELED_CONTROLS and "contentItem" not in i.bindings and i.text is not None and not is_literal(i.text):
            out.append(i)
        elif "placeholderText" in i.bindings and not is_literal(i.bindings["placeholderText"]) and i.kind != "Text":
            out.append(i)
        elif "ToolTip.text" in i.bindings and not is_literal(i.bindings["ToolTip.text"]):
            out.append(i)
    return out
