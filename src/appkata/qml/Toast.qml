import QtQuick
import "."

Rectangle {
    id: root
    property string kind: "info"
    // one that stays until it is closed, for what was kept to be said (R2.11.5), where another hides by itself
    property bool stays: false
    // what it says, and how many more were kept and not said (R5.5.1): the count is written after the message, "(+N more)",
    // as a link in the text's own colour, underlined so that it shows on the red of an error too
    property string message: ""
    property int more: 0
    readonly property string text: message + (more > 0 ? " (+" + more + " more)" : "")
    readonly property alias hiding: hide.running
    readonly property color ink: kind === "error" ? "#ffffff" : Theme.tipFg
    property bool up: false
    // A press on the text gives it the keyboard, so that Ctrl+C copies what is selected. When the toast goes, by its x,
    // its link or its timer, the keyboard goes back to the item that had it before the press, or the keys typed next
    // would be the hidden text's. `before` is the window's last item with the keyboard that is no toast's text: with
    // two toasts' texts pressed in turn it is still the item before both.
    property Item before: null
    onUpChanged: if (!up) giveBack()
    function giveBack() {
        if (!label.activeFocus) return
        if (before && before.visible && before.enabled) before.forceActiveFocus()
        else label.focus = false                // the item is gone or hidden: nothing to give the keyboard to
    }
    Connections {
        target: root.Window.window
        function onActiveFocusItemChanged() {
            var item = root.Window.window.activeFocusItem
            if (item && !item.toastText) root.before = item
        }
    }
    // told when it is closed, by its x or by its link: until then a newer kept message only adds to the count of one
    // that stays (R5.5.1)
    signal closed()
    // the count's link was clicked: the window shows the App log, and the toast closes as by its x
    signal moreClicked()
    function show(k, text, n) { kind = k; message = text; more = n || 0; label.deselect(); up = true; hold() }
    function close() { up = false; hide.stop(); label.deselect(); closed() }
    // One that hides by itself waits while the pointer is over it, so its text can be selected and its x reached, and
    // its time starts again when the pointer leaves
    function hold() { if (!up || stays || over.hovered) hide.stop(); else hide.restart() }
    // a message is text, whatever is in it (an app's name, a server's answer): only the count's link is markup
    function plain(t) { return t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;") }
    readonly property real line: label.contentHeight / Math.max(1, label.lineCount)
    anchors.horizontalCenter: parent.horizontalCenter
    anchors.bottom: parent.bottom; anchors.bottomMargin: 28
    // as wide as its text up to the window's width less 80, where the text wraps and the toast grows taller with it
    width: Math.min(parent.width - 80, label.implicitWidth + sign.width + shut.width + 56)
    height: Math.max(44, label.height + 26); radius: 12
    color: kind === "error" ? Theme.err : Theme.tipBg
    opacity: up ? 1 : 0
    visible: opacity > 0
    Behavior on opacity { NumberAnimation { duration: 180 } }
    Timer { id: hide; interval: 4500; onTriggered: root.up = false }
    HoverHandler { id: over; onHoveredChanged: root.hold() }
    MouseArea { anchors.fill: parent }      // a click on the toast is not one on what is under it, and closes nothing
    // the icons are beside the first line: in the middle of a toast of one line, at the top of one that wraps
    Icon { id: sign; x: 18; y: label.y + (root.line - height) / 2; name: root.kind === "error" ? "warn" : "info"; color: root.ink }
    TextEdit {
        id: label; objectName: "label"
        readonly property bool toastText: true
        x: sign.x + sign.width + 10; y: (root.height - height) / 2
        width: Math.min(implicitWidth, root.parent.width - 80 - sign.width - shut.width - 56)
        readOnly: true; selectByMouse: true; wrapMode: TextEdit.Wrap
        textFormat: TextEdit.RichText
        text: "<span style=\"white-space: pre-wrap\">" + root.plain(root.message) + "</span>"
              + (root.more > 0 ? " <a href=\"log\" style=\"color: " + root.ink + "; text-decoration: underline\">(+" + root.more + " more)</a>" : "")
        color: root.ink; selectionColor: Theme.accent; selectedTextColor: "#ffffff"
        font.pixelSize: 13; font.bold: true
        onLinkActivated: { root.moreClicked(); root.close() }
        MouseArea { objectName: "pointer"; anchors.fill: parent; acceptedButtons: Qt.NoButton; cursorShape: label.hoveredLink ? Qt.PointingHandCursor : Qt.IBeamCursor }
    }
    Icon {
        id: shut; objectName: "close"
        x: root.width - 18 - width; y: sign.y; name: "x"; color: root.ink
        MouseArea { anchors.fill: parent; anchors.margins: -8; cursorShape: Qt.PointingHandCursor; onClicked: root.close() }
    }
}
