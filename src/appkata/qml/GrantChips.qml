import QtQuick
import "."

// A sandbox's grants as chips (R17.3): each [label, icon, tone] as the backend makes them (sandbox.summary_chips),
// tone "ok", "warn" or "track". The one drawing of them for the install dialog's Sandbox card and for the groups of
// its questions ("Adds", "Removes", R4.9.2), so a question shows a grant as the card would (the owner's decision,
// #1161). A chip may name a folder, whose path is as long as it is: the chip keeps to the width given here, cut in
// the middle, with the whole of it as its tip (a question's lines of text wrapped, #1107's review, P4-12).
Flow {
    id: root
    property var chips: []
    spacing: 6
    Repeater {
        model: root.chips
        Pill {
            objectName: "grantChip"
            text: modelData[0]; icon: modelData[1]; u: 0.86
            maxWidth: root.width; tip: cut ? modelData[0] : ""
            color: modelData[2] === "ok" ? Theme.okSoft : modelData[2] === "warn" ? Theme.warnSoft : Theme.track
            fg: modelData[2] === "ok" ? Theme.ok : modelData[2] === "warn" ? Theme.warn : Theme.muted
        }
    }
}
