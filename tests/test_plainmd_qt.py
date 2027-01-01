"""The reduction of Markdown (src/appkata/plainmd.py) held to Qt's own reading of what comes out, and the wall's
reader that the window asks before it draws a text (src/appkata/wall.py; R5.2.2, R5.2.3).

How P4-1 and P4-2 slipped past (#1107's review, P4-4): tests/test_plainmd.py's `opens` is the module's own model
of what Qt reads, its pattern and its backslash rule again, so a place where the model is wrong passed it. Qt's
reader (md4c, with URL autolinks on) honors no backslash right after `http://`, `https://` or `ftp://`, and
an "escaped" tag or image there was read, and fetched. The class is a rule tested against a copy of itself. So
the oracle here is the reader: Qt's document of a text equals the one made with HTML off, holds no image in
any format, and asked for nothing while it was read. It is written here apart from the wall's own `reads`, and
the two are held to agree."""

import os
import random

import pytest

pytest.importorskip("PySide6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QGuiApplication, QTextDocument, QTextFormat      # noqa: E402

from appkata import plainmd, wall                                            # noqa: E402
from test_plainmd import AT, FETCHING, PIECES, REMOVABLE, held              # noqa: E402

NO_HTML = QTextDocument.MarkdownFeature.MarkdownDialectGitHub | QTextDocument.MarkdownFeature.MarkdownNoHTML


@pytest.fixture(autouse=True, scope="module")
def application():
    yield QGuiApplication.instance() or QGuiApplication([])


def qt_reads(text: str) -> list:
    """What Qt reads in `text` that the window must not draw: HTML (the document differs from the one read with
    HTML off), an image (a fragment's format, or a background image on a block or a frame), a resource asked
    for while reading."""
    asked = []

    class Doc(QTextDocument):
        def loadResource(self, kind, name):
            asked.append(name.toString())

    doc, plain = Doc(), Doc()
    doc.setMarkdown(text)
    plain.setMarkdown(text, NO_HTML)
    found = ["html"] if doc.toHtml() != plain.toHtml() else []
    block = doc.begin()
    while block.isValid():
        if block.blockFormat().hasProperty(QTextFormat.Property.BackgroundImageUrl):
            found.append("a block's background")
        at = block.begin()
        while not at.atEnd():
            form = at.fragment().charFormat()
            if form.isImageFormat() or form.hasProperty(QTextFormat.Property.BackgroundImageUrl):
                found.append("image")
            at += 1
        block = block.next()
    frames = [doc.rootFrame()]
    while frames:
        frame = frames.pop()
        frames.extend(frame.childFrames())
        if frame.frameFormat().hasProperty(QTextFormat.Property.BackgroundImageUrl):
            found.append("a frame's background")
    return found + (["asked " + a for a in asked])


def read_as_words(text: str) -> str:
    """`text` reduced, after holding it to the module's rules (test_plainmd.held), to Qt's reading, and to the
    wall's: the wall draws it as it is."""
    out = held(text)
    assert qt_reads(out) == [], (text, out)
    assert wall.reads(out) == [] and wall.shown(text) == out, (text, out, wall.reads(out))
    return out


def test_the_oracle_reads_each_fetching_form_as_the_file_wrote_it_as_html_or_an_image():
    """The oracle's own test: unreduced, every form this file holds the reduction by is read by Qt as HTML or
    an image (but the three that are only words to it as they stand: entities, a tag with no end, and an image
    inside an image's label), and the
    wall's reader says so too. So a form that passes reduced passes because of the reduction."""
    words_to_qt = {"entity", "end", "image_split"}
    for name, form in FETCHING.items():
        assert bool(qt_reads(form)) == (name not in words_to_qt), (name, qt_reads(form))
        assert bool(wall.reads(form)) == (name not in words_to_qt), (name, wall.reads(form))
    # what the wall's reader must tell, each alone: an image, HTML that fetches nothing, a style sheet's link
    assert wall.reads(f"![x]({AT})") == ["image"] and "html" in wall.reads('<span style="font-size:60px">big</span>')
    assert "html" in wall.reads('<link rel="stylesheet" type="text/css" href="file:///etc/hostname">\n\nwords')
    assert wall.reads("# Title\n\nWords, `code`, a [link](https://example.org), <https://example.org> and **bold**.\n\n    code\n") == []


@pytest.mark.parametrize("name", sorted(FETCHING))
def test_qt_reads_no_html_and_no_image_in_what_is_left_of_a_fetching_form_with_anything_removable_in_it(name):
    """P4-1, P4-2: `see http://\\<x style="background-image: url(…)">` came out of the reduction as it went in,
    "escaped", and Qt read the tag and fetched its image; `http://\\![x](url)` was an image. Each form that
    fetches, alone and with each removable piece (a URL's scheme with and without backslashes among them) at
    every place in it: Qt reads what comes out as words."""
    form = FETCHING[name]
    read_as_words(form)
    for piece in REMOVABLE:
        for at in range(len(form) + 1):
            read_as_words(form[:at] + piece + form[at:])


@pytest.mark.parametrize("seed", range(20))
def test_qt_reads_generated_text_reduced_as_words(seed):
    """The property, by Qt's reading: for text made of Markdown's and HTML's pieces, URL schemes, backslashes and
    the forms that fetch in any order, what comes out of the reduction is words to Qt, and the wall draws it
    unchanged. (Over 30,000 such texts pass 4's probe found 4,245 that the earlier guard left read as HTML or
    an image; a share of these are read so unreduced, which the calibration below holds.)"""
    rng = random.Random(4100 + seed)
    texts = ["".join(rng.choice(PIECES) for _ in range(rng.randrange(1, 40))) for _ in range(150)]
    for text in texts:
        read_as_words(text)
    assert sum(1 for text in texts if qt_reads(text)) > 50, "the generated texts read as HTML or an image to Qt were too few to test anything"


@pytest.mark.parametrize("text", [
    "1. Step one\n\n    ![screenshot](https://h.example/x.png)",
    "- item\n\n    para <b>bold</b> and ![i](https://h.example/u.png)",
    "a `span\n# Heading <img src=https://h.example/p.png>\nmore` end",
    ">     if a<b && <b>c</b> then ![x](https://h.example/y.png)",
    "```\ncode <b>\n    ```\n<img src=https://h.example/p.png>\n![x](https://h.example/y.png)",
    "> ```\n> code\n```\n<div style=\"background-image: url(https://h.example/p.png)\">x</div>",
], ids=["a list item's paragraph", "a bullet's paragraph", "a span across a heading", "a quote's indented block", "a fence closed by an indented line",
        "a fence closed outside its quote"])
def test_where_the_reduction_and_qt_differ_on_what_is_code_qt_still_reads_only_words(text):
    """P4-5: the reduction tracks no list and no quote, so it and Qt's reader differ on what is code in these
    shapes, each way. R5.2.2 says so; what must hold of them is that Qt reads no image and no HTML in what
    comes out, and that the result is a fixed point."""
    read_as_words(text)
    import reqdocs
    assert ("code is drawn character for character where AppKata's reading and Markdown's agree on what is code (they differ inside a list item "
            "and a quote, where a tag may then show as its characters or be left out of code)") in " ".join(reqdocs.item("R5.2.2").split())


def test_the_wall_draws_as_plain_words_a_text_qt_still_reads_html_or_an_image_in(monkeypatch, caplog):
    """The wall doesn't rest on the reduction: with a reduction that lets everything through, a text Qt reads an
    image or HTML in is drawn as its plain words, in which Qt reads neither, and the log says why; a text of
    words is drawn as it is."""
    monkeypatch.setattr(plainmd, "reduce", lambda md: md)
    wall.shown.cache_clear()
    try:
        for name, form in FETCHING.items():
            out = wall.shown(form)
            assert qt_reads(out) == [] and wall.reads(out) == [], (name, out)
            if qt_reads(form):
                assert out == plainmd.as_words(form) and out != form, (name, out)
        assert "Qt reads" in caplog.text and "after the reduction" in caplog.text
        assert wall.shown("Plain *words* and `code`.") == "Plain *words* and `code`."
        # and where Qt reads one in the plain words too (none is known), nothing is drawn
        monkeypatch.setattr(plainmd, "as_words", lambda text: text)
        wall.shown.cache_clear()
        assert wall.shown(f"![x]({AT})") == ""
    finally:
        wall.shown.cache_clear()
