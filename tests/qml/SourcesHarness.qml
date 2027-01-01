import QtQuick
import QtQuick.Controls.Basic
import "../../src/appkata/qml"

// The Sources perspective's own pieces, for tests/test_qml_slots.py: a Source's row, and the Add
// source and Add trust dialogs (CR1 #512: no harness loaded the two dialogs), the real QML driven
// offscreen against a real Backend.
ApplicationWindow {
    id: win
    width: 1100; height: 900; visible: true
    property var src: ({})
    SourceRow { objectName: "row"; width: 900; src: win.src }
    AddSourceDialog { objectName: "addSource" }
    AddTrustDialog { objectName: "addTrust" }
}
