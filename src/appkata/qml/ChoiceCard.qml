import QtQuick
import "."

// One of a dialog's cards to choose between: a radio, what the card says (its children, in a column), and the
// chosen one's own color and border. The one drawing of a card for the install dialog's channel cards (R4.9.2,
// R16.3) and for the cards of its Sandbox settings dialog, which are drawn as those are (the owner's walk thru of
// Jan 1, item 5).
//   on         this card is the one chosen
//   off        why it can't be chosen, "" where it can: it is dimmed then, and a click does nothing (its words
//              are the card's own to show)
//   dim        the opacity of what a card that can't be chosen shows
//   corner     words at the card's top right (a download's size), in the `rightRoom` the column leaves there
//   clicked()  the card was clicked, where it can be chosen
Rectangle {
    id: card
    property bool on: false
    property string off: ""
    property string corner: ""
    property real rightRoom: 80        // what the column leaves at the card's right, for the corner's words
    readonly property real dim: off ? 0.5 : 1
    default property alias content: cardCol.data
    signal clicked()
    height: Math.max(74, cardCol.height + 26); radius: 12
    color: on ? Theme.accentSoft : area.containsMouse ? Theme.hover : Theme.input
    border.width: on ? 2 : 1; border.color: on ? Theme.accent : Theme.border
    MouseArea { id: area; objectName: "cardArea"; anchors.fill: parent; enabled: card.off === ""; hoverEnabled: true
                cursorShape: Qt.PointingHandCursor; onClicked: card.clicked() }
    Rectangle {     // radio
        objectName: "cardRadio"
        opacity: card.dim
        x: 16; anchors.verticalCenter: parent.verticalCenter; width: 20; height: 20; radius: 10
        color: card.on ? Theme.accent : "transparent"; border.width: card.on ? 0 : 1.6; border.color: Theme.borderStrong
        Rectangle { anchors.centerIn: parent; visible: card.on; width: 8; height: 8; radius: 4; color: "#ffffff" }
    }
    Column {
        id: cardCol
        x: 50; anchors.verticalCenter: parent.verticalCenter; width: parent.width - 50 - card.rightRoom; spacing: 4
    }
    Text { textFormat: Text.PlainText; visible: card.corner !== ""; anchors.right: parent.right; anchors.rightMargin: 16; y: 14; opacity: card.dim
           text: card.corner; color: Theme.faint; font.pixelSize: 12 }
}
