"""The reduction of Markdown AppKata didn't write (src/appkata/plainmd.py): its two rules and its fixed point,
held over generated and hostile text, not over a list of the forms known to fetch (#1107's review, P3-1).

The rules are read here by this file's own two patterns, apart from the module's. They are the module's model
of what Qt reads, which was wrong once where Qt's reader has a quirk of its own (a backslash after a URL's
scheme, P4-1 and P4-2), so tests/test_plainmd_qt.py holds the same texts to Qt's own reading, and
tests/test_backend.py draws such text with Qt and holds that nothing is asked for."""

import random
import re
import time

import pytest

from appkata import plainmd

AT = "http://h.example/p.png"
AUTOLINK = re.compile(r"<(?:[A-Za-z][A-Za-z0-9+.\-]{1,31}:[^\s<>\x00-\x1f\x7f]*|[A-Za-z0-9._+\-]+@[A-Za-z0-9][A-Za-z0-9.\-]*)>")


def opens(text):
    """The places in `text` where Qt's Markdown could read a tag or an image: a `<` followed by what starts HTML
    (a letter, `/`, `!`, `?`) that is no autolink, or a `![`. A backslash before one escapes nothing here: Qt's
    reader doesn't honor it after a URL's scheme (P4-1, P4-2)."""
    found = []
    for m in re.finditer(r"<(?=[A-Za-z/!?])|!(?=\[)", text):
        if not (m[0] == "<" and AUTOLINK.match(text, m.start()) and not re.match(r"(?i)<(script|pre|style|textarea)", text[m.start():])):
            found.append(text[max(0, m.start() - 12):m.start() + 24])
    return found


def held(text):
    """`text` reduced, after holding that it names nothing to fetch and is a fixed point of the reduction."""
    out = plainmd.reduce(text)
    assert opens(out) == [], (text, out)
    assert plainmd._once(out) == out and plainmd.reduce(out) == out, (text, out, plainmd._once(out))
    assert len(out) <= plainmd.CAP
    return out


# each form that made Qt 6.12.1 ask a host for a file, as pass 2 and pass 3 found them (their probes' own inputs)
FETCHING = {
    "inline": f"Words before. ![shot]({AT}) Words after.",
    "reference": f"![shot][ref]\n\n[ref]: {AT}",
    "shortcut": f"![ref]\n\n[ref]: {AT}",
    "badge": f"[![badge]({AT})]({AT}-link)",
    "img": f'<img src="{AT}">',
    "img2": f'text <IMG\nSRC="{AT}"> text',
    "body": f'<body background="{AT}">words</body>',
    "table": f'<table background="{AT}"><tr><td>x</td></tr></table>',
    "style": f'A <b style="background-image: url({AT})">bold</b> word.',
    "div": f'<div style="background-image: url({AT})">x</div>',
    "sheet": f"<style>b {{ background-image: url({AT}) }}</style>\n\n<b>styled</b>",
    "slash": f'<u/style="background-image: url({AT})">u</u>',
    "end": f'<font style="background-image: url({AT})"',
    # pass 3's: a deletion that joined its two sides, and a quoted `<`
    "bang_tag": f"!<x y>[a]({AT})",
    "ref_after": f"!<x y>[r][r]\n\n<x y>[r]: {AT}",
    "split_b": f'<b<x y> style="background-image: url({AT})">',
    "split_body": f'<bo<x y>dy background="{AT}">',
    "nested_tag": f'<<x y>b style="background-image: url({AT})">',
    "nested_div": f'<<x y>div style="background-image: url({AT})">x<</x y>/div>',
    "lt_in_quote": f'<b title="<" style="background-image: url({AT})">',
    "lt_in_single": f"<b title='<' style='background-image: url({AT})'>",
    "comment_split": f"<im<!-- -->g src='{AT}'>",
    "image_split": f"![a]![]({AT})({AT})",
    "entity": f"&lt;img src='{AT}'&gt; &#60;img src='{AT}'&#62;",
    # pass 4's: Qt's reader honors no backslash right after a URL's scheme, so an escaped tag opened, with the
    # escaped image inside it, and an escaped `![` was an image (P4-1, P4-2)
    "scheme_tag": f'see http://\\<x style="background-image: url({AT})">red http://\\</x>',
    "scheme_img": f'https://\\<x y>\\<img src="{AT}">ftp://\\</x>',
    "scheme_body": f'(ftp://\\<x y>\\<body background="{AT}">http://\\</x>',
    "scheme_bang": f"A review. http://\\![x]({AT}) end",
    "scheme_bang2": f"ftp://\\\\![x]({AT}) and https://\\\\\\![x]({AT})",
    "scheme_plain": f"http://<x y>![x]({AT})",
}
SCHEMES = ("<stylehttp://x>", "<pre@example.org>", "<SCRIPT:x>", "<textarea.x@example.org>", "http://", "https://", "ftp://", "www.", "me@example.org", "mailto:", "HTTP://", " http://", "(https://")
# what a reduction may drop, which put anywhere in a form must not leave a fetching one behind
REMOVABLE = ("<x y>", "<b>", "</b>", "<!---->", "<!-- x -->", f"![]({AT})", "<style></style>", "<br/>", "[r]: x\n", "`", "\\", "\n\n",
             "http://", "https://\\", "ftp://\\\\")


@pytest.mark.parametrize("name", sorted(FETCHING))
def test_no_form_that_fetches_is_left_with_anything_removable_put_anywhere_in_it(name):
    """P3-1: `!<x y>[a](url)` came out as `![a](url)`, since the tag between was deleted after the images
    were. Each form that fetches, alone and with each removable piece at every place in it (and two of them):
    what comes out names no tag and no image, and is a fixed point."""
    form = FETCHING[name]
    held(form)
    for piece in REMOVABLE:
        for at in range(len(form) + 1):
            held(form[:at] + piece + form[at:])
    rng = random.Random(name)
    for _ in range(300):
        one, two = sorted(rng.randrange(len(form) + 1) for _ in range(2))
        held(form[:one] + rng.choice(REMOVABLE) + form[one:two] + rng.choice(REMOVABLE) + form[two:])


PIECES = ["<", ">", "!", "[", "]", "(", ")", "\\", "`", "``", "```", "~~~", "\n", "\n\n", "    ", "\t", " ", "/", "?", "-->", "<!--",
          '"', "'", "=", "b", "x y", "img", " src=", " style=", "style", "script", "</", "![", "](", "][", "]:", "> ", "- ", "1. ", "|",
          "&lt;", "&#60;", plainmd.WJ, "\u2028", "\r\n", "\r", "\x0c", "\x00", AT, "<https://example.org/a>", "<me@example.org>", "# ", "*",
          "_", "word ", "é", "<x y>", "<b>", "</b>", "<style>", "</style>", "<script>", "<![CDATA[", "]]>", "<?", "?>", "<!DOCTYPE html>",
          *SCHEMES, *(scheme + slashes + piece for scheme in ("http://", "https://", "ftp://") for slashes in ("", "\\", "\\\\", "\\\\\\")
                      for piece in ("<x y>", "<b>", "</b>", "<!-- x -->", f"![]({AT})", "![", "<img src=", "<")),
          *FETCHING.values()]


@pytest.mark.parametrize("seed", range(40))
def test_generated_text_comes_out_naming_nothing_to_fetch_and_reduced_again_is_itself(seed):
    """The property the reduction is held by: for any text, what comes out holds no `<` that opens a tag and no
    `![`, and reducing it again gives it back. Text made of Markdown's and HTML's own pieces and the forms that
    fetch, in any order."""
    rng = random.Random(seed)
    for _ in range(250):
        held("".join(rng.choice(PIECES) for _ in range(rng.randrange(1, 40))))


def test_the_plain_words_a_text_falls_back_to_hold_the_rules_and_are_a_fixed_point(monkeypatch):
    rng = random.Random(7)
    texts = ["".join(rng.choice(PIECES) for _ in range(rng.randrange(1, 40))) for _ in range(500)] + list(FETCHING.values())
    for text in texts:
        words = plainmd.as_words(text)
        assert opens(words) == [] and plainmd._once(words) == words, (text, words)
        assert "```" not in words and not re.search(r"(?m)^[ \t]", words), words
    assert plainmd.as_words("# A *title*\n    code <b>") == "\\# A \\*title\\*\ncode \\<" + plainmd.WJ + "b\\>"
    # a text that still changes after ROUNDS reductions is drawn as those words, and is then a fixed point
    plainmd.reduce.cache_clear()
    monkeypatch.setattr(plainmd, "_once", lambda text, cut=False, once=plainmd._once: once(text) if text.count("\\") else text + "x")
    out = plainmd.reduce("grows <b>")
    monkeypatch.undo()
    plainmd.reduce.cache_clear()
    assert out == "grows \\<" + plainmd.WJ + "b\\>" and held(out) == out


def test_code_and_what_is_no_html_keep_every_character():
    """P3-4: the step that deleted a tag with an attribute took any `<…>` with a space or a slash in it, in code
    too: an autolink, a placeholder of two words, a generic type. Code is kept as written (read with the word
    joiner taken out, which parts a `<` from a letter and has no width), and so is prose's `<…>` that is no
    HTML element; an element's tag is dropped and its words stay."""
    def shown(text):
        return held(text).replace(plainmd.WJ, "")
    assert shown("see <https://example.org/docs>.") == "see <https://example.org/docs>."
    assert held("mail <me@example.org> now") == "mail <me@example.org> now"
    for code in ("tool <input file>", "fn f() -> Result<T, E>", "fn show<T: Display>(x: T)", "HashMap<String, i32>",
                 "std::map<std::string, int>", "git clone <repo url>", "if (a<b && c>d)", "cat <in.txt >out.txt", "![shot](a.png)",
                 "<img src=x>", "<!-- kept -->", "[ref]: https://example.org"):
        assert shown(f"Run `{code}` now.") == f"Run `{code}` now."
        assert shown(f"Run:\n\n```sh\n{code}\n```\n\nDone.") == f"Run:\n\n```sh\n{code}\n```\n\nDone."
        assert shown(f"1. Run:\n\n   ```\n   {code}\n   ```") == f"1. Run:\n\n   ```\n   {code}\n   ```"
        assert shown(f"Run:\n\n    {code}\n\nDone.") == f"Run:\n\n    {code}\n\nDone."
        assert shown(f"~~~\n{code}\n") == f"~~~\n{code}"                       # a fence with no end: code to the end
    # prose: what is no element is drawn as written (a word joiner after its `<`, as in code), and Markdown's
    # own escapes stay, with the joiner too: Qt honors no backslash after a URL's scheme (P4-1, P4-2)
    assert shown("git clone <repo url> here") == "git clone <repo url> here" and held("a <repo url>") == "a <" + plainmd.WJ + "repo url>"
    assert shown("if (a<b && c>d) and a < b") == "if (a<b && c>d) and a < b"
    assert held("1 \\< 2 and \\<b> and \\![x](y)") == "1 \\< 2 and \\<{0}b> and \\!{0}[x](y)".format(plainmd.WJ)
    assert held("wow![1] and a lone ![") == "wow!{0}[1] and a lone !{0}[".format(plainmd.WJ)
    assert held("see http://\\<x y> and http://\\![x](y)") == "see http://\\<{0}x y> and http://\\!{0}[x](y)".format(plainmd.WJ)
    # an element's tags go, its words stay; what holds no words goes whole, with no end to the end of its lines
    assert held('<p align="center">A <b>bold</b> and <a href="https://example.org">linked</a> word.<br/></p>') == "A bold and linked word."
    assert shown("a <!-- gone --> b <!-- kept") == "a  b <!-- kept"
    assert held("a\n<style>b { color: red }</style>\nb\n<SCRIPT src=x>alert(1)\nnever closed") == "a\n\nb\n"[:-1]
    assert held("<details><summary>More</summary>\n\nHidden words.\n\n</details>") == "More\n\nHidden words."
    assert held("[![ci](https://example.org/b.svg)](https://example.org/ci) [![a][b]][c]\n\n# Title\n\n\n\nText  \nmore") == "# Title\n\nText  \nmore"
    assert held(".. image:: shot.png\n   :alt: a shot\n\n[docs]: https://example.org\nWords [here](https://example.org).") == "Words [here](https://example.org)."
    # P4-6: a run of blank lines is drawn as one, but in a code block, which keeps its own: two blank lines
    # between two functions of a fenced block came out as one
    two = "def a():\n    pass\n\n\ndef b():\n    pass"
    assert shown(f"```python\n{two}\n```") == f"```python\n{two}\n```"
    assert shown("1. Run:\n\n   ```\n   a\n\n\n   b\n   ```\n\n\n\nDone.") == "1. Run:\n\n   ```\n   a\n\n\n   b\n   ```\n\nDone."
    assert shown("Run:\n\n    a\n\n\n    b\n\n\nDone.") == "Run:\n\n    a\n\n\n    b\n\nDone."
    assert shown("~~~\na\n \n\t\n\nb") == "~~~\na\n \n\t\n\nb" and shown("Words.\n\n\n \nMore.") == "Words.\n\nMore."
    # P4-7: a <script> or <style> inside a line, or closed in itself, is a tag like any other and holds nothing:
    # every word after `Add a <script> tag` was lost, to the end or to a closing tag paragraphs away
    assert held("Add a <script> tag to\nyour page.\n\nThis paragraph stays.") == "Add a  tag to\nyour page.\n\nThis paragraph stays."
    assert held('Include <script src="a.js"/> now.\n\nMore text') == "Include  now.\n\nMore text"
    assert held("Use a <style> element.\n\nLater words.") == "Use a  element.\n\nLater words."
    assert held("Say <script> here.\n\nKept.\n\n</script> and after") == "Say  here.\n\nKept.\n\n and after"
    assert held('<script src="a.js"/>\nwords\n\n  <style>\nb { }\n</style>after') == "words\n\n  after"
    assert held(None) == "" and held("") == "" and held("\n\n  \n") == ""
    assert held("a\u2028b\r\nc\rd") == "a\nb\nc\nd"


@pytest.mark.parametrize("piece", ["<!--", "<!-- x --", "<style ", "<style>", "<p ", "<p a=\"", "<a '<a \"", "![", "[![", "[![a](b) ", "`", "` `` ``` ",
                                   "\\", "<", "<x y>", "<b<", "[a]: b\n", "```\n", "> ```\n", "    x\n\n", "<![CDATA[", "<https:", "&lt;", "<p a='x' b=\"y\" "])
def test_a_long_text_of_one_unclosed_form_is_reduced_in_the_time_its_length_takes(piece):
    """P3-5: each unclosed `<!--`, `<style ` or `<p ` was searched for its end from its own start, so the time
    grew with the square of the length: 7.7 s for 100,000 characters of `<!--`, on the window's thread at every
    change. The same text twice as long as anything read is reduced in well under that (measured under 0.2 s
    each; the limit is far past that, as docs/testing.md asks of a deadline)."""
    text = piece * (2 * plainmd.CAP // len(piece))
    plainmd.reduce.cache_clear()
    began = time.monotonic()
    out = plainmd.reduce(text)
    took = time.monotonic() - began
    assert took < 3, f"{piece!r}: {took:.2f} s"
    assert opens(out) == [] and plainmd.reduce(out) == out


def test_a_comment_the_cut_falls_in_is_left_out_with_what_it_hides():
    """P4-8: the text is cut to its first 60,000 characters before it is reduced, so a comment that opened before
    the cut and closed after it had no end in what was read, was taken for text, and the words its author hid
    were drawn. Where the text was cut, a comment with no end runs to the end of what is read; in a text that
    wasn't cut, a `<!--` with no end is still the characters it is."""
    words = "word " * 11998
    assert len(words) == plainmd.CAP - 10
    assert held(words + "<!-- a note the author hid, long enough to run past the cut -->\n\nAfter.") == words
    assert held("Intro\n\n<!-- SECRET hidden words " + "x " * 40000 + " -->\n\nAfter.") == "Intro"
    assert held("Intro\n\n```\ncode\n```\n\n<!-- hidden " + "x " * 40000 + " -->") == "Intro\n\n```\ncode\n```"
    assert held("a <!-- gone --> b <!-- kept").replace(plainmd.WJ, "") == "a  b <!-- kept"
    assert "SECRET" in held("<!-- SECRET " + "x " * 20 + "\n\nmore")                    # (not cut: no end, so text)


def test_at_most_the_cap_is_read_and_drawn_and_a_text_asked_for_again_isnt_reduced_again(monkeypatch):
    long = ("word <b>bold</b> `a<b>` <x y> ![i](u)\n" * 4000)
    assert len(long) > 2 * plainmd.CAP
    out = held(long)
    assert 40000 < len(out) <= plainmd.CAP and out.startswith("word bold `a<{0}b>` <{0}x y> \n".format(plainmd.WJ))
    ran = []
    monkeypatch.setattr(plainmd, "_once", lambda text, cut=False, once=plainmd._once: ran.append(1) or once(text, cut))
    assert plainmd.reduce(long) == out and plainmd.reduce("a " + long) != out and ran
    del ran[:]
    assert plainmd.reduce(long) == out and plainmd.reduce("a " + long) and not ran
