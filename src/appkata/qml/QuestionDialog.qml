import QtQuick
import QtQuick.Controls.Basic
import "."

// A choice the install dialog puts to the user while it is open (R4.9.2 has the series this dialog was made for,
// and R5.5.2 the codes its words and answers are made from): one question a dialog, so each can explain itself and
// none is skimmed. It shows the question's words, then what its first answer changes as the Sandbox card's own grant
// chips, in labeled groups ("Adds", "Removes"; the owner's decision, #1161), and its answers as buttons, each one
// the asker acts on. It ends by an answer alone: it has no Cancel, no Back and no close button,
// and Escape doesn't close it. It confirms no lasting action (nothing changes until the install dialog's own
// Install or Save, whose Cancel is the way out), so it is one of that dialog's controls, with only the answers the
// choice needs (the owner's decision, #1157; "Messages an app shows" in the shared agents/CLAUDE.md).
//   ask(q)             q: {code, text, groups: [{code, label, chips}], answers: [{code, text, primary}]} (the backend
//                      makes the words; a chip is [label, icon, tone], as the Sandbox card's)
//   answered(index)    an answer's button was pressed: its place in q.answers
// The words name Trusts and folders, which are a file's own words: every item draws them as text.
Dialog {
    id: root
    property var question: ({})
    property string ended: ""           // how this question ended: "" (still asked), "answer" or "left"
    signal answered(int index)
    title: "Sandbox settings"
    dialogWidth: 560
    closable: false
    // (asked while one is up, the next takes its place in the same dialog: nothing closes between two of a series)
    function ask(q) {
        question = q || ({}); ended = ""
        if (!opened) open()
    }
    // an answer: said to the asker, and the dialog closes unless that asked the next question
    function end(how, say) {
        const was = question
        ended = how
        say()
        if (question === was && ended === how) close()
    }
    // closed by the asker, whose question it no longer is (another plan is shown, or its dialog closed): no answer
    function leave() {
        if (!opened) return
        ended = "left"
        close()
    }
    // Where the answers stand: in the footer's row where that fits the dialog; else stacked under the words, each
    // no wider than the dialog (a longer one is cut, its tip the whole). The answers name Trusts, whose names are
    // as long as their authors made them: with two long ones the row ran out of the dialog's left edge (#1107's
    // review, P3-11).
    FontMetrics { id: answerWords; font.pixelSize: 13; font.bold: true }
    readonly property real room: questionWords.width
    readonly property real footerNeeds: (question.answers || []).reduce((w, a) => w + Math.ceil(answerWords.advanceWidth(a.text || "")) + 28 + 10, 0)
    readonly property bool stacked: footerNeeds > room
    Text {
        id: questionWords
        objectName: "questionText"
        // The words name Trusts and the lines folders, each as long as its author made it and maybe one word:
        // broken at a word's end where there is one, and inside the word where it is longer than the dialog.
        // They wrapped at spaces alone and ran past the dialog's right edge (#1107's review, P4-12).
        width: parent.width; wrapMode: Text.WrapAtWordBoundaryOrAnywhere; color: Theme.text; font.pixelSize: 14
        textFormat: Text.PlainText
        text: root.question.text || ""
    }
    Column {
        objectName: "questionGroups"
        visible: (root.question.groups || []).length > 0
        width: parent.width; spacing: 10
        Repeater {
            model: root.question.groups || []
            Column {
                objectName: "questionGroup"
                readonly property string code: modelData.code || ""
                width: parent.width; spacing: 6
                Text { objectName: "questionGroupLabel"; textFormat: Text.PlainText; text: modelData.label || ""
                       color: Theme.muted; font.pixelSize: 12; font.bold: true }
                GrantChips { objectName: "questionGroupChips"; width: parent.width; chips: modelData.chips || [] }
            }
        }
    }
    Column {
        objectName: "questionAnswers"
        visible: root.stacked
        width: parent.width; spacing: 8
        Repeater {
            model: root.stacked ? root.question.answers || [] : []
            FButton {
                objectName: "answer-" + index
                anchors.right: parent.right; maxWidth: root.room
                text: modelData.text; primary: !!modelData.primary
                onClicked: root.end("answer", () => root.answered(index))
            }
        }
    }
    footer: [
        Repeater {
            model: root.stacked ? [] : root.question.answers || []
            FButton {
                objectName: "answer-" + index
                text: modelData.text; primary: !!modelData.primary
                onClicked: root.end("answer", () => root.answered(index))
            }
        }
    ]
}
