import QtQuick
import QtQuick.Controls.Basic
import "."

// Install options (R4.9): shown on an app's first install when the release offers both
// portable and system-package files, a Windows .exe AppKata can't classify, or, on Linux, package
// channels (Flathub, the distribution; R16.3). The answer is saved for updates. Also opens from the
// App Detail ⋯ menu ("Install options…").
Dialog {
    id: root
    property var plan: ({})
    property int sel: 0
    // "portable" | "installer": the answer to "This file is" for the card shown, an .exe nothing classifies or one
    // the user answered before (`answered`), whose kept answer it starts at, to keep or to change (R4.9.2's "You
    // can change this later"). Only a card nothing classifies was asked about, and a kept answer made its card
    // "portable" or "system", so a wrong answer had no way back (pass 4 of #1096's review, P4-2).
    property string exeAs: ""
    property var exePicked: ({})       // what was picked in this opening, by the card's file
    readonly property bool asksExe: cur.kind === "exe" && !chan && (cur.category === "unknown" || !!cur.answered)
    // what the card shown is, by the answer where it is one the dialog asks about
    readonly property string curCategory: !asksExe ? (cur.category || "") : exeAs === "portable" ? "portable" : exeAs === "installer" ? "system" : "unknown"
    function exeAnswer(c) { return exePicked[c.name] !== undefined ? exePicked[c.name] : c.answered ? (c.exeKind || "") : "" }
    function pickExe(answer) { exePicked[cur.name] = answer; exeAs = answer }       // the row's click
    property bool appMenu: true
    property bool commandLink: true
    property bool stableName: true
    property bool autoUpdate: false     // the app updates itself: a fact AppKata records, not a switch (R4.10)
    property bool change: false        // opened from "Install options…": saves without installing
    property string scope: "me"        // Windows: "me" or "everyone" (R15.4)
    property bool motw: false          // Windows: Mark of the Web (R15.11.1)
    property string sandboxTpl: ""     // the chosen sandbox template (R17.3), "" = follow the plan's default/reviews
    property bool sandboxTouched: false
    // the app's kind (R17.3.3, review 2 F4): "" = as the download shows (an app until it's known), or the
    // user's "gui"/"cli"; an untouched Sandbox card follows it
    property string appKindChoice: ""
    readonly property string effKind: appKindChoice || (plan.kind ? plan.kind.detected : "") || "gui"
    readonly property var kindEntry: sbx && sbx.byKind ? sbx.byKind[effKind] : null
    onEffKindChanged: {     // read the entry here: kindEntry's own binding may not have caught up yet
        const e = sbx && sbx.byKind ? sbx.byKind[effKind] : null
        if (!sandboxTouched && e) sandboxTpl = e.level === "off" ? "off" : e.template
    }
    signal openSandbox(string url, string template)
    // what the Sandbox dialog saved while this card was open: the card follows it (review 2, F10: the card
    // kept its own pick, and Install sent it over what was saved there)
    property var savedSbx: null
    function sandboxSaved(u) {
        if (u !== plan.url) return
        savedSbx = backend.sandboxInfo(u)
        sandboxTouched = false
        sandboxTpl = savedSbx.level === "off" ? "off" : savedSbx.template
    }
    readonly property var sbx: plan.sandbox && plan.sandbox.applicable ? plan.sandbox : null
    readonly property var sbxTplEntry: sbx ? (sbx.templates || []).find(t => t.key === root.sandboxTpl) : null
    readonly property var sbxChips: !sbx ? [] : root.sandboxTpl === "off" ? [["No sandbox", "ban", "warn"]]
                                   : !root.sandboxTouched && root.savedSbx ? root.savedSbx.chips
                                   : !root.sandboxTouched && root.kindEntry ? root.kindEntry.chips
                                   : root.sbxTplEntry ? root.sbxTplEntry.chips : sbx.chips
    readonly property var win: plan.windows || null
    // (the card is read by its place: `cur`, a binding on `sel`, may not have followed yet when this runs)
    onSelChanged: { const c = cands[sel] || ({}); if (c.updatesItself) autoUpdate = true; exeAs = exeAnswer(c) }
    // (`scopesAs`: what the plan says each answer can be installed for; a plan without it has the card's own)
    readonly property var scopes: !win ? [] : asksExe && exeAs !== "" && (cur.scopesAs || {})[exeAs] ? cur.scopesAs[exeAs]
                                  : asksExe && exeAs === "portable" ? ["me", "everyone"] : (cur.scopes || [])
    // The scope the chosen card and answer can be installed for, which Save sends and the footer says: the one
    // clicked where there is a choice, the only one where there is one, and for an installer that decides for
    // itself (none to ask) the plan's, which is what is installed. `scope` was sent there, and it is set only at
    // opening and by a click: one clicked under "A portable program" was still sent after the answer went back to
    // "An installer", so Save reinstalled the installed version for a change the user didn't make, and the footer
    // said "Saving reinstalls it for everyone" of an installer that can't be asked (pass 5 of #1096's review, P5-4).
    readonly property string scopeAsked: !win ? "" : scopes.length > 1 ? scope : scopes.length === 1 ? scopes[0]
                                         : ((plan.windows || {}).scope || scope)
    readonly property var cands: plan.cards || (plan.candidates || []).map(c => Object.assign({ channel: "release" }, c))
    readonly property bool chan: cur.channel === "flatpak" || cur.channel === "package"
    property string updates: "system"       // who updates a channel install (R16.5.3)
    readonly property bool hasPortable: cands.some(c => c.channel === "release" && c.category === "portable")
    onCurChanged: updates = plan.updates || (cur.updater ? "system" : "appkata")
    readonly property var cur: cands[sel] || ({})
    readonly property bool portableChoice: curCategory === "portable"
    title: (change ? "Install options for " : "Install ") + (plan.name || "") + (change ? "" : " " + (plan.version || ""))
    app: backend.detail(plan.url || "")
    dialogWidth: 680
    function openWith(p, changing) {
        exePicked = ({}); plan = p; change = !!changing; sel = p.chosen || 0; exeAs = exeAnswer(cur)
        appMenu = p.portable ? p.portable.appMenu : true
        commandLink = p.portable ? p.portable.commandLink : true
        stableName = p.portable ? p.portable.stableName : true
        autoUpdate = !!p.autoUpdate
        scope = p.windows ? p.windows.scope || "me" : "me"
        motw = p.windows ? !!p.windows.motw : false
        appKindChoice = p.kind ? p.kind.choice || "" : ""
        sandboxTouched = false
        savedSbx = null
        const ke = p.sandbox && p.sandbox.byKind ? p.sandbox.byKind[effKind] : null
        sandboxTpl = !(p.sandbox && p.sandbox.applicable) ? "" : ke ? (ke.level === "off" ? "off" : ke.template)
                     : (p.sandbox.level === "off" ? "off" : p.sandbox.template)
        if (cur.updatesItself && !p.autoUpdateBy) autoUpdate = true       // Squirrel apps update themselves (R15.7.1)
        updates = p.updates || (cur.updater ? "system" : "appkata")
        open()
    }
    function home(path) { return backend.locations.windows ? (path || "") : (path || "").replace(backend.locations.home, "~") }

    Text {
        // why the dialog asks (R4.9.1). With nothing to ask, as Install options… of most apps has it,
        // it says nothing: it said "AppKata couldn't tell whether…" of every such app
        objectName: "why"; visible: text !== ""
        width: parent.width; wrapMode: Text.WordWrap; color: Theme.text; font.pixelSize: 14
        readonly property var words: ["", "", "two", "three", "four", "five", "six"]
        text: (root.plan.reasons || []).indexOf("channels") >= 0
              ? (root.plan.name || "It") + " can be installed " + (words[root.cands.length] || root.cands.length) + " ways on "
                + (root.plan.os || "this computer") + ". Choose one; updates keep to it."
              : (root.plan.reasons || []).indexOf("both") >= 0
              ? "This release can be installed " + (words[root.cands.length] || root.cands.length) + " ways on " + (root.plan.os || "this computer") + ". Choose one; updates keep to it."
              // a close call (R4.9.1): files of one kind that rank the same, each on a card
              : (root.plan.reasons || []).indexOf("close") >= 0
              ? "Their names don't tell which of this release's files for " + (root.plan.os || "this computer") + " is the one to install. Choose one; updates keep to it."
              : (root.plan.reasons || []).indexOf("exe") >= 0
              ? "Whether this download is a portable program or an installer couldn't be told."
              : ""
    }
    Column {
        width: parent.width; spacing: 8
        Repeater {
            model: root.cands
            Rectangle {
                id: card
                readonly property bool on: index === root.sel
                readonly property var c: modelData
                // (the chosen card of an .exe answered before says what the answer picked now makes of it)
                readonly property string cat: on && root.asksExe && !!c.answered ? root.curCategory : (c.category || "")
                readonly property bool isCh: c.channel === "flatpak" || c.channel === "package"
                // A card that can't be installed here is still shown, and says why (R16.3.4: a Flatpak
                // whose remote isn't Flathub and isn't the user's). It is dimmed and can't be chosen,
                // and Install is off while it is the one chosen (CR1.3-38).
                readonly property string off: c.unavailable || ""
                readonly property real dim: off ? 0.5 : 1
                width: parent.width; height: Math.max(74, cardCol.height + 26); radius: 12
                color: on ? Theme.accentSoft : area.containsMouse ? Theme.hover : Theme.input
                border.width: on ? 2 : 1; border.color: on ? Theme.accent : Theme.border
                MouseArea { id: area; objectName: "cardArea"; anchors.fill: parent; enabled: card.off === ""; hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor; onClicked: root.sel = index }
                Rectangle {     // radio
                    opacity: card.dim
                    x: 16; anchors.verticalCenter: parent.verticalCenter; width: 20; height: 20; radius: 10
                    color: parent.on ? Theme.accent : "transparent"; border.width: parent.on ? 0 : 1.6; border.color: Theme.borderStrong
                    Rectangle { anchors.centerIn: parent; visible: parent.parent.on; width: 8; height: 8; radius: 4; color: "#ffffff" }
                }
                Column {
                    id: cardCol
                    x: 50; anchors.verticalCenter: parent.verticalCenter; width: parent.width - 50 - 80; spacing: 4
                    Row {
                        spacing: 8; opacity: card.dim
                        Text { text: card.c.label || ""; color: Theme.text; font.bold: true; font.pixelSize: 14 }
                        Pill { visible: !card.isCh
                               // a Flatpak bundle is a package for this user alone (R4.2.1, CR1.3-26)
                               objectName: card.on ? "categoryPillOfTheChosen" : "categoryPill"       // (the dialog contract test reads the chosen card's)
                               readonly property bool pkg: card.cat === "system" || card.cat === "peruser"
                               text: card.cat === "portable" ? "Portable" : card.cat === "peruser" ? "Per-user package"
                                     : card.cat === "system" ? "System package" : "Not sure"
                               color: card.cat === "portable" ? Theme.okSoft : pkg ? Theme.track : Theme.warnSoft
                               fg: card.cat === "portable" ? Theme.ok : pkg ? Theme.muted : Theme.warn
                               u: 0.82; anchors.verticalCenter: parent.verticalCenter }
                        Pill { visible: card.c.channel === "flatpak"; text: "Flatpak"; color: Theme.track; fg: Theme.muted; u: 0.82; anchors.verticalCenter: parent.verticalCenter }
                        Pill { visible: card.c.channel === "flatpak" && card.c.verified !== undefined && card.c.verified !== null
                               text: card.c.verified ? "Verified" : "Community"; icon: card.c.verified ? "shieldCheck" : ""
                               color: card.c.verified ? Theme.okSoft : Theme.track; fg: card.c.verified ? Theme.ok : Theme.muted; u: 0.82; anchors.verticalCenter: parent.verticalCenter }
                        Pill { visible: card.c.channel === "package"; text: "System package"; color: Theme.track; fg: Theme.muted; u: 0.82; anchors.verticalCenter: parent.verticalCenter }
                        Pill { visible: card.c.channel === "package" && !!card.c.origin; text: card.c.origin || ""; color: Theme.track; fg: Theme.muted; u: 0.82; anchors.verticalCenter: parent.verticalCenter }
                        Pill { visible: !!card.c.recommended; text: "Recommended"; color: Theme.accentSoft; fg: Theme.accent; u: 0.82; anchors.verticalCenter: parent.verticalCenter }
                    }
                    Text { visible: card.isCh; opacity: card.dim; width: parent.width; elide: Text.ElideRight; color: Theme.faint; font.pixelSize: 12; font.family: Theme.mono
                           text: (card.c.value || "") + (card.c.version ? " · " + card.c.version : "") + (card.c.channel === "package" ? " · " + (card.c.managerName || "") : "") }
                    Text {
                        opacity: card.dim
                        width: parent.width; wrapMode: Text.WordWrap; color: Theme.muted; font.pixelSize: 12
                        text: card.c.channel === "flatpak"
                              ? (card.c.builtFrom ? "Built by Flathub from " + card.c.builtFrom + " · " : "") + "sandboxed · for you only; no admin password"
                              : card.c.channel === "package"
                              ? "Installed for all users with " + (card.c.managerName || "apt") + "; needs your admin password."
                                + (card.c.updater ? " " + (card.c.distro || "The system") + "'s updates keep it current." : " Not updated automatically.")
                              : card.cat === "portable" ? "Runs from your install folder; no admin password. Updates replace the file."
                              : card.cat === "peruser" ? "Installed for you only with " + card.c.manager + "; no admin password."
                              : card.cat === "system" && root.win ? "Installed by its own installer, which Windows lists in Settings → Apps."
                              : card.cat === "system" ? "Installed for all users with " + card.c.manager + (card.c.admin ? "; needs your admin password." : ".")
                              : "A Windows program: either portable or an installer."
                    }
                    Text { visible: !card.isCh; text: card.c.name || ""; color: Theme.faint; font.pixelSize: 11; font.family: Theme.mono; width: parent.width; elide: Text.ElideMiddle }
                    Text {      // how far behind the project (R16.7.2)
                        visible: card.c.channel === "package" && (card.c.behind || 0) > 0
                        text: card.c.behind + " release" + (card.c.behind > 1 ? "s" : "") + " behind the project"; color: Theme.faint; font.pixelSize: 12 }
                    Text {      // who recommends it, who updates it, the link check (R16.1.4, R16.3.2, R16.5.2)
                        visible: text !== ""; width: parent.width; wrapMode: Text.WordWrap; textFormat: Text.StyledText; font.pixelSize: 12; color: Theme.accent
                        text: [card.c.recommendedBy ? "Recommended by " + card.c.recommendedBy : "",
                               card.c.channel === "flatpak" && card.c.updater ? "<font color='" + Theme.warn + "'>" + card.c.updater + " updates Flatpaks automatically</font>" : "",
                               card.c.state === "mismatch" ? "<font color='" + Theme.warn + "'>" + (card.c.via || "The link") + ": " + (card.c.detail || "doesn't match the project") + "</font>" : ""]
                              .filter(x => x).join("  ·  ")
                    }
                    Text { objectName: "unavailable"; visible: card.off !== ""; text: card.off; textFormat: Text.PlainText
                           width: parent.width; wrapMode: Text.WordWrap; color: Theme.warn; font.pixelSize: 12 }
                }
                Text { anchors.right: parent.right; anchors.rightMargin: 16; y: 14; opacity: card.dim
                       text: card.c.size ? Math.round(card.c.size / 1e6) + " MB" : (card.c.sizeText || ""); color: Theme.faint; font.pixelSize: 12 }
            }
        }
    }
    Row {       // an unclassified .exe (R4.2.1), or one answered before, whose answer is the one chosen (R4.9.2)
        objectName: "exeQuestion"
        visible: root.asksExe
        spacing: 10
        Text { text: "This file is"; color: Theme.text; font.pixelSize: 13; anchors.verticalCenter: parent.verticalCenter }
        Repeater {
            model: [["portable", "A portable program"], ["installer", "An installer"]]
            Rectangle {
                height: 30; width: el.implicitWidth + 24; radius: 15
                color: root.exeAs === modelData[0] ? Theme.accentSoft : Theme.surface; border.color: root.exeAs === modelData[0] ? Theme.accent : Theme.border
                Text { id: el; anchors.centerIn: parent; text: modelData[1]; font.bold: true; font.pixelSize: 12; color: root.exeAs === modelData[0] ? Theme.accent : Theme.text }
                MouseArea { objectName: "exeAnswer-" + modelData[0]; anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                            onClicked: root.pickExe(modelData[0]) }
            }
        }
    }
    Rectangle {     // who updates a channel install (R16.5.3)
        visible: root.chan
        width: parent.width; height: updCol.height + 24; radius: 12; color: Theme.input; border.color: Theme.border
        Column {
            id: updCol
            x: 16; y: 12; width: parent.width - 32; spacing: 10
            Text { text: "Updates"; color: Theme.text; font.bold: true; font.pixelSize: 13 }
            Repeater {
                model: root.cur.updater ? [["system", "Let " + root.cur.updater + " update it", "detected: it updates " + (root.cur.channel === "flatpak" ? "Flatpaks" : "packages") + " automatically"],
                                           ["appkata", "AppKata updates it", root.cur.updater + " keeps updating it too; that can't be turned off"]]
                                        : [["appkata", "AppKata updates it", "nothing on this computer updates it automatically"]]
                Row {
                    spacing: 10; width: parent.width
                    Rectangle {
                        id: updRadio
                        width: 20; height: 20; radius: 10; anchors.verticalCenter: parent.verticalCenter
                        color: root.updates === modelData[0] ? Theme.accent : "transparent"; border.width: root.updates === modelData[0] ? 0 : 1.6; border.color: Theme.borderStrong
                        Rectangle { anchors.centerIn: parent; visible: root.updates === modelData[0]; width: 8; height: 8; radius: 4; color: "#ffffff" }
                        MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: root.updates = modelData[0] }
                    }
                    Text { anchors.verticalCenter: parent.verticalCenter; textFormat: Text.StyledText; font.pixelSize: 13; color: Theme.text
                           width: parent.width - updRadio.width - parent.spacing; wrapMode: Text.WordWrap      // R3-22
                           text: "<b>" + modelData[1] + "</b> <font color='" + Theme.muted + "'>— " + modelData[2] + "</font>"
                           MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: root.updates = modelData[0] } }
                }
            }
        }
    }
    Text {
        visible: root.chan && root.hasPortable && !root.change
        text: "Portable options appear when you choose the AppImage."; color: Theme.faint; font.pixelSize: 12
    }
    Rectangle {     // portable options for this app (R4.3.1)
        visible: root.portableChoice && !root.chan
        width: parent.width; height: popts.height + 24; radius: 12; color: Theme.input; border.color: Theme.border
        Column {
            id: popts
            x: 16; y: 12; width: parent.width - 32; spacing: 10
            // paths and names of any length (Windows' are long): the rows wrap, and so do the texts; the
            // command, whose folder is the long part, comes last (review 3, R3-22)
            Row { spacing: 6; width: parent.width
                Icon { id: installsIcon; name: "folder"; size: 14; color: Theme.muted; y: 1 }
                Text { width: parent.width - installsIcon.width - parent.spacing; wrapMode: Text.WrapAtWordBoundaryOrAnywhere
                       text: "Installs to " + (root.win ? (root.scope === "everyone" ? root.win.folderEveryone : root.win.folderMe) + "\\"
                                                         : root.home((root.plan.portable || {}).folder) + "/") + ((root.plan.portable || {}).command || "")
                       color: Theme.muted; font.pixelSize: 12; font.family: Theme.mono } }
            Flow { spacing: 10; width: parent.width
                CheckBox { id: cbMenu; checked: root.appMenu; onToggled: root.appMenu = checked
                    width: Math.min(implicitWidth, parent.width)
                    indicator: Rectangle { y: (parent.height - height) / 2; width: 18; height: 18; radius: 5; color: cbMenu.checked ? Theme.accent : "transparent"; border.width: cbMenu.checked ? 0 : 1.6; border.color: Theme.borderStrong
                        Icon { anchors.centerIn: parent; visible: cbMenu.checked; name: "check"; size: 13; lineWidth: 2.2; color: "#ffffff" } }
                    contentItem: Text { leftPadding: 26; text: "Add to the app menu"; color: Theme.text; font.pixelSize: 13; font.bold: true; verticalAlignment: Text.AlignVCenter; wrapMode: Text.WordWrap } }
                CheckBox { id: cbStable; checked: root.stableName; onToggled: root.stableName = checked
                    width: Math.min(implicitWidth, parent.width)
                    indicator: Rectangle { y: (parent.height - height) / 2; width: 18; height: 18; radius: 5; color: cbStable.checked ? Theme.accent : "transparent"; border.width: cbStable.checked ? 0 : 1.6; border.color: Theme.borderStrong
                        Icon { anchors.centerIn: parent; visible: cbStable.checked; name: "check"; size: 13; lineWidth: 2.2; color: "#ffffff" } }
                    contentItem: Text { leftPadding: 26; text: "Stable name link"; color: Theme.text; font.pixelSize: 13; font.bold: true; verticalAlignment: Text.AlignVCenter; wrapMode: Text.WordWrap } }
                // No command link is made for a name that is a command here already, or one kept for the
                // system's own (R4.3.1.3): the plan says why, and the checkbox is then disabled and
                // unticked, with the reason as its tip. The option itself stays as it was, so the link
                // comes once the name is free. A disabled control gets no hover, so the tip is the
                // item's around it (CR1.9-31: the checkbox could be ticked for a link never made).
                Item {
                    id: cmdItem
                    objectName: "commandLink"
                    readonly property string refusal: (root.plan.portable || {}).commandRefusal || ""
                    readonly property string tip: refusal ? "No command will be added: " + refusal + "." : ""
                    width: Math.min(cbCmd.implicitWidth, parent.width); height: cbCmd.height
                    HoverHandler { id: cmdHover }
                    ToolTip.visible: cmdItem.tip !== "" && cmdHover.hovered; ToolTip.text: cmdItem.tip; ToolTip.delay: 300
                    CheckBox { id: cbCmd; objectName: "commandLinkBox"; enabled: cmdItem.refusal === ""; opacity: enabled ? 1 : 0.5
                        checked: root.commandLink && enabled; onToggled: root.commandLink = checked
                        width: parent.width
                        indicator: Rectangle { y: (parent.height - height) / 2; width: 18; height: 18; radius: 5; color: cbCmd.checked ? Theme.accent : "transparent"; border.width: cbCmd.checked ? 0 : 1.6; border.color: Theme.borderStrong
                            Icon { anchors.centerIn: parent; visible: cbCmd.checked; name: "check"; size: 13; lineWidth: 2.2; color: "#ffffff" } }
                        contentItem: Text { leftPadding: 26; textFormat: Text.StyledText; verticalAlignment: Text.AlignVCenter; font.pixelSize: 13; color: Theme.text
                                            wrapMode: Text.WrapAtWordBoundaryOrAnywhere
                                            text: "<b>Command</b> <tt>" + ((root.plan.portable || {}).command || "") + "</tt> in " + root.home((root.plan.portable || {}).commandDir) } }
                }
            }
            Row { spacing: 10; visible: !!root.plan.kind     // the app's kind (R17.3.3)
                Text { text: "It is"; color: Theme.text; font.pixelSize: 13; font.bold: true; anchors.verticalCenter: parent.verticalCenter }
                Select {
                    objectName: "kindSelect"
                    anchors.verticalCenter: parent.verticalCenter
                    label: root.effKind === "cli" ? "A command-line tool" : "An app with a window"
                    options: [["", root.plan.kind && root.plan.kind.detected ? "As the download shows" : "Decide from the download"],
                              ["gui", "An app with a window"], ["cli", "A command-line tool"]]
                    onPicked: k => { root.appKindChoice = k; if (k) root.appMenu = k === "gui" }
                }
                Text { anchors.verticalCenter: parent.verticalCenter; color: Theme.faint; font.pixelSize: 12
                       text: !root.appKindChoice && root.plan.kind && root.plan.kind.detected ? "from the download"
                             : !root.appKindChoice ? "decided from the download" : "your choice" }
            }
            Text { visible: !!(root.plan.portable || {}).recommendedBy; color: Theme.accent; font.pixelSize: 12
                   text: "Options recommended by " + ((root.plan.portable || {}).recommendedBy || "") }
        }
    }
    Rectangle {     // the Sandbox card (R17.3, C11)
        visible: !!root.sbx && root.portableChoice && !root.chan
        width: parent.width; height: sbxCol.height + 24; radius: 12; color: Theme.input; border.color: Theme.border
        Column {
            id: sbxCol
            x: 16; y: 12; width: parent.width - 32; spacing: 10
            Row { spacing: 10
                Icon { name: "shield"; size: 15; color: Theme.muted; anchors.verticalCenter: parent.verticalCenter }
                Text { text: "Sandbox"; color: Theme.text; font.bold: true; font.pixelSize: 13; anchors.verticalCenter: parent.verticalCenter }
                Select {
                    objectName: "sandboxSelect"                  // the dialog contract test picks through it
                    anchors.verticalCenter: parent.verticalCenter
                    icon: root.sandboxTpl === "off" ? "ban" : "shieldCheck"
                    label: (function () { const t = root.sbxTplEntry; return t ? t.label : root.sandboxTpl === "off" ? "Off" : "Custom" })()
                    options: ((root.sbx ? root.sbx.templates : []) || []).map(t => [t.key, t.label]).concat([["off", "Off (no sandbox)"]])
                    onPicked: k => { root.sandboxTpl = k; root.sandboxTouched = true }
                }
                Text { visible: !!root.sbx && root.sbx.source === "reviews" && !!root.sbx.recommendedBy && !root.sandboxTouched
                       text: "suggested by " + (root.sbx ? root.sbx.recommendedBy : ""); color: Theme.accent; font.pixelSize: 12
                       anchors.verticalCenter: parent.verticalCenter }
            }
            Text {      // a review's Off is a suggestion, applied only by the user's click (R17.3.2, review 2 F8)
                visible: !!root.sbx && !!root.sbx.suggestsOff && root.sandboxTpl !== "off"
                width: parent.width; wrapMode: Text.WordWrap; color: Theme.accent; font.pixelSize: 12; objectName: "useTheirsOff"
                text: (root.sbx && root.sbx.recommendedBy ? root.sbx.recommendedBy : "A reviewer") + " suggests running it with no sandbox. Use theirs"
                MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                            onClicked: { root.sandboxTpl = "off"; root.sandboxTouched = true } }
            }
            Flow {
                width: parent.width; spacing: 6
                Repeater {
                    model: root.sbxChips
                    Pill { text: modelData[0]; icon: modelData[1]; u: 0.86
                           color: modelData[2] === "ok" ? Theme.okSoft : modelData[2] === "warn" ? Theme.warnSoft : Theme.track
                           fg: modelData[2] === "ok" ? Theme.ok : modelData[2] === "warn" ? Theme.warn : Theme.muted }
                }
            }
            Text { visible: !!root.sbx && !!root.sbx.appImage && root.sandboxTpl !== "off" && (root.sbx.extractMb || 0) > 0
                   color: Theme.faint; font.pixelSize: 12
                   text: "Unpacking the AppImage for the sandbox adds about " + (root.sbx ? root.sbx.extractMb : 0) + " MB on disk." }
            Text { // not where Install options says when the choice takes effect (below): saving there asks nothing
                   visible: !!root.sbx && root.sbx.support && root.sbx.support.status === "setup-needed" && root.sandboxTpl !== "off" && !notYetTxt.visible
                   width: parent.width; wrapMode: Text.WordWrap; color: Theme.warn; font.pixelSize: 12
                   text: root.sbx && root.sbx.support && root.sbx.support.declined
                         ? "This system needs a one-time setup before the sandbox can run; until then the app runs unsandboxed. Set it up in Settings → Sandbox."
                         : "This system needs a one-time setup before the sandbox can run; installing asks whether to set it up now." }
            Text {     // Install options on an installed app that runs unsandboxed (R17.13, review 2 F13)
                visible: !!root.sbx && !!root.sbx.freshWarning && root.change && root.sandboxTouched && root.sandboxTpl !== "off"
                width: parent.width; wrapMode: Text.WordWrap; color: Theme.warn; font.pixelSize: 12
                text: root.sbx ? root.sbx.freshWarning || "" : "" }
            Text {     // and where Save can't sandbox it yet, when the choice takes effect and why (R17.13; #689's review, P4-B7)
                id: notYetTxt; objectName: "notYet"
                visible: !!root.sbx && !!root.sbx.notYet && root.change && root.sandboxTouched && root.sandboxTpl !== "off"
                width: parent.width; wrapMode: Text.WordWrap; color: Theme.warn; font.pixelSize: 12
                text: root.sbx ? root.sbx.notYet || "" : "" }
            Text {     // a template made for a folder the user picks, with none yet (R17.3, review 2 F10)
                visible: !!root.sbxTplEntry && !!root.sbxTplEntry.folder && root.sandboxTpl !== "off"
                         && root.sbxChips.some(c => c[0] === "No folder yet")
                width: parent.width; wrapMode: Text.WordWrap; color: Theme.text; font.pixelSize: 12
                text: (root.sbxTplEntry ? root.sbxTplEntry.label : "") + " works on a folder you pick. <a href='#'>Pick its folder…</a>"
                textFormat: Text.StyledText; linkColor: Theme.accent
                onLinkActivated: root.openSandbox(root.plan.url, root.sandboxTouched ? root.sandboxTpl : "")
            }
            Row { spacing: 14
                Text { text: "Customize…"; color: Theme.accent; font.bold: true; font.pixelSize: 12
                       MouseArea { anchors.fill: parent; anchors.margins: -4; cursorShape: Qt.PointingHandCursor
                                   onClicked: root.openSandbox(root.plan.url, root.sandboxTouched ? root.sandboxTpl : "") } }
            }
        }
    }
    Rectangle {     // who it's for, on Windows (R15.4)
        visible: !!root.win
        width: parent.width; height: scopeCol.height + 24; radius: 12; color: Theme.input; border.color: Theme.border
        Column {
            id: scopeCol
            x: 16; y: 12; width: parent.width - 32; spacing: 8
            Row {
                spacing: 10
                Text { text: "Install for"; color: Theme.text; font.bold: true; font.pixelSize: 13; anchors.verticalCenter: parent.verticalCenter }
                Repeater {
                    model: root.scopes.length > 1 ? [["me", "Just me"], ["everyone", "Everyone on this computer"]] : []
                    Rectangle {
                        height: 30; width: sl.implicitWidth + 24; radius: 15
                        color: root.scope === modelData[0] ? Theme.accentSoft : Theme.surface; border.color: root.scope === modelData[0] ? Theme.accent : Theme.border
                        Text { id: sl; anchors.centerIn: parent; text: modelData[1]; font.bold: true; font.pixelSize: 12; color: root.scope === modelData[0] ? Theme.accent : Theme.text }
                        MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: root.scope = modelData[0] }
                    }
                }
                Text { visible: root.scopes.length <= 1; anchors.verticalCenter: parent.verticalCenter; color: Theme.muted; font.pixelSize: 13
                       text: root.scopes.length === 1 ? (root.scopes[0] === "everyone" ? "Everyone: this installer installs for everyone"
                                                                                        : "Just me: this installer installs only for you")
                                                      : "This installer decides who it's for" }
            }
            Text { width: parent.width; wrapMode: Text.WordWrap; color: Theme.muted; font.pixelSize: 12
                   text: (root.scopes.length === 1 ? root.scopes[0] === "everyone" : root.scope === "everyone" && root.scopes.length > 1)
                         ? "Every account on this computer can use it. Windows asks for administrator rights" + (root.portableChoice ? " once, for the Start-menu shortcut." : " when it installs.")
                         : "Only you can use it. No administrator rights are needed."
                           + (root.portableChoice || root.scopes.length <= 1 ? "" : " An installer that installs only for everyone still asks for them.") }
        }
    }
    Rectangle {     // Mark of the Web, in Install options (R15.11.1)
        visible: !!root.win && root.change
        width: parent.width; height: motwCol.height + 24; radius: 12; color: Theme.input; border.color: Theme.border
        Column {
            id: motwCol
            x: 16; y: 12; width: parent.width - 32; spacing: 6
            CheckBox { id: cbMotw; checked: root.motw; onToggled: root.motw = checked
                indicator: Rectangle { y: (parent.height - height) / 2; width: 18; height: 18; radius: 5; color: cbMotw.checked ? Theme.accent : "transparent"; border.width: cbMotw.checked ? 0 : 1.6; border.color: Theme.borderStrong
                    Icon { anchors.centerIn: parent; visible: cbMotw.checked; name: "check"; size: 13; lineWidth: 2.2; color: "#ffffff" } }
                contentItem: Text { leftPadding: 26; text: "Mark downloads as from the internet"; color: Theme.text; font.pixelSize: 13; font.bold: true; verticalAlignment: Text.AlignVCenter } }
            Text { width: parent.width; wrapMode: Text.WordWrap; color: Theme.muted; font.pixelSize: 12
                   text: "Windows SmartScreen then checks this app's installers and programs, as it does a browser download." }
        }
    }
    Rectangle {     // R4.10.3
        visible: !root.chan
        width: parent.width; height: auCol.height + 24; radius: 12; color: Theme.input; border.color: Theme.border
        Column {
            id: auCol
            x: 16; y: 12; width: parent.width - 32; spacing: 6
            CheckBox { id: cbAuto; checked: root.autoUpdate; onToggled: root.autoUpdate = checked
                indicator: Rectangle { y: (parent.height - height) / 2; width: 18; height: 18; radius: 5; color: cbAuto.checked ? Theme.accent : "transparent"; border.width: cbAuto.checked ? 0 : 1.6; border.color: Theme.borderStrong
                    Icon { anchors.centerIn: parent; visible: cbAuto.checked; name: "check"; size: 13; lineWidth: 2.2; color: "#ffffff" } }
                contentItem: Text { leftPadding: 26; text: "This app updates itself"; color: Theme.text; font.pixelSize: 13; font.bold: true; verticalAlignment: Text.AlignVCenter } }
            Text { width: parent.width; wrapMode: Text.WordWrap; color: Theme.muted; font.pixelSize: 12
                   text: "It is installed and its new releases are shown, but updating is left to the app. An app's own updater can't be turned off."
                         + (root.sbx && root.sandboxTpl !== "off" ? " While it runs sandboxed it can't update itself, so its updates are installed for it." : "") }
            Text { visible: !!root.plan.autoUpdateBy && root.plan.autoUpdateBy !== "you"; color: Theme.accent; font.pixelSize: 12
                   text: (root.plan.autoUpdateBy || "") + " says it updates itself" }
        }
    }
    footerLeft: Text { width: 280; wrapMode: Text.WordWrap; color: Theme.faint; font.pixelSize: 12
                       objectName: "footerSays"
                       text: root.change ? (root.win && root.plan.windows && root.scopeAsked !== root.plan.windows.scope && backend.detail(root.plan.url).installed
                                            ? "Saving reinstalls it for " + (root.scopeAsked === "everyone" ? "everyone." : "you only.")
                                            : root.sandboxTouched ? "The sandbox applies the next time it starts; the rest from the next update."
                                            : "Applies from the next update.")
                                         : "You can change this later from the app's ⋯ menu." }
    footer: [
        FButton { text: "Cancel"; onClicked: root.close() },
        FButton {
            objectName: "save"                                   // the dialog contract test presses it
            text: root.change ? "Save" : "Install"; icon: root.change ? "" : "download"; primary: true
            enabledButton: root.curCategory !== "unknown" && !root.cur.unavailable
            onClicked: {
                const c = root.cur
                if (root.chan) {      // a package channel (R16.3)
                    const dflt = c.updater ? "system" : "appkata"
                    backend.installWith(root.plan.url, { channel: c.channel, label: c.label, option: c,
                                                         updates: root.updates === dflt && !root.plan.updates ? "" : root.updates,
                                                         install: !root.change })
                    root.close()
                    return
                }
                // `file`: the card's own file, which the install takes (R4.9.2). Its kind alone names
                // the first of a release's two .exe cards, the portable one's (CR1 #792)
                backend.installWith(root.plan.url, { kind: c.kind, file: c.name, label: c.label, category: root.portableChoice ? "portable" : c.category === "peruser" ? "peruser" : "system",
                                                     exeKind: c.kind === "exe" ? (root.asksExe ? root.exeAs : c.exeKind) : "",
                                                     // `asked`: the .exe is one the user was asked about, so `exeKind` is their
                                                     // own answer, the one kept with the app (R4.9.3). `category` can't say it:
                                                     // it is what the answer made of the card, "portable" or "system"
                                                     // (or one whose card shows the answer they gave before, `answered`,
                                                     // kept or changed in the same row)
                                                     asked: root.asksExe,
                                                     appMenu: root.appMenu, commandLink: root.commandLink, stableName: root.stableName,
                                                     autoUpdate: root.autoUpdate,
                                                     scope: root.win ? root.scopeAsked : undefined,
                                                     motw: root.win ? root.motw : undefined,
                                                     sandbox: root.sandboxTouched ? (root.sandboxTpl === "off" ? { template: "off" } : { template: root.sandboxTpl, overrides: {} }) : undefined,
                                                     cliKind: root.sbx ? root.appKindChoice : undefined,
                                                     install: !root.change })
                root.close()
            }
        }
    ]
}
