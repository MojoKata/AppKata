"""Markdown that AppKata didn't write (a README, release notes, a review), reduced to what the window draws of
it: its words and Markdown's plain forms, with no image and no HTML, so nothing is fetched for it (R5.2.2,
R5.7.6, R3.4).

Qt's Markdown hands raw HTML to its HTML reader and loads an image as soon as the text is laid out, so a tag
with an address (an `<img>`, a `background` attribute, a style's `background-image`) and a Markdown image each
make the window ask a host its author chose. The reduction was a list of patterns, each deleted once, and a
deletion joined what lay around it into the next form (#1107's review, P3-1; #489, #490). So nothing here
rests on what was deleted, or on reading Markdown as Qt does. Two rules hold of the text that comes out,
whatever went in and however Qt reads it, and `guard` alone makes them so, on the whole text, last:

1. No `<` opens a tag. HTML starts only at a `<` followed by a letter, `/`, `!` or `?`. Every such `<` has a
   backslash before it (Markdown's own escape: the `<` is drawn as text), or, in what is read here as code,
   where a backslash would show, a word joiner after it (U+2060, no width, so the code reads the same and the
   letter no longer follows the `<`). An autolink (`<https://…>`, `<name@host>`) stays: its form is no tag's.
2. No `![` starts an image: the `!` is escaped, or in code the word joiner parts the two.

If Qt reads as text what is taken for code here, the `<` is still not followed by a tag's first character;
if it reads as code what is taken for text here, a backslash shows and nothing more. So where this reading
and Qt's differ, a character is drawn differently, and nothing is fetched.

Before the guard, what a reader of a README would not want drawn as text is dropped: comments, `<style>` and
`<script>` with what they hold, the tags of HTML's own elements (their words stay), images and badge links,
link reference definitions and reStructuredText's image lines. Code (a fenced or indented block, a span) is
kept character for character, and so is every `<…>` that is no HTML element: `<repo url>` is drawn as it is
written. `reduce` runs this until the text no longer changes, so what comes out is a fixed point: reducing it
again gives it back (tests/test_plainmd.py holds both rules and the fixed point over generated text).
"""

import re
from bisect import bisect_right
from functools import lru_cache

CAP = 60000             # characters of a text read, and the most of one drawn
ROUNDS = 6              # reductions before a text that keeps changing is drawn as plain words
WJ = "\u2060"           # WORD JOINER: no width, no line break

# HTML's elements, today's and the retired ones a README still uses: a tag of one of these is dropped, its words kept
ELEMENTS = frozenset("""a abbr acronym address area article aside audio b base bdi bdo big blockquote body br
button canvas caption center cite code col colgroup data datalist dd del details dfn dialog dir div dl dt em embed
fieldset figcaption figure font footer form frame frameset h1 h2 h3 h4 h5 h6 head header hgroup hr html i iframe
img input ins kbd label legend li link main map mark marquee menu meta meter nav nobr noscript object ol optgroup
option output p param picture pre progress q rp rt ruby s samp script section select slot small source span strike
strong style sub summary sup svg table tbody td template textarea tfoot th thead time title tr track tt u ul var
video wbr""".split())
HOLDS_NO_WORDS = ("style", "script")       # dropped with what is between the opening tag and the closing one (_CLOSES)

_LINE_ENDS = re.compile(r"\r\n?|[\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")
_FENCE = re.compile(r"[ \t>]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)*(`{3,}|~{3,})(.*)$")
_INDENTED = re.compile(r"(?: {4}|\t| {1,3}\t)[ \t]*\S")
_BLANK_LINE = re.compile(r"\n[ \t]*(?=\n)")
_DEFINITION = re.compile(r"(?m)^[ \t]*\[[^\]\n]{1,1000}\]:[ \t]*\S.*$")
_RST_IMAGE = re.compile(r"(?m)^\.\. (\|[^|\n]+\| )?image::.*$|^[ \t]+:(target|alt|width|height|align):.*$")
_SPECIAL = re.compile(r"[\\`<!\[]")
_TICKS = re.compile(r"`+")
_AUTOLINK = re.compile(r"<(?:[A-Za-z][A-Za-z0-9+.\-]{1,31}:[^\s<>\x00-\x1f\x7f]*|[A-Za-z0-9._+\-]+@[A-Za-z0-9][A-Za-z0-9.\-]*)>")
# a tag as Markdown reads one (CommonMark's raw HTML): a name, attributes each with or without a value, never
# across a blank line; `<b && c>` is none. Matched within TAG_SPAN characters, so a `<` with no end costs that
# much at most.
_GAP = r"(?:[ \t]|\n(?![ \t]*\n))"
_TAG = re.compile(rf"""<([A-Za-z][A-Za-z0-9\-]*)(?:{_GAP}+[A-Za-z_:][A-Za-z0-9_.:\-]*(?:{_GAP}*={_GAP}*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?)*{_GAP}*/?>"""
                  rf"""|</([A-Za-z][A-Za-z0-9\-]*){_GAP}*>""")
_DECLARATION = re.compile(r"<(?:![A-Za-z][^<>]*|\?[^<>]*\?|!\[CDATA\[.*?\]\])>", re.S)
TAG_SPAN = 2000
_CLOSES = {"style": re.compile(r"</style\s*>", re.I), "script": re.compile(r"</script\s*>", re.I)}
_LABEL = r"\[[^\]]{0,500}\]"
_TARGET = r"\([^)]{0,2000}\)"
_IMAGE = re.compile(rf"!{_LABEL}(?:{_TARGET}|{_LABEL})")
_BADGE = re.compile(rf"\[\s*(?:!{_LABEL}(?:{_TARGET}|{_LABEL})\s*){{1,50}}\](?:{_TARGET}|{_LABEL})")
_OPENS = re.compile(r"<(?=[A-Za-z/!?])|!(?=\[)")
_PUNCTUATION = re.compile(r"""([!-/:-@\[-`{-~])""")


def _lines(text: str):
    """(is code, lines) for each run of lines that is a code block, or is not: a fenced block with its fences,
    wherever its fence is indented or quoted (a list's, a quote's), to its closing fence or the end; and lines
    indented as code after a blank line. More is taken for code here than Markdown takes, never less: code is
    kept whole, and the guard holds its rules in it too."""
    runs, fence, indented, blank = [], None, False, True
    for line in text.split("\n"):
        code = False
        if fence:
            code = True
            closing = _FENCE.match(line)
            if closing and closing[1][0] == fence[0] and len(closing[1]) >= len(fence) and not closing[2].strip():
                fence = None
        else:
            opening = _FENCE.match(line)
            if opening and not (opening[1][0] == "`" and "`" in opening[2]):
                fence, code = opening[1], True
            elif (blank or indented) and _INDENTED.match(line):
                code = True
        indented = code and not fence and not _FENCE.match(line)
        blank = not line.strip()
        if runs and runs[-1][0] == code:
            runs[-1][1].append(line)
        else:
            runs.append((code, [line]))
    return runs


def _words(text: str, out: list) -> None:
    """Append to `out` the pieces of a run of lines that is no code block, each (text, is code): the words and
    Markdown's plain forms as they are written, and the code spans; without the comments, the elements that hold
    no words, the tags of HTML's elements, the images and the badge links. A form that has no end (a comment,
    a tag) is text. Every search is one pass or a bounded one, so a long text of unclosed forms costs its
    length (P3-5)."""
    text = _RST_IMAGE.sub("", _DEFINITION.sub("", text))
    ticks = {}                                  # a code span's closing run: the next run of backticks of the same length
    for run in _TICKS.finditer(text):
        ticks.setdefault(len(run[0]), []).append(run.start())
    ends = [m.start() for m in _BLANK_LINE.finditer(text)] + [len(text)]       # ...in the same paragraph
    no_more = set()                             # the closings already searched for to the end and not found
    at, keep, size = 0, 0, len(text)

    def drop(upto):
        nonlocal at, keep
        if at > keep:
            out.append((text[keep:at], False))
        at = keep = upto

    while True:
        found = _SPECIAL.search(text, at)
        if not found:
            break
        at = found.start()
        c = text[at]
        if c == "\\":
            at += 2                             # an escape stays as written: what it escapes starts nothing
        elif c == "`":
            n = len(_TICKS.match(text, at)[0])
            starts = ticks.get(n, ())
            nxt = bisect_right(starts, at)
            if nxt < len(starts) and starts[nxt] < ends[bisect_right(ends, at)]:
                drop(at)
                at = keep = starts[nxt] + n
                out.append((text[found.start():at], True))
            else:
                at += n
        elif c == "<":
            if _AUTOLINK.match(text, at):
                at = _AUTOLINK.match(text, at).end()
            elif text.startswith("<!--", at):
                end = -1 if "-->" in no_more else text.find("-->", at + 4)
                if end < 0:
                    no_more.add("-->")
                    at += 1
                else:
                    drop(end + 3)
            else:
                tag = _TAG.match(text, at, min(size, at + TAG_SPAN))
                name = (tag[1] or tag[2]).lower() if tag else ""
                if tag and name in HOLDS_NO_WORDS and tag[1]:
                    closing = None if name in no_more else _CLOSES[name].search(text, tag.end())
                    if not closing:
                        no_more.add(name)
                    drop(closing.end() if closing else size)
                elif tag and name in ELEMENTS:
                    drop(tag.end())
                else:
                    declared = _DECLARATION.match(text, at, min(size, at + TAG_SPAN))
                    if declared:
                        drop(declared.end())
                    else:
                        at += 1
        elif c == "!":
            image = _IMAGE.match(text, at)
            if image:
                drop(image.end())
            else:
                at += 1
        else:
            badge = _BADGE.match(text, at)
            if badge:
                drop(badge.end())
            else:
                at += 1
    at = size
    drop(size)


def guard(pieces) -> str:
    """The pieces' text as one, with the module's two rules made so: each `<` that a tag's first character
    follows and each `!` before a `[` is escaped, or in code parted from it by a word joiner. One that already
    has an odd number of backslashes before it is escaped already, where Qt reads it as text, and is code where
    Qt doesn't; an autolink is no tag. It reads the whole text, so what two pieces make where they meet is held
    too."""
    text = "".join(p for p, _ in pieces)
    code = bytearray().join(bytes([is_code]) * len(p) for p, is_code in pieces)
    out, kept = [], 0
    for m in _OPENS.finditer(text):
        at = m.start()
        first = at
        while first and text[first - 1] == "\\":
            first -= 1
        if (at - first) % 2 or (text[at] == "<" and _AUTOLINK.match(text, at)):
            continue
        if code[at]:
            out.append(text[kept:at + 1] + WJ)
        else:
            out.append(text[kept:at] + "\\" + text[at])
        kept = at + 1
    out.append(text[kept:])
    return "".join(out)


def _once(text: str) -> str:
    """One reduction of `text`: see the module's words. `reduce` is what the window's text goes through."""
    text = _LINE_ENDS.sub("\n", text)
    pieces = []
    for n, (is_code, lines) in enumerate(_lines(text)):
        if n:
            pieces.append(("\n", is_code))
        if is_code:
            pieces.append(("\n".join(lines), True))
        else:
            _words("\n".join(lines), pieces)
    out, blank = [], 0
    for line in guard(pieces).split("\n"):
        if not line.strip():
            blank += 1
            if blank > 1:
                continue
        else:
            blank = 0
        out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out[1:] if out and not out[0].strip() else out)


def as_words(text: str) -> str:
    """`text` as plain words in Markdown: every punctuation character escaped and no line indented, so nothing
    in it is Markdown's or HTML's. What `reduce` falls back to; reducing it gives it back."""
    lines = (_PUNCTUATION.sub(r"\\\1", line.strip()) for line in _LINE_ENDS.sub("\n", text).split("\n"))
    return _once("\n".join(lines))


@lru_cache(maxsize=256)
def reduce(md: str) -> str:
    """`md` as the window draws it: reduced (`_once`) until it no longer changes, so the text that comes out is
    a fixed point, `reduce(reduce(md)) == reduce(md)`, and holds the module's two rules. At most CAP characters
    are read and drawn. A text still changing after ROUNDS reductions (none is known) is drawn as plain words.
    Kept for the texts last asked for: a page asks for the same ones at every change of the catalog."""
    text = (md or "")[:CAP]
    for _ in range(ROUNDS):
        again = _once(text)[:CAP]
        if again == text:
            return text
        text = again
    return as_words((md or "")[:CAP // 2 - 1])
