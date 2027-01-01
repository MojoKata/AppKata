"""The window's wall: nothing the window is handed makes Qt reach a host or read a file that isn't AppKata's own
(R5.2.3; CR1 #1116, #489, #490).

What Qt draws as rich text, and every `Image` source, is fetched by Qt itself, under none of AppKata's network
rules (R3.1.1). Twice a reduction of Markdown was undone by a place where its reading and Qt's differ
(#1107's review, P3-1, then P4-1 and P4-2), so the wall doesn't read Markdown at all. It has three parts, one
for each road Qt takes (measured on Qt 6.12.1: temp probes of #1107's round 4):

1. **The network.** A request for anything that is no local file (an image in rich text or Markdown, a style's
   `background-image`, an `Image` source) goes through the QML engine's network access manager, on the window's
   thread or on Qt's image thread. `put_up` gives the engine a factory whose managers refuse every request:
   the window asks no host for anything, its own files being read with no manager. A refused request is
   answered with an error and named in the log.
2. **Rich text's own files.** Qt reads a local file that rich text names (an `<img>`, a Markdown image, a
   style sheet's link: `file:///…`, a bare path, and on Windows a UNC path, which reaches a file server and
   offers it the account's credentials) itself, through no manager and no interceptor: nothing in Qt's
   interfaces stands in that road. So no text Qt reads such a name in is drawn: `shown` asks Qt's own reader
   (the one `Text` uses, by `QTextDocument.setMarkdown`) what it makes of a text, and gives the text back only
   where that is no image, no HTML and no resource asked for. Every item that draws outside words is plain
   text, or a `MarkdownText`, which draws only what `shown` gave (tests/test_qml_text_format.py holds that
   over the tree).
3. **An image's file.** An `Image` source that isn't written in the window's own files is `own_image`'s answer:
   the address of a file under AppKata's own folders, or none (the same test holds it over the tree).
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache

from PySide6.QtCore import QCoreApplication, QUrl
from PySide6.QtGui import QTextDocument, QTextFormat
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PySide6.QtQml import QQmlNetworkAccessManagerFactory

from . import plainmd

log = logging.getLogger("appkata.wall")
REFUSED = "refused:"        # no protocol Qt knows: a request for it ends at once with an error, and reaches nothing
_kept = []                  # the factories and their managers: Qt holds them by pointer alone, on its own threads


class _Refusing(QNetworkAccessManager):
    """A manager that sends nothing: every request is answered as one for a protocol Qt doesn't know."""

    def createRequest(self, operation, request, data=None):
        log.warning("The window asked for %s: refused (it reads only AppKata's own files)", request.url().toString()[:200])
        return super().createRequest(operation, QNetworkRequest(QUrl(REFUSED)), data)


class _Factory(QQmlNetworkAccessManagerFactory):
    """Qt asks for a manager on each of its threads that wants one (the window's, its image reader's)."""

    def create(self, parent):
        manager = _Refusing(parent)
        _kept.append(manager)
        return manager


def put_up(engine) -> None:
    """Every network request of `engine`'s QML is refused from here on. Before anything is loaded into it."""
    factory = _Factory()
    _kept.append(factory)
    engine.setNetworkAccessManagerFactory(factory)


class _Reading(QTextDocument):
    """Qt's reading of a text, with what it asks for while it reads (a style sheet's link) kept and not read."""

    def __init__(self):
        super().__init__()
        self.asked = []

    def loadResource(self, kind, name):
        self.asked.append(name.toString())
        return None


def reads(text: str) -> list:
    """What Qt's Markdown reader makes of `text` that the window doesn't draw, each named: "image" for an image
    or a background image in any format of the document, "asked" for a resource asked for while reading, and
    "html" where the document differs from the one the same reader makes with HTML off. [] for a text that is
    words and Markdown's plain forms to Qt."""
    found = []
    doc = _Reading()
    doc.setMarkdown(text)
    if any(f.isImageFormat() or f.hasProperty(QTextFormat.Property.BackgroundImageUrl) or f.hasProperty(QTextFormat.Property.ImageName)
           for f in doc.allFormats()):
        found.append("image")
    if doc.asked:
        found.append("asked")
    plain = _Reading()
    plain.setMarkdown(text, QTextDocument.MarkdownFeature.MarkdownDialectGitHub | QTextDocument.MarkdownFeature.MarkdownNoHTML)
    if plain.toHtml() != doc.toHtml():
        found.append("html")
    return found


@lru_cache(maxsize=256)
def shown(md: str) -> str:
    """`md` (Markdown AppKata didn't write) as the window draws it: reduced (plainmd.reduce), and then only what
    Qt's own reader reads no image, no HTML and no resource in. A reduced text Qt still reads one in (none is
    known: tests/test_plainmd_qt.py) is drawn as its plain words, and as nothing if Qt reads one in those.
    Kept for the texts last asked for. With no application there is no window to draw in, and no reader to ask."""
    text = plainmd.reduce(md or "")
    if QCoreApplication.instance() is None:
        return text
    for candidate in (text, plainmd.as_words(text)):
        why = reads(candidate)
        if not why:
            return candidate
        log.warning("A text isn't drawn as its Markdown: Qt reads %s in it after the reduction", " and ".join(why))
    return ""


def own_folders() -> tuple:
    """The folders whose files the window may draw as images: AppKata's data folder (the icons and hero images
    it keeps, R3.3) and its own package (its icon)."""
    from appkata_core.platform import data_dir
    return (data_dir(), os.path.dirname(os.path.abspath(__file__)))


def own_image(path: str, folders=None) -> str:
    """The address of the image file at `path` (a path, or a `file:` address) for an `Image` to read, where it
    is a file under one of AppKata's own folders; "" for anything else: another folder's file, an address of
    another kind, and on Windows a UNC path, which is refused by its form before anything is asked of it."""
    path = str(path or "")
    if path.lower().startswith("file:"):
        url = QUrl(path)
        path = "" if url.host() else url.toLocalFile()
    if not path or path.startswith(("\\\\", "//")) or not os.path.isabs(path):
        return ""
    at = os.path.normcase(os.path.abspath(path))
    if at.startswith(("\\\\", "//")):
        return ""
    for folder in (own_folders() if folders is None else folders):
        root = os.path.normcase(os.path.abspath(folder))
        if at.startswith(root.rstrip("\\/") + os.sep):
            return QUrl.fromLocalFile(at if os.name != "nt" else os.path.abspath(path)).toString()
    return ""
