import QtQuick
import QtQuick.Controls.Basic
import "."

// A tooltip whose words are text, whatever is in them (R5.5.2). Qt's own tooltip (the attached `ToolTip.text`)
// draws its words in an item that reads them for markup, so words from a Trust file or a forge would be styled
// by their author, and an image in them fetched. Every tooltip of words the window didn't write is one of these;
// a Loader makes it only where there are words to show, since a list's every row would hold one.
Loader {
    id: root
    property string text: ""
    property bool shown: false          // whether the pointer is over the item it is a tip of
    property int delay: 0
    anchors.fill: parent
    active: text !== ""
    sourceComponent: ToolTip {
        id: tip
        visible: root.shown; delay: root.delay
        contentItem: Text { objectName: "tip"; textFormat: Text.PlainText; text: root.text; font: tip.font; wrapMode: Text.Wrap; color: tip.palette.toolTipText }
    }
}
