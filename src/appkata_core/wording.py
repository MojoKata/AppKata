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
Install for row and the note under it (R15.7.2), what is said of a run-time still older after its install (R15.18.3), the titles and labels
of the dialog's Sandbox settings dialog and the line of a pick that couldn't be shown (R4.9.2), the App log's line of the
level it keeps (R14.6, `applog.set_level`), why a Source didn't take its project's new URL (R2.10.1), that the user's own
review didn't follow one that did (`sync.REVIEW_NOT_MOVED`), and why Add trust added
none (R7.6.2), that an app is taken by an install or an uninstall (`Backend._taken`), and what a move to the other
of Just me and Everyone says where it left the app uninstalled or its old copy in place (R15.4.1, `install.install`)."""

from __future__ import annotations

from collections.abc import Iterable

from .messages import Messages

# The label a value's faults are told after, by its code. Under a field the message speaks of the value by the
# field's own word, since the field's label stands beside it; apart from the field it has the label that ties it
# to the value.
ADDRESS = "label-address"                   # under Add trust's field
TRUST_ADDRESS = "label-trust-address"       # apart from the field: a Trust's problem (R10.8), an import's (R11.2)
LINK_ADDRESS = "label-link-address"         # a link has no field: where it was clicked (R1.3)

# What an action that installs, uninstalls, removes or moves something of an app says where the app is taken by
# another: its uninstall runs, or an install of it runs or waits (Backend._taken). Among them Update URL
# (R2.10.1), for the Source and for the address it would move to.
APP_UNINSTALLING = "app-taken-uninstalling"
APP_INSTALLING = "app-taken-installing"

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
    # ...and the note under the row, which says who can use the app and whether Windows asks for administrator
    # rights, for each case the row can be in (`windows.install_for_notes`, R15.7.2): a choice or the one scope an
    # installer has, and, for an installer that decides its scope itself, what it installed for where that is
    # recorded of the installed app, else that it decides. Never "no administrator rights" of such an installer.
    "note.install-for-me": ("Only you can use it. No administrator rights are needed."
                            "{asked, select, yes { An installer that installs only for everyone still asks for them.} other {}}"),
    "note.install-for-everyone": ("Every account on this computer can use it. Windows asks for administrator rights"
                                  "{portable, select, yes { once, for the Start-menu shortcut.} other { when it installs.}}"),
    "note.install-for-installer-everyone": "Installed for everyone by its installer",
    "note.install-for-installer-me": "Installed for you alone by its installer",
    "note.install-for-installer-decides": "The installer decides who can use it; it may ask for administrator rights",

    # After the offered install of the Visual C++ run-time, where the DLL Windows loads is still older than an
    # app needs (R15.18.3): Microsoft's download is older than the app needs too, or the install didn't replace
    # the DLL. {apps}: one app's name, two names, or "3 apps"; {many}: "yes" for more than one.
    "msvcrt-no-newer": "Visual C++ run-time still older than {apps} {many, select, yes {need} other {needs}}: Microsoft's download has no newer one",
    "msvcrt-not-replaced": "Visual C++ run-time still older than {apps} {many, select, yes {need} other {needs}}: "
                           "its install didn't replace the DLL Windows loads (repair Microsoft Visual C++ Redistributable in Windows' installed apps)",

    # The settings a line names, a template with what is taken from it and added to it (sandbox.describe):
    # {template} is the window's own name for a template; {removed}, {added} lists of what a set gives, a folder among them.
    "question.sandbox-settings": "{template}",
    "question.sandbox-settings-without": "{template}, without {removed}",
    "question.sandbox-settings-with": "{template}, with {added}",
    "question.sandbox-settings-without-with": "{template}, without {removed}, with {added}",
    # The install dialog's "Sandbox settings" dialog, shown when the Trust in "Settings recommended by" changes, or as
    # the install dialog opens (R4.9.2, R17.3.2): one dialog of cards, each a whole set of sandbox settings. Its cards'
    # titles: {trust}, {other}: a Trust's name, or "Your review".
    "label.sandbox-current": "Your current settings",
    "label.sandbox-trust-recommends": "{trust} recommends",
    "label.sandbox-other-recommends-stricter": "{other} recommends stricter settings",
    "label.sandbox-others-recommend-stricter": "Other trusts recommend stricter settings",
    # ...its panel of what the card picked changes against the current settings, and the panel's two groups, each
    # the Sandbox card's own chips (sandbox.difference_chips)
    "label.sandbox-what-changes": "What changes",
    "label.sandbox-adds": "Adds",
    "label.sandbox-removes": "Removes",
    # ...and the chips that say which media players' names a set with Media keys can take ({name}), wherever a set's
    # chips are shown (sandbox.summary_chips)
    "label.sandbox-every-media-player-name": "Every media-player name",
    "label.sandbox-media-player-name": "Media-player name {name}",
    # What the install dialog's card of a channel that only other Trusts link says of them, once "Show additional
    # channels…" is clicked (R4.9.2, channels.recommended_by): {trust} the one Trust's name, {n} how many link it.
    "label.channel-recommended-by": "Recommended by {trust}",
    "label.channel-recommended-by-others": "Recommended by {n, plural, one {# other trust} other {# other trusts}}",

    # The install dialog's line where a Trust picked in "Settings recommended by" couldn't be shown (R4.9.2): {trust} as
    # the picker names it ("You", "Your review", a Trust's name), {cause} what kept its plan from being made.
    "pick-failed": "Settings recommended by {trust} not shown: {cause} (pick it again)",

    # (a Source row's Update URL, R2.10: why the Source didn't take its project's new address)
    "source-url-built-in": "Source URL not updated: built in",
    "source-url-taken": "Source URL not updated: {url} is a Source already (remove this one)",
    "source-url-both-installed": "Source URL not updated: the app at {url} is installed too (uninstall one of them)",

    # (Update URL, R2.10.1: the Source moved, and the user's own review of its app couldn't be written at the new address)
    "review-not-moved": "Review not moved to the new URL: {cause} (change its Source in {path})",
    # (...or the file has a review at the new address already: both stay. The one to remove is named: the one at
    # the old address, which no Update URL comes back to; removing the other would leave it behind for good.
    # Pass 3 of #1096's review, question 3: B.)
    "review-not-moved-at-both": "Review not moved to the new URL: {url} has one already (remove the one at {old} in {path})",

    # (Amend with signing, R8.5, of a review file that is in no git repository)
    "review-commit-not-signed-no-repository": "Commit not signed: {path} is in no git repository",

    # (...and the moved review is written, and its commit step, which follows Auto-commit and Auto-push as a save's
    # does, didn't commit it, or didn't push the commit: the review dialog then opens on an unsigned commit, R8.5)
    "review-moved-not-committed": "Review moved, not committed: {cause} (commit {path} yourself)",
    "review-moved-not-pushed": "Review moved, not pushed: {cause} (push {path}'s commit yourself)",
    "review-moved-not-pushed-signature-not-read": ("Review moved, not pushed: commit {commit}'s signature not read: {cause} "
                                                   "(push {path}'s commit yourself)"),
    "review-moved-not-pushed-unsigned": "Review moved, not pushed: commit {commit} isn't signed (open the app's review for Amend with signing)",

    # (a save of a review, R8.5: its file is there and can't be read, so nothing is written over it; or the save
    # ended in an error nothing else names)
    "review-not-saved-unreadable": "Review not saved: {path} can't be read ({cause})",
    "review-not-saved": "Review not saved: {cause}",
    # (...or its text has a line the file would read as a heading of its own structure, which would take the
    # review's Settings out of the app's section: nothing is written, and the text stays as typed. Pass 5 of
    # #1096's review, P5-30; its question 9: A.)
    "review-not-saved-heading": "Review not saved: line {line} is a first-level heading, which starts a section of its own (make it ## or lower)",
    "review-not-saved-own-heading": "Review not saved: line {line} is one of the app's own headings, which starts another part of its review (reword it)",
    # (...or it is saved, and its commit step made no commit: the file's repository is in the middle of a merge, a
    # cherry-pick, a revert or a rebase (`what`), which a commit would end or land inside; the moved review's step
    # says the same in its own words. Pass 5 of #1096's review, P5-18, P5-19.)
    "review-not-committed-in-progress": "Review not committed: {what} is in progress in {repository} (finish it, then save again)",
    "review-moved-not-committed-in-progress": "Review moved, not committed: {cause} (finish it, then commit {path} yourself)",

    # (Add trust, R7.6.2: the address handed over is one no Check previewed, or is a Trust already)
    "trust-add-not-checked": "Trust not added: address not checked (press Check)",
    "trust-add-already-added": "Trust not added: added already",

    # (an app that another action has: its name, then what runs)
    APP_UNINSTALLING: "{name} is being uninstalled.",
    APP_INSTALLING: "{name} has an install running or waiting: cancel it, or wait for it to end.",

    # (a move to the other of Just me and Everyone, or to the other type, R15.4.1: an installer's old copy went first
    # and the new install didn't run, said whole; and an old copy that stayed, said after "<App> <version> installed.")
    # (`scope` is whom the new install was for, "" where nothing knows: an installer that decides its scope itself)
    "install-moved-out": ("{name} uninstalled: its install{scope, select, everyone { for everyone} me { for you alone} other {}} "
                          "didn't run (install it again)"),
    # (...or the new installer was started and is still open at the wait's limit, most often a wizard waiting on
    # the user: it may yet install the app or be cancelled, and the remedy says what to do if it installs.
    # Pass 5 of #1096's review, question 3: B.)
    "install-moved-out-still-open": ("{name} uninstalled: its new installer was still open after an hour (if it installs the app, "
                                     "uninstall that copy from Windows Settings → Apps, then install it again)"),
    # (...or the new copy is installed and its record couldn't be stored: said after the app's name, as an install's error is)
    # (its remedy is the one that works: with no record the next Sync finds the copy as one installed another
    # way, which an install refuses until that copy is uninstalled, R4.5.3)
    "install-not-recorded": "installed, not recorded: {cause} (uninstall it from Windows Settings → Apps, then install it again)",
    "install-earlier-copy-not-uninstalled": "Earlier copy not removed: {cause} (uninstall it from Windows Settings → Apps)",
    "install-earlier-copy-not-deleted": "Earlier copy not removed: {cause} (delete {folder})",
    # (...and each further part of the old copy that stayed, joined to the first with "; ": the note is the only
    # place they are named. Pass 5 of #1096's review, question 1: B.)
    "install-earlier-copy-not-deleted-also": "{cause} (delete {folder})",
    # (an action ended by an error nothing expected: what didn't happen, the error's own words, and where the rest is)
    "install-runtime-not-installed": "Visual C++ run-time not installed: {cause} (the log has the details)",
    "install-app-not-uninstalled": "{name} not uninstalled: {cause} (the log has the details)",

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
