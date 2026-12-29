import QtQuick
import "."

Rectangle {
    id: root
    property string kind: "info"
    // one that stays until it is closed, for what was kept to be said (R2.11.5): a click closes it, as it does any toast
    property bool stays: false
    readonly property alias text: label.text
    readonly property alias hiding: hide.running
    // one that stays tells when it is closed: until then a newer kept message only adds to its count (R5.5.1)
    signal closed()
    function show(k, text) { kind = k; label.text = text; opacity = 1; if (stays) hide.stop(); else hide.restart() }
    anchors.horizontalCenter: parent.horizontalCenter
    anchors.bottom: parent.bottom; anchors.bottomMargin: 28
    width: Math.min(parent.width - 80, row.implicitWidth + 36); height: 44; radius: 12
    color: kind === "error" ? Theme.err : Theme.tipBg
    opacity: 0
    visible: opacity > 0
    Behavior on opacity { NumberAnimation { duration: 180 } }
    Row {
        id: row
        anchors.centerIn: parent; spacing: 10
        Icon { name: root.kind === "error" ? "warn" : "info"; color: root.kind === "error" ? "#ffffff" : Theme.tipFg; anchors.verticalCenter: parent.verticalCenter }
        Text { id: label; color: root.kind === "error" ? "#ffffff" : Theme.tipFg; font.pixelSize: 13; font.bold: true; anchors.verticalCenter: parent.verticalCenter }
        Icon { name: "x"; visible: root.stays; color: root.kind === "error" ? "#ffffff" : Theme.tipFg; anchors.verticalCenter: parent.verticalCenter }
    }
    Timer { id: hide; interval: 4500; onTriggered: root.opacity = 0 }
    MouseArea { anchors.fill: parent; onClicked: { root.opacity = 0; if (root.stays) root.closed() } }
}
