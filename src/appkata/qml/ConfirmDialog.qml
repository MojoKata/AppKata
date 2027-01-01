import QtQuick
import QtQuick.Controls.Basic
import "."

// Confirmations (R5.8): every removal, trusting a new signer, and quitting during an
// install. Cancel plus a button named for the action. ask(kind, args):
//   uninstall {url} · removeVersion {url, version} · removeTrust {id} · removeAuthority {trust, fp, name}
//   trustSigner / ignoreSigner {trust, fp, name, trustName} · removeToken {host} · removeRelay {relay} · quit {}
//   inUse {url, name, action, version, programs}: Windows can't change a running app (R15.9)
//   msvcrt {url, name, older}: install Microsoft's Visual C++ run-time (R15.18.3); older: the one here is older than the app needs
//   flathub {url, name, option, updates}: add the Flathub remote before the first Flatpak (R16.3.4), or for a release's
//     Flatpak bundle that gets its runtime from it (R4.3.2), whose install ends with its error when the answer isn't Add Flathub
//   plan {url, name, action, lines, refused, option, updates}: a package plan that changes other packages (R16.3.5, R16.4.3)
//   sandboxSetup {url, name, version, choice, ...}: the sandbox's first need, the one-time system setup (R17.10)
Dialog {
    id: root
    property string kind: "uninstall"
    property var args: ({})
    property var a: ({})            // the app, for app kinds
    property var t: ({})            // what removing a Trust affects
    property bool deleteSandboxHome: false
    property bool answered: false   // the action's own button was pressed: ended any other way, "Add Flathub?" was answered no
    property bool asking: false     // a question is up that hasn't ended (ended())
    readonly property var sbx: (a.sandbox && a.sandbox.applicable && a.sandbox.installed && a.sandbox.level !== "off") ? a.sandbox : null
    // its private home, at any level: one kept after the app was switched Off is offered too (R17.14;
    // review 2's nit: only a sandboxed app's was, so an Off app's home stayed behind, orphaned)
    readonly property var homeOf: (a.sandbox && a.sandbox.applicable && a.sandbox.installed && (a.sandbox.level !== "off" || a.sandbox.hasHome))
                                  ? a.sandbox : null
    readonly property var texts: ({
        uninstall: ["Uninstall " + (a.name || "") + "?", "Uninstall", "trash", true,
                    (a.name || "") + " " + (a.installed || "") + " will be removed. Your settings and documents in your home folder are kept"
                    + (sbx ? ", and the folders you let it use." : ".")],
        removeVersion: ["Remove " + (a.name || "") + " " + (args.version || "") + "?", "Remove version", "trash", true,
                        "This kept version will be deleted. You can still download it again from the list of versions."],
        removeTrust: ["Remove " + (t.name || "") + "?", "Remove trust", "trash", true,
                      "Its " + (t.apps || 0) + " reviews leave your Catalog, and its Authorities are removed with it."],
        removeAuthority: ["Remove " + (args.name || "") + "?", "Remove authority", "trash", true,
                          "Changes signed only by this key will no longer be accepted for " + (args.trustName || "this Trust") + "."],
        trustSigner: ["Trust " + (args.name || "this signer") + "?", "Trust signer", "shieldCheck", false,
                      "Their signed changes to " + (args.trustName || "this Trust") + " will be accepted, including the ones waiting now."],
        ignoreSigner: ["Ignore " + (args.name || "this signer") + "?", "Ignore", "ban", true,
                       "The changes they signed stay unapplied. If they sign again, you are asked again."],
        removeToken: ["Remove the token for " + (args.host || "") + "?", "Remove token", "trash", true,
                      (args.host || "The host") + " will be used without a token, with its lower rate limit."],
        removeRelay: ["Remove " + (args.relay || "") + "?", "Remove relay", "trash", true,
                      "Explore will stop searching this relay for ngit repositories."],
        inUse: ["Close " + (args.name || "the app") + " to continue", "Try again", "refresh", false,
                (args.name || "The app") + " is running" + ((args.programs || []).length ? " (" + args.programs.join(", ") + ")" : "")
                + ". Windows can't replace or remove a running program's files. Close it, then try again."],
        msvcrt: ["Install the Visual C++ run-time?", "Install run-time", "download", false,
                 (args.name || "This app") + " needs the Microsoft Visual C++ Run-time, "
                 + (args.older ? "and the one on this computer is older than it needs. The latest is downloaded"
                               : "which isn't on this computer. It is downloaded")
                 + " from Microsoft and installed for every account on this computer, so Windows asks for administrator rights once."],
        perms: ["Update " + (a.name || "") + "?", "Update", "update", false,
                (a.name || "The app") + " " + (a.updateTo || "") + " asks for more than the version you have: "
                + (a.ch ? (a.ch.addedPerms || []).join(", ") : "") + ". Reviews were given for what it could do before."],
        flathub: ["Add Flathub?", "Add Flathub", "download", false,
                  (args.name || "This app") + " comes from Flathub, which isn't set up for your account yet. It is added for you only"
                  + " (flatpak remote-add --user flathub), then the app is installed. No admin password is needed."],
        plan: args.refused
              ? ["Can't " + (args.action === "uninstall" ? "uninstall " : "install ") + (args.name || "the app"), "", "", false,
                 "What this computer needs to run is never changed:"]
              : [(args.action === "uninstall" ? "Uninstall " : args.action === "update" ? "Update " : "Install ") + (args.name || "") + "?",
                 args.action === "uninstall" ? "Uninstall" : args.action === "update" ? "Update" : "Install",
                 args.action === "uninstall" ? "trash" : "download", true,
                 (args.action === "uninstall" ? "Removing it also changes other packages on this computer:" : "This also changes other packages on this computer:")],
        sandboxSetup: ["Set up the sandbox?", "Set up now", "shieldCheck", false,
                       (args.name || "This app") + " runs in a sandbox, but this system blocks it until a one-time setup, which asks for"
                       + " your password once. The setup lets programs use bubblewrap to create user namespaces again, which this system"
                       + " otherwise restricts. Not now installs it to run unsandboxed, and this isn't asked again; Settings → Sandbox"
                       + " can set it up later." + (args.waitingNote ? " " + args.waitingNote : "")],
        // asked by Quit, and by what quits AppKata on its way: Restart AppKata, Install AppKata (args.then; R1.7.3)
        quit: ["Quit while installing?", args.then === "restart" ? "Restart AppKata" : args.then === "installSelf" ? "Install and restart" : "Quit AppKata",
               args.then ? "refresh" : "power", true,
               "A download is stopped, and picks up where it left off the next time you install or update. An install that has"
               + " already started can't be stopped: it is finished first" + (args.then ? "" : ", with the window closed") + ", and the "
               + (args.then ? "restart" : "quit") + " follows when it ends."] })
    readonly property var cur: texts[kind] || ["", "", "", false, ""]
    title: cur[0]
    app: ["uninstall", "removeVersion", "inUse", "msvcrt", "flathub", "plan", "perms", "sandboxSetup"].indexOf(kind) >= 0 ? a : null
    dialogWidth: kind === "removeTrust" && (t.alone || []).length > 0 ? 600 : 500
    // Every way a question ends comes here, and each question once: the dialog closed (its action's button, Cancel, the x, Esc), or
    // another question asked while it is up, which takes its place in this one dialog without closing it. "Add Flathub?" that ends
    // without its answer tells the backend, which owes a release's Flatpak bundle its install's error (R4.3.2). Only closing told
    // it, so a bundle's refusal was never said when a plan, a running app, the sandbox's setup, another app's question or the
    // quit prompt came first (read 3 of #815, R3-2).
    function ended() {
        if (!asking) return
        asking = false
        if (kind === "flathub" && !answered) backend.flathubDeclined(args.url || "", args.option || ({}))
    }
    function ask(k, x) {
        ended()
        kind = k
        args = typeof x === "string" ? { url: x } : (x || {})
        a = args.url ? backend.detail(args.url) : ({})
        t = k === "removeTrust" ? backend.trustRemoval(args.id) : ({})
        deleteSandboxHome = false
        answered = false
        asking = true
        open()
    }
    onClosed: ended()
    Text { textFormat: Text.PlainText; width: parent.width; wrapMode: Text.WordWrap; color: Theme.text; font.pixelSize: 14; lineHeight: 1.15; text: root.cur[4] }
    Rectangle {     // offer to delete the app's private sandbox home (R17.14, A23)
        visible: root.kind === "uninstall" && !!root.homeOf
        width: parent.width; height: shCol.height + 20; radius: 10; color: Theme.input; border.color: Theme.border
        Column { id: shCol; x: 14; y: 10; width: parent.width - 28; spacing: 3
            CheckBox { id: cbHome; checked: root.deleteSandboxHome; onToggled: root.deleteSandboxHome = checked
                indicator: Rectangle { y: (parent.height - height) / 2; width: 18; height: 18; radius: 5; color: cbHome.checked ? Theme.accent : "transparent"
                    border.width: cbHome.checked ? 0 : 1.6; border.color: Theme.borderStrong
                    Icon { anchors.centerIn: parent; visible: cbHome.checked; name: "check"; size: 13; lineWidth: 2.2; color: "#ffffff" } }
                contentItem: Text { leftPadding: 26; text: "Also delete its sandbox home folder"; color: Theme.text; font.pixelSize: 13; font.bold: true; verticalAlignment: Text.AlignVCenter } }
            Text { textFormat: Text.PlainText; x: 26; text: (root.homeOf ? root.homeOf.home : "").replace(backend.locations.home, "~"); color: Theme.muted; font.pixelSize: 12; font.family: Theme.mono } }
    }
    Rectangle {     // apps that only this Trust lists (R7.5)
        visible: root.kind === "removeTrust" && (root.t.alone || []).length > 0
        width: parent.width; height: aloneCol.height + 24; radius: 11; color: Theme.warnSoft
        Column {
            id: aloneCol
            x: 14; y: 12; width: parent.width - 28; spacing: 6
            Row { spacing: 8
                Icon { name: "warn"; color: Theme.warn; lineWidth: 1.7; anchors.verticalCenter: parent.verticalCenter }
                Text { text: "No other origin, so no more updates:"; color: Theme.text; font.bold: true; font.pixelSize: 13 } }
            Text { textFormat: Text.PlainText; width: parent.width; wrapMode: Text.WordWrap; color: Theme.text; font.pixelSize: 13
                   text: (root.t.alone || []).map(x => x.name + " " + x.installed).join(", ") }
            Text { width: parent.width; wrapMode: Text.WordWrap; color: Theme.muted; font.pixelSize: 12
                   text: "Keep updating as my sources adds them as your own Sources first." }
        }
    }
    Rectangle {     // the packages a plan changes (R16.3.5, R16.4.3)
        visible: root.kind === "plan"
        width: parent.width; height: planCol.height + 20; radius: 10; color: root.args.refused ? Theme.errSoft : Theme.input; border.color: Theme.border
        Column {
            id: planCol
            x: 14; y: 10; width: parent.width - 28; spacing: 4
            Repeater {
                model: root.kind === "plan" ? (root.args.lines || []) : []
                Text { textFormat: Text.PlainText; width: planCol.width; wrapMode: Text.WordWrap; text: modelData; font.pixelSize: 12; font.family: Theme.mono
                       color: root.args.refused ? Theme.err : Theme.text }
            }
        }
    }
    Text {
        visible: root.kind === "plan" && !root.args.refused
        width: parent.width; wrapMode: Text.WordWrap; color: Theme.muted; font.pixelSize: 12
        text: "Check the list before you go on. The package manager asks for your admin password."
    }
    Text {
        textFormat: Text.PlainText
        visible: root.kind === "quit"
        width: parent.width; wrapMode: Text.WordWrap; color: Theme.muted; font.pixelSize: 13
        // the installs, then what else a quit finishes first: an uninstall, the Visual C++ run-time, the sandbox's setup (R1.7.3)
        text: [Object.keys(backend.busy).length
                   ? "Installing: " + Object.keys(backend.busy).map(u => (backend.detail(u).name || u) + " (" + Theme.busyLabel(backend.busy[u]) + ")").join(", ") : "",
               backend.finishing.length ? "Finished first: " + backend.finishing.join(", ") : ""].filter(line => line).join("\n")
    }
    footer: [
        FButton { text: root.kind === "plan" && root.args.refused ? "Close" : "Cancel"; onClicked: root.close() },
        FButton {      // the first-need prompt's other answer: install it to run Off, and don't ask again (R17.10)
            visible: root.kind === "sandboxSetup"
            text: "Not now"
            onClicked: { backend.answerSandboxSetup(root.args, false); root.close() }
        },
        FButton {
            visible: root.kind === "removeTrust" && (root.t.alone || []).length > 0
            text: "Keep updating as my sources"; icon: "branch"
            onClicked: { backend.removeTrust(root.args.id, true); root.close() }
        },
        FButton {
            visible: root.cur[1] !== ""
            text: root.cur[1]; icon: root.cur[2]; primary: true; danger: root.cur[3]
            onClicked: {
                const x = root.args
                root.answered = true
                if (root.kind === "uninstall") { if (root.homeOf) backend.uninstallSandbox(x.url, root.deleteSandboxHome); else backend.uninstall(x.url) }
                else if (root.kind === "removeVersion") backend.removeVersion(x.url, x.version)
                else if (root.kind === "removeTrust") backend.removeTrust(x.id, false)
                else if (root.kind === "removeAuthority") backend.removeAuthority(x.trust, x.fp)
                else if (root.kind === "trustSigner") backend.trustSigner(x.trust, x.fp)
                else if (root.kind === "ignoreSigner") backend.ignoreSigner(x.trust, x.fp)
                else if (root.kind === "removeToken") backend.setToken(x.host, "")
                else if (root.kind === "removeRelay") backend.setPref("relays", (backend.prefs.relays || []).filter(r => r !== x.relay))
                else if (root.kind === "quit") backend.quitConfirmed(x)
                else if (root.kind === "msvcrt") backend.installMsvcrt()
                else if (root.kind === "perms") backend.updateWithPermissions(x.url)
                else if (root.kind === "flathub") backend.addFlathubAndInstall(x.url, x.option, x.updates || "")
                else if (root.kind === "sandboxSetup") backend.answerSandboxSetup(x, true)
                else if (root.kind === "plan") {
                    if (x.action === "uninstall") backend.uninstallConfirmed(x.url)
                    else if (x.action === "install-release") backend.installReleaseConfirmed(x.url)
                    else if (x.action === "update") backend.updateChannelConfirmed(x.url)
                    else backend.installChannelConfirmed(x.url, x.option || ({}), x.updates || "")
                }
                else if (root.kind === "inUse") {
                    if (x.action === "uninstall") backend.uninstall(x.url)
                    else if (x.action === "removeVersion") backend.removeVersion(x.url, x.version)
                    else if (x.version) backend.installVersion(x.url, x.version)
                    else backend.update(x.url)
                }
                root.close()
            }
        }
    ]
}
