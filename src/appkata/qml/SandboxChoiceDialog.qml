import QtQuick
import QtQuick.Controls.Basic
import "."

// "Sandbox settings": which sandbox settings the install dialog's Sandbox card takes, chosen among whole sets while
// that dialog is open (R4.9.2; the owner's walk thru of Jan 1, item 5, in place of two questions). A card for each
// set, drawn as the install dialog's channel cards are (ChoiceCard), each with its title and its whole set as the
// Sandbox card's own chips (GrantChips): "Your current settings" first, then what a Trust recommends. Picking a card
// that isn't the current settings opens "What changes" under the cards: what it adds to the current settings and
// removes from them, as chips again, a group with nothing in it left out.
//
// No card is chosen as it opens, and OK is off until one is. The close button and Escape keep the current settings:
// closing declines. It changes nothing by itself (nothing does until the install dialog's own Install or Save), so
// it is one of that dialog's controls and has no Cancel.
//   ask(cards, labels)   cards: [{key, title, chips, adds, removes}], the first the current settings; labels:
//                        {changes, adds, removes}, the panel's words (the backend makes every word from its code)
//   chose(key)           OK was pressed on the card of that key, or the dialog was closed: the first card's key
// A title names a Trust and a chip a folder, which are a file's own words: every item draws them as text.
Dialog {
    id: root
    property var cards: []
    property var labels: ({})
    property int sel: -1                // the card picked, by its place; -1 while none is
    property string ended: ""           // how this asking ended: "" (still open), "chose" or "left"
    readonly property var picked: sel >= 0 && sel < cards.length ? cards[sel] : null
    readonly property var groups: !picked || sel === 0 ? []
                                  : [[labels.adds || "", picked.adds || []], [labels.removes || "", picked.removes || []]].filter(g => g[1].length > 0)
    signal chose(string key)
    title: "Sandbox settings"
    dialogWidth: 620
    function ask(found, words) {
        cards = found || []; labels = words || ({}); sel = -1; ended = ""
        if (!opened) open()
    }
    function end(key) {
        ended = "chose"
        close()
        chose(key)
    }
    // closed by the asker, whose choice it no longer is (another plan is shown, or its dialog closed): nothing chosen
    function leave() {
        if (!opened) return
        ended = "left"
        close()
    }
    // the close button, or Escape: the current settings
    onClosed: if (ended === "" && cards.length > 0) { ended = "chose"; chose(cards[0].key) }
    Column {
        objectName: "sandboxCards"
        width: parent.width; spacing: 8
        Repeater {
            model: root.cards
            ChoiceCard {
                objectName: "sandboxCard-" + modelData.key
                width: parent.width; rightRoom: 16
                on: index === root.sel
                onClicked: root.sel = index
                // (broken inside a word too: a Trust's name may be one word longer than the dialog, P4-12)
                Text { objectName: "sandboxCardTitle"; textFormat: Text.PlainText; text: modelData.title || ""
                       width: parent.width; wrapMode: Text.WrapAtWordBoundaryOrAnywhere
                       color: Theme.text; font.bold: true; font.pixelSize: 14; bottomPadding: 4 }
                GrantChips { objectName: "sandboxCardChips"; width: parent.width; chips: modelData.chips || [] }
            }
        }
    }
    Column {
        objectName: "whatChanges"
        visible: root.groups.length > 0
        width: parent.width; spacing: 10
        Text { objectName: "whatChangesLabel"; textFormat: Text.PlainText; text: root.labels.changes || ""
               color: Theme.text; font.pixelSize: 13; font.bold: true }
        Repeater {
            model: root.groups
            Column {
                objectName: "changesGroup"
                width: parent.width; spacing: 6
                Text { objectName: "changesGroupLabel"; textFormat: Text.PlainText; text: modelData[0]
                       color: Theme.muted; font.pixelSize: 12; font.bold: true }
                GrantChips { objectName: "changesGroupChips"; width: parent.width; chips: modelData[1] }
            }
        }
    }
    footer: [
        FButton {
            objectName: "sandboxOk"
            text: "OK"; primary: true
            enabledButton: !!root.picked
            onClicked: if (root.picked) root.end(root.picked.key)
        }
    ]
}
