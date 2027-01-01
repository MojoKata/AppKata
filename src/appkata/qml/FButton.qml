import QtQuick
import QtQuick.Controls.Basic
import "."

// Text button with optional icon: secondary (outlined) by default, or primary / danger.
Rectangle {
    id: root
    property string text
    property string icon: ""
    property bool primary: false
    property bool danger: false
    property bool enabledButton: true
    property string tip: ""             // a tooltip on hover
    // the most it may be wide, 0 for as wide as its words: past that they are cut with "…", and shown whole as its tip
    property real maxWidth: 0
    readonly property bool cut: label.width < label.implicitWidth
    signal clicked()
    implicitHeight: 34
    height: implicitHeight
    width: row.implicitWidth + 28
    radius: 10
    readonly property color fg: !enabledButton ? Theme.faint : primary ? "#ffffff" : danger ? Theme.err : Theme.text
    readonly property color base: danger ? Theme.err : Theme.accent       // primary + danger: a red button (removals)
    color: primary ? (enabledButton ? (area.containsMouse ? Qt.lighter(base, 1.08) : base) : Theme.track)
                   : (area.containsMouse && enabledButton ? Theme.hover : Theme.surface)
    border.width: primary ? 0 : 1
    border.color: Theme.border
    Row {
        id: row
        anchors.centerIn: parent
        spacing: 7
        Icon { id: iconItem; visible: root.icon !== ""; name: root.icon; color: root.fg; anchors.verticalCenter: parent.verticalCenter }
        Text {
            id: label
            elide: Text.ElideRight
            width: root.maxWidth > 0 ? Math.min(implicitWidth, Math.max(24, root.maxWidth - 28 - (root.icon !== "" ? iconItem.width + row.spacing : 0))) : implicitWidth
            textFormat: Text.PlainText
            text: root.text; color: root.fg; font.pixelSize: 13; font.bold: true
            anchors.verticalCenter: parent.verticalCenter
        }
    }
    MouseArea {
        id: area
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: root.enabledButton ? Qt.PointingHandCursor : Qt.ArrowCursor
        onClicked: if (root.enabledButton) root.clicked()
    }
    Tip { text: root.tip || (root.cut ? root.text : ""); shown: area.containsMouse }
}
