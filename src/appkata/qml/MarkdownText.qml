import QtQuick
import "."

// Rendered Markdown: a README, release notes, a review. Every place that shows Markdown uses this, for its code
// (a span, a block) is drawn in the window's own monospace font, not the system's default fixed font, which
// Qt gives it and which is Courier New on Windows (R5.2.2; backend.markdown_code_font has why). Qt makes the
// text's document again at every change of the text, so the font is set after each.
//
// A user gives it `markdown`, the text as it was written, and never `text` or a format: what is drawn is what
// the window's wall gave of it (backend.markdownShown: reduced, and then only a text Qt's own reader reads no
// image and no HTML in, R5.2.3), whatever the user of the component did or didn't do to the text first. Qt reads
// a file or an address that rich text names by itself, with nothing to stop it, so the one item that draws
// outside words as anything but plain text decides this for itself (tests/test_qml_text_format.py holds the
// users to it). Its format is written, never computed: a format that follows a binding is read after the text
// is, and Qt laid the new text out in the old format for a moment (#1107's review, P4-33).
Text {
    id: root
    property string markdown: ""
    text: backend.markdownShown(markdown)
    textFormat: Text.MarkdownText
    readonly property string codeFamily: Theme.mono
    function setCodeFont() { backend.markdownCodeFont(root, codeFamily) }
    onTextChanged: setCodeFont()
    Component.onCompleted: setCodeFont()
}
