import QtQuick
import QtQuick.Controls.Basic
import "."

Rectangle {
    id: root
    property string text
    property color fg: Theme.muted
    property color dot: "transparent"
    property bool showDot: false
    property bool mono: false
    property bool bold: true
    property int size: 12
    property string icon: ""
    property real u: 1                  // scale factor (Fan tiles, R12.3)
    property string tip: ""             // a tooltip on hover
    property bool showTip: false        // the screenshot tour
    // the most it may be wide, where its place has a width to keep to (0: as wide as its words): longer words are
    // cut in the middle, and `cut` says so, for a tip that shows them whole
    property real maxWidth: 0
    readonly property alias cut: words.truncated
    readonly property real around: (showDot ? 22 : 20) * u + (showDot ? 14 * u : 0) + (icon !== "" ? 21 * u : 0)
    signal clicked()
    implicitHeight: 24 * u
    height: implicitHeight
    radius: height / 2
    width: maxWidth > 0 ? Math.min(row.implicitWidth + (showDot ? 22 : 20) * u, maxWidth) : row.implicitWidth + (showDot ? 22 : 20) * u
    color: Theme.input
    Row {
        id: row
        anchors.centerIn: parent
        spacing: 7 * root.u
        Rectangle {
            visible: root.showDot
            width: 7 * root.u; height: 7 * root.u; radius: 3.5 * root.u
            color: root.dot
            anchors.verticalCenter: parent.verticalCenter
        }
        Icon {
            visible: root.icon !== ""
            name: root.icon; size: 14 * root.u; color: root.fg
            anchors.verticalCenter: parent.verticalCenter
        }
        Text {
            id: words
            textFormat: Text.PlainText
            text: root.text
            width: root.maxWidth > 0 ? Math.min(implicitWidth, Math.max(0, root.maxWidth - root.around)) : implicitWidth
            elide: Text.ElideMiddle
            color: root.fg
            font.pixelSize: Math.round(root.size * root.u)
            font.bold: root.bold
            font.family: root.mono ? Theme.mono : Qt.application.font.family
            anchors.verticalCenter: parent.verticalCenter
        }
    }
    MouseArea {
        id: tipArea
        anchors.fill: parent; hoverEnabled: true; enabled: root.tip !== ""
        cursorShape: Qt.PointingHandCursor
        onClicked: root.clicked()
        Tip { text: root.tip; shown: tipArea.containsMouse || root.showTip; delay: 300 }
    }
}
