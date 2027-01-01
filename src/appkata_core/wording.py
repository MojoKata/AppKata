"""The words of the messages AppKata shows that are made from a code (R5.5.2; "Messages an app shows" in the shared
agents/CLAUDE.md): the one table of codes to templates. A call site names a code and its values (`say`, `faults`)
and never builds words; the code, and every test, tells one problem from another by its code, so the words can
change, or be translated, with nothing else changing.

The templates are in the subset of ICU MessageFormat that `messages.py` beside this file makes into words. That
file is agents' formatter as it is at the pin, copied here since a build doesn't carry the submodule
(tests/test_messages.py holds the copy to it, byte for byte), so nothing of AppKata's own is written in it.

What a template makes is text, never markup: a QML `Text` that shows it sets `textFormat: Text.PlainText`.

Here are the messages that have codes: each fault of a Trust's address (R7.6.1, `gitsig.address_faults`) and of a
link's text (R1.3, `desktop.link_faults`), the labels they are told after, the warnings of the install dialog's
Install for row (R15.7.2), its questions about the sandbox and their answers and the line of a pick that couldn't be shown (R4.9.2), and the App log's line of the
level it keeps (R14.6, `applog.set_level`)."""

from __future__ import annotations

from collections.abc import Iterable

from .messages import Messages

# The label a value's faults are told after, by its code. Under a field the message speaks of the value by the
# field's own word, since the field's label stands beside it; apart from the field it has the label that ties it
# to the value.
ADDRESS = "label-address"                   # under Add trust's field
TRUST_ADDRESS = "label-trust-address"       # apart from the field: a Trust's problem (R10.8), an import's (R11.2)
LINK_ADDRESS = "label-link-address"         # a link has no field: where it was clicked (R1.3)

# Each fault says what a correct value is or has ("must ..."), never what this one is over or lacks, and a value
# that is missing says that alone. A value's faults are here in the order they are told (`codes`): for an
# address, as it is read, then what holds of the whole of it.
TABLE = {
    ADDRESS: "Address",
    TRUST_ADDRESS: "Trust address",
    LINK_ADDRESS: "Link address",

    "address-required": "{label} is required",
    "address-no-form": "{label} must start with https://, ssh:// or user@",
    "address-https-in-capitals": "{label} must start with https:// in small letters",
    "address-ssh-in-capitals": "{label} must start with ssh:// in small letters",
    "address-user": '{label} must have a user of letters, digits, ".", "_" and "-", with no "-" first',
    "address-password": "{label} must have no password",
    "address-https-host": ('{label} must have a host of letters, digits, ".", "-" and "_" (a letter, digit or "_" first) that is one '
                           "name in every reading of IDNA, or an IPv6 address in brackets"),
    "address-ssh-host": ('{label} must have a host of ASCII letters, digits, ".", "-" and "_" (a letter, digit or "_" first), or an '
                         "IPv6 address in brackets"),
    # (an https host over one of a name's limits is told that limit, and nothing else of its host: `gitsig._over_a_limit`)
    "address-host-too-long": "{label} must have a host name of less than 254 characters",
    "address-host-too-long-in-idna": "{label} must have a host name of less than 254 characters in its IDNA form",
    "address-host-part-too-long": "{label} must have host name parts of less than 64 characters",
    "address-host-part-too-long-in-idna": "{label} must have host name parts of less than 64 characters in their IDNA form",
    "address-host-part-empty": "{label} must have at least one character in each part of its host name",
    "address-port": "{label} must have a port that is a number up to 65535",
    "address-no-path": '{label} must have "/" and a path after its host',
    "address-no-short-path": '{label} must have ":" and a path after its host (user@host:path)',
    "address-short-path-start": '{label} must have a path that starts with no "-", ":" or "//"',
    "address-short-path-scheme": '{label} must have no "://" after its host',
    "address-brackets-after-host": '{label} must have no "@[" after its host',
    # ...and what holds of an address whatever its form, and is told of one whose start is no form's too
    "address-must-end-in-git": "{label} must be a git repository root URL (ending in a name and .git)",
    "address-space": "{label} must have no space",
    "address-control-character": "{label} must have no control character (as %00 to %1F or %7F too)",
    "address-query": '{label} must have no "?"',
    "address-fragment": '{label} must have no "#"',
    "address-escaped-slash": '{label} must have no escaped "/" or "\\" (%2F, %5C)',
    "address-dot-part": '{label} must have no "." or ".." part in its path (as %2E too)',

    "link-required": "{label} is required",
    "link-no-scheme": "{label} must start with a scheme (as https: or mailto:)",
    "link-space": "{label} must have no space",
    "link-control-character": "{label} must have no control character",
    "link-quote": "{label} must have no '\"'",
    # (a template's own <, { and } are written in quotes, '<', as the formatter reads them: they are shown bare)
    "link-not-in-a-url": '{label} must have no "\'<\'", ">", "\\", "^", "`", "\'{\'", "|" or "\'}\'"',
    "link-escape": '{label} must have two hex digits after each "%"',
    "link-half-a-character": "{label} must have whole characters only",

    # The install dialog's Install for row, on Windows (R15.7.2): why one of its two choices has a warning. What a
    # review says of the app's installer (`- Install for me (windows): no`, `- Install for everyone (windows): no`),
    # by the Trust whose review it is or the user's own, and what this computer saw the installer do.
    "installer-trust-not-everyone": "{trust} says this installer doesn't install for everyone",
    "installer-trust-not-me": "{trust} says this installer doesn't install only for you",
    "installer-own-not-everyone": "Your review says this installer doesn't install for everyone",
    "installer-own-not-me": "Your review says this installer doesn't install only for you",
    "installer-did-everyone": "This installer installed for everyone when asked for just you",
    "installer-did-me": "This installer installed for just you when asked for everyone",

    # After the offered install of the Visual C++ run-time, where the DLL Windows loads is still older than an
    # app needs (R15.18.3): Microsoft's download is older than the app needs too, or the install didn't replace
    # the DLL. {apps}: one app's name, two names, or "3 apps"; {many}: "yes" for more than one.
    "msvcrt-no-newer": "Visual C++ run-time still older than {apps} {many, select, yes {need} other {needs}}: Microsoft's download has no newer one",
    "msvcrt-not-replaced": "Visual C++ run-time still older than {apps} {many, select, yes {need} other {needs}}: "
                           "its install didn't replace the DLL Windows loads (repair Microsoft Visual C++ Redistributable in Windows' installed apps)",

    # The install dialog's questions about the sandbox when the Trust in "Settings recommended by" changes, or as it
    # opens (R4.9.2, R17.3.2), a series of questions, one a dialog: what will change, then what it means. {trust}, {other},
    # {others}: a Trust's name, or "your review"; {settings}: a template with what the review adds to it and removes.
    # Each question's answers are codes of the `answer.` set below; Cancel is no answer, and every question has it.
    "question.sandbox-replace": "Replace the sandbox settings? {trust} suggests {settings}",
    "question.sandbox-less-strict-than-one": "{trust}'s sandbox settings are not as strict as {other}'s. The difference:",
    "question.sandbox-less-strict-than-several": "{trust}'s sandbox settings are not as strict as those of {others} together. The difference:",
    # ...the lines of a question's difference (sandbox.stricter_lines), and the settings a question names, a template
    # with what is taken from it and added to it (sandbox.describe): {level}, {before}, {template} are the window's own
    # names for a level and a template; {things}, {removed}, {added} lists of what a set gives, a folder among them.
    "question.sandbox-line-level": "{level} instead of {before}",
    "question.sandbox-line-without": "Without {things}",
    "question.sandbox-line-with": "With {things}",
    "question.sandbox-settings": "{template}",
    "question.sandbox-settings-without": "{template}, without {removed}",
    "question.sandbox-settings-with": "{template}, with {added}",
    "question.sandbox-settings-without-with": "{template}, without {removed}, with {added}",
    "answer.yes": "Yes",
    "answer.no": "No",
    "answer.use-trust": "Use {trust}",
    "answer.use-stricter": "Use stricter settings",

    # The install dialog's line where a Trust picked in "Settings recommended by" couldn't be shown (R4.9.2): {trust} as
    # the picker names it ("You", "Your review", a Trust's name), {cause} what kept its plan from being made.
    "pick-failed": "Settings recommended by {trust} not shown: {cause} (pick it again)",

    # (a line of the App log, which names a level as Settings' control does)
    "app-log-level": "App log level: {level, select, debug {Debug} other {Info}}",
}

# (every template is read here, as the module loads: one that can't be read fails every start and every test)
MESSAGES = Messages(TABLE)


def say(code: str, **values: object) -> str:
    """The words for a code and its values, as one text."""
    return MESSAGES.format(code, values)


def codes(prefix: str) -> tuple[str, ...]:
    """The table's codes that start with `prefix`, in the table's order: the order a value's faults are told in."""
    return tuple(code for code in TABLE if code.startswith(prefix))


def faults(label: str, found: Iterable[str]) -> str:
    """What a value with these faults is told: each fault a line, never only the first, after the label, which is
    given by its code (`ADDRESS`, `TRUST_ADDRESS`, `LINK_ADDRESS`)."""
    name = say(label)
    return "\n".join(say(code, label=name) for code in found)
