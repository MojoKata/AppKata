import QtQuick
import "."

Rectangle {
    id: root
    property string kind: "info"
    // one that stays until it is closed, for what was kept to be said (R2.11.5): a click closes it, as it does any toast
    property bool stays: false
    // what it says, and how many more were kept and not said (R5.5.1): the count is written after the message, "(+N more)",
    // as a link in the text's own colour, underlined so that it shows on the red of an error too
    property string message: ""
    property int more: 0
    readonly property string text: message + (more > 0 ? " (+" + more + " more)" : "")
    readonly property alias hiding: hide.running
    // one that stays tells when it is closed: until then a newer kept message only adds to its count (R5.5.1)
    signal closed()
    // the count's link was clicked: the window shows the App log, and the toast closes as by its own click
    signal moreClicked()
    function show(k, text, n) { kind = k; message = text; more = n || 0; opacity = 1; if (stays) hide.stop(); else hide.restart() }
    function close() { opacity = 0; if (stays) closed() }
    // a message is text, whatever is in it (an app's name, a server's answer): only the count's link is markup
    function plain(t) { return t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;") }
    anchors.horizontalCenter: parent.horizontalCenter
    anchors.bottom: parent.bottom; anchors.bottomMargin: 28
    width: Math.min(parent.width - 80, row.implicitWidth + 36); height: 44; radius: 12
    color: kind === "error" ? Theme.err : Theme.tipBg
    opacity: 0
    visible: opacity > 0
    Behavior on opacity { NumberAnimation { duration: 180 } }
    Timer { id: hide; interval: 4500; onTriggered: root.opacity = 0 }
    MouseArea { anchors.fill: parent; onClicked: root.close() }
    Row {
        id: row
        anchors.centerIn: parent; spacing: 10
        Icon { name: root.kind === "error" ? "warn" : "info"; color: root.kind === "error" ? "#ffffff" : Theme.tipFg; anchors.verticalCenter: parent.verticalCenter }
        Text {
            id: label; objectName: "label"
            textFormat: Text.StyledText
            text: root.plain(root.message) + (root.more > 0 ? " <a href=\"log\">(+" + root.more + " more)</a>" : "")
            color: root.kind === "error" ? "#ffffff" : Theme.tipFg; linkColor: color
            font.pixelSize: 13; font.bold: true; anchors.verticalCenter: parent.verticalCenter
            onLinkActivated: { root.moreClicked(); root.close() }
        }
        Icon { name: "x"; visible: root.stays; color: root.kind === "error" ? "#ffffff" : Theme.tipFg; anchors.verticalCenter: parent.verticalCenter }
    }
}
