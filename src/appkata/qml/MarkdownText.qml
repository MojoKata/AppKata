import QtQuick
import "."

// Rendered Markdown: a README, release notes, a review. Every place that shows Markdown uses this, for its code
// (a span, a block) is drawn in the window's own monospace font, not the system's default fixed font, which
// Qt gives it and which is too thin on Windows once text is drawn as curves (R5.2.2; backend.markdown_code_font
// has why). Qt makes the text's document again at every change of the text or its format, so the font is set
// after each.
Text {
    id: root
    textFormat: Text.MarkdownText
    readonly property string codeFamily: Theme.mono
    function setCodeFont() { if (textFormat === Text.MarkdownText) backend.markdownCodeFont(root, codeFamily) }
    onTextChanged: setCodeFont()
    onTextFormatChanged: setCodeFont()
    Component.onCompleted: setCodeFont()
}
