#!/usr/bin/env python3
"""US English in every tracked text file (the owner's rule, agents/CLAUDE.md): code and its identifiers,
comments, documents, test names and UI text. The British forms and what each becomes are in
scripts/spelling.json, beside this file, with what the rule leaves alone.

    python3 scripts/spelling.py check              every British form left: file:line:word, exit 1 if any
    python3 scripts/spelling.py fix [PATH...]      rewrite them, in every tracked text file or in PATH...

scripts/spelling.json holds:

    words      a British form and its US one, each form written out ("centre": "center")
    stems      groups of British stems, each with the endings it takes and the prefixes it may carry
               ("recognis" with "e", "ed", "ing": recognise, recognised, unrecognised), so a
               family is named once
    keep       the forms the rule keeps ("cancelled", "cancelling"), each with its reason; none of
               them may be a form of words or stems
    allow      a text that belongs to something outside (another program's message, a product's own
               name) and so stays as it is spelled: a British form inside that text is left alone,
               in the files its "path" pattern names (every file without one). Each has its reason.
    exclude    the files not read at all, by pattern, each with its reason: recorded output that
               quotes text as it was, and other projects' own text

A word is a run of ASCII letters, read in the parts its capitals divide it into, so "labelColour",
"label_colour" and "LABEL_COLOUR" are all found, and each part keeps its case: "Behaviour" becomes
"Behavior". A form is matched whole: "cancellation" holds no British form, and a word with a
letter of another alphabet beside it ("géolocalisées") is another language's. A file's own path is
checked too, as line 0; `fix` doesn't rename files.

tests/test_spelling.py runs `check`, so a merge or a new line that brings a British form back fails
tier 1. A pattern is an fnmatch one, on the path from the repository's root."""

import fnmatch
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CONFIG = os.path.join(HERE, "spelling.json")

RUN = re.compile(r"[^\W\d_]+")                              # letters of any alphabet
PART = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")          # "labelColour" is "label", "Colour"; "XMLColour" is "XML", "Colour"


class Rules:
    """scripts/spelling.json, checked: forms (British, lower case, to US), and the allow and exclude lists."""

    def __init__(self, data):
        self.forms = {}
        for british, us in _table(data, "words").items():
            self._add(british, us)
        for group in _list(data, "stems"):
            endings, prefixes = _strings(group, "endings"), _strings(group, "prefixes")
            for british, us in _table(group, "stems").items():
                for prefix in prefixes:
                    for ending in endings:
                        self._add(prefix + british + ending, prefix + us + ending)
        self.keep = {}
        for entry in _list(data, "keep"):
            word = _text(entry, "word")
            if word in self.forms:
                raise ValueError(f"keep: {word!r} is also a form to change")
            self.keep[word] = _text(entry, "reason")
        self.allow = [(_text(e, "text"), e.get("path", "*"), _text(e, "reason")) for e in _list(data, "allow")]
        self.exclude = [(_text(e, "path"), _text(e, "reason")) for e in _list(data, "exclude")]
        for us in self.forms.values():
            if us in self.forms:
                raise ValueError(f"{us!r} is a US form and a British one")

    def _add(self, british, us):
        if not (british.isascii() and british.isalpha() and british.islower() and us.isalpha() and us.islower()):
            raise ValueError(f"a form is lower-case letters: {british!r}: {us!r}")
        if british == us or self.forms.get(british, us) != us:
            raise ValueError(f"{british!r} becomes itself, or two things")
        self.forms[british] = us

    def excluded(self, rel):
        return any(fnmatch.fnmatchcase(rel, pattern) for pattern, _ in self.exclude)

    def us(self, word):
        """The US form of a word (one part of an identifier) in the word's own case, or None."""
        us = self.forms.get(word.lower())
        if us is None:
            return None
        if word.islower():
            return us
        return us.upper() if word.isupper() and len(word) > 1 else us.capitalize()

    def hits(self, line, rel="", used=None):
        """The British forms in one line of the file rel: [(start, end, word, US form)], in order.
        used, a set, gains the index of each allow entry that kept a form as it was."""
        allowed = []
        for i, (text, pattern, _) in enumerate(self.allow):
            if fnmatch.fnmatchcase(rel, pattern):
                allowed += [(m.start(), m.end(), i) for m in re.finditer(re.escape(text), line)]
        out = []
        for run in RUN.finditer(line):
            if not run.group().isascii():
                continue
            for part in PART.finditer(run.group()):
                start, word = run.start() + part.start(), part.group()
                us = self.us(word)
                # "\noptimise" in a string written with its escapes is a new line and "optimise"
                if us is None and part.start() == 0 and word[0] in "nrt" and line[start - 1:start] == "\\":
                    start, word = start + 1, word[1:]
                    us = self.us(word)
                if us is None:
                    continue
                inside = [i for a, b, i in allowed if a <= start and start + len(word) <= b]
                if inside:
                    if used is not None:
                        used.update(inside)
                    continue
                out.append((start, start + len(word), word, us))
        return out

    def fixed(self, text, rel=""):
        """text with every British form changed, and how many were."""
        lines, count = [], 0
        for line in text.splitlines(keepends=True):
            for start, end, _, us in reversed(self.hits(line, rel)):
                line = line[:start] + us + line[end:]
                count += 1
            lines.append(line)
        return "".join(lines), count


def _list(data, key):
    value = data.get(key) if isinstance(data, dict) else None
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise ValueError(f"{key}: a list of objects is expected")
    return value


def _table(data, key):
    value = data.get(key) if isinstance(data, dict) else None
    if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
        raise ValueError(f"{key}: an object of British form: US form is expected")
    return value


def _strings(data, key):
    value = data.get(key)
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{key}: a list of strings is expected")
    return value


def _text(entry, key):
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key}: every entry says its {key}")
    return value


def load(path=CONFIG):
    with open(path, encoding="utf-8") as f:
        return Rules(json.load(f))


def tracked(root=ROOT):
    """The files git tracks and those it would add (untracked, not ignored), from the root."""
    out = subprocess.run(["git", "-C", root, "ls-files", "-z", "-co", "--exclude-standard"], capture_output=True,
                         check=True).stdout
    return sorted(p for p in out.decode().split("\0") if p)


def read(path):
    """A text file's text, or None: a folder (a submodule), a binary file, or one that isn't UTF-8."""
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as f:
        data = f.read()
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def check(rules, root=ROOT, files=None):
    """Every British form left: [(file, line, word, US form)], and the allow entries nothing used."""
    found, used = [], set()
    for rel in tracked(root) if files is None else files:
        if rules.excluded(rel):
            continue
        found += [(rel, 0, word, us) for _, _, word, us in rules.hits(rel, rel, used)]
        text = read(os.path.join(root, rel))
        for n, line in enumerate((text or "").splitlines(), 1):
            found += [(rel, n, word, us) for _, _, word, us in rules.hits(line, rel, used)]
    unused = [rules.allow[i][0] for i in range(len(rules.allow)) if i not in used]
    return found, unused


def fix(rules, root=ROOT, files=None):
    """Rewrite the files' British forms: {file: how many}."""
    changed = {}
    for rel in tracked(root) if files is None else files:
        path = os.path.join(root, rel)
        text = None if rules.excluded(rel) else read(path)
        if text is None:
            continue
        new, count = rules.fixed(text, rel)
        if count:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(new)
            changed[rel] = count
    return changed


def main(argv, root=ROOT):
    if argv[:1] == ["check"] and len(argv) == 1:
        found, unused = check(load(), root)
        for rel, line, word, us in found:
            print(f"{rel}:{line}:{word} ({us})")
        for text in unused:
            print(f"scripts/spelling.json: allow: nothing has {text!r} any more")
        if found:
            print(f"{len(found)} British forms: `python3 scripts/spelling.py fix` rewrites them; a name that "
                  "belongs to something outside goes in scripts/spelling.json's allow list", file=sys.stderr)
        return 1 if found or unused else 0
    if argv[:1] == ["fix"]:
        files = [os.path.relpath(os.path.abspath(p), root).replace(os.sep, "/") for p in argv[1:]] or None
        changed = fix(load(), root, files)
        for rel, count in sorted(changed.items()):
            print(f"{rel}: {count}")
        print(f"{sum(changed.values())} forms in {len(changed)} files")
        return 0
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
