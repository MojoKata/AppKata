import QtQuick
import QtQuick.Controls.Basic
import "."

// A question asked before an action, one of a series (R4.9.2 has the series this dialog was made for, and R5.5.2
// the codes its words and answers are made from): one question a dialog, so each can explain itself and none is skimmed. It shows the question's words, then its
// lines (what the answer changes), and its answers as buttons, each one the asker acts on. Cancel is no answer:
// it leaves the action untaken, and every question has it, as the x and Escape do. Back, on the left, where
// there was a question before this one.
//   ask(q, hasBack)    q: {code, text, lines: [..], answers: [{code, text, primary}]} (the backend makes the words)
//   answered(index)    an answer's button was pressed: its place in q.answers
//   back()             Back was pressed
//   cancelled()        it ended with no answer
// The words name Trusts and folders, which are a file's own words: every item draws them as text.
Dialog {
    id: root
    property var question: ({})
    property bool hasBack: false
    property string ended: ""           // how this question ended: "" (cancelled), "answer", "back" or "left"
    signal answered(int index)
    signal back()
    signal cancelled()
    title: "Sandbox settings"
    dialogWidth: 560
    // (asked while one is up, the next takes its place in the same dialog: nothing closes between two of a series)
    function ask(q, withBack) {
        question = q || ({}); hasBack = !!withBack; ended = ""
        if (!opened) open()
    }
    // an answer, or Back: said to the asker, and the dialog closes unless that asked the next question
    function end(how, say) {
        const was = question
        ended = how
        say()
        if (question === was && ended === how) close()
    }
    // closed by the asker, whose question it no longer is: no answer, no Back, and no `cancelled`
    function leave() {
        if (!opened) return
        ended = "left"
        close()
    }
    onClosed: if (ended === "") cancelled()
    // Where the answers stand: in the footer's row beside Cancel, with Back on the left, where that fits the dialog;
    // else stacked under the words, each no wider than the dialog (a longer one is cut, its tip the whole). The
    // answers name Trusts, whose names are as long as their authors made them: with two of the mockup's own names
    // the row was as wide as the dialog and Back lay under Cancel, and with longer ones it ran out of the dialog's
    // left edge (#1107's review, P3-11).
    FontMetrics { id: answerWords; font.pixelSize: 13; font.bold: true }
    readonly property real room: questionWords.width
    readonly property real footerNeeds: (question.answers || []).reduce((w, a) => w + Math.ceil(answerWords.advanceWidth(a.text || "")) + 28 + 10, 0)
                                        + cancelButton.width + (hasBack ? backButton.width + 16 : 0)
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
        objectName: "questionLines"
        visible: (root.question.lines || []).length > 0
        width: parent.width; spacing: 6
        Repeater {
            model: root.question.lines || []
            Row {
                spacing: 8; width: parent.width
                Text { text: "•"; color: Theme.muted; font.pixelSize: 13; textFormat: Text.PlainText }
                Text { objectName: "questionLine"; width: parent.width - 20; wrapMode: Text.WrapAtWordBoundaryOrAnywhere; color: Theme.muted; font.pixelSize: 13
                       textFormat: Text.PlainText; text: modelData }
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
    footerLeft: FButton { id: backButton; objectName: "questionBack"; visible: root.hasBack; text: "Back"
                          onClicked: root.end("back", () => root.back()) }
    footer: [
        FButton { id: cancelButton; objectName: "questionCancel"; text: "Cancel"; onClicked: root.close() },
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
