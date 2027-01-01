import QtQuick
import QtQuick.Controls.Basic
import "."

// Install options (R4.9): shown on an app's first install when the release offers both
// portable and system-package files, a Windows .exe AppKata can't classify, or, on Linux, package
// channels (Flathub, the distribution; R16.3). The answer is saved for updates. Also opens from the
// App Detail ⋯ menu ("Install options…"). It opens with no sentence saying why it asks: the cards and
// rows shown are what there is to decide (R4.9.2; the owner's decision, #1156).
Dialog {
    id: root
    property var plan: ({})
    // the card chosen, by its place; -1 while none is: a close call's dialog opens with no card chosen, and Install
    // waits for one (R4.9.1, `plan.undecided`)
    property int sel: 0
    readonly property bool hasCard: sel >= 0 && sel < cands.length
    // the card clicked in a close call, by its file: a Trust picked after it shows the plan again, and the card stays
    property string keepCard: ""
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
    // the user ticked or unticked it here: only then is it their answer, and sent (R4.10.3; #1107's review, P4-18)
    property bool autoUpdateTouched: false
    property bool change: false        // opened from "Install options…": saves without installing
    property string scope: "me"        // Windows: "me" or "everyone" (R15.4)
    // where the row starts for the chosen card (R15.7.2): the plan's word for that card, which for an installer
    // believed to install for one scope only is that scope; it follows the card until a choice is clicked
    property bool scopeTouched: false
    property string scopeTipFor: ""    // the tour: the choice whose warning's tooltip is shown, as the pointer over it shows it
    // the tour's step on an open dialog (Main.qml's hook gives its installCard and scopeTip): the card of that kind
    // chosen, as a click on it chooses it ("": the plan's own), and the tooltip of that choice's warning shown. Here,
    // where the dialog's tests run it: as lines of the hook they ran in no test off Windows (#1107's review, P3-10)
    function tourShow(kind, tip) {
        if (kind) sel = Math.max(0, cands.findIndex(c => c.kind === kind))
        scopeTipFor = tip || ""
    }
    readonly property string scopeStart: !win ? "me" : cur.scopeStart || win.scope || "me"
    onScopeStartChanged: if (!scopeTouched) scope = scopeStart
    property bool motw: false          // Windows: Mark of the Web (R15.11.1)
    property string sandboxTpl: ""     // the chosen sandbox template (R17.3), "" = follow the plan's default/reviews
    property bool sandboxTouched: false
    // the app's kind (R17.3.3, review 2 F4): "" = as the download shows (an app until it's known), or the
    // user's "gui"/"cli"; an untouched Sandbox card follows it
    property string appKindChoice: ""
    readonly property string effKind: appKindChoice || (plan.kind ? plan.kind.detected : "") || "gui"
    readonly property var kindEntry: sbx && sbx.byKind ? sbx.byKind[effKind] : null
    // an installed app's kind, corrected here to one whose default isn't what the app runs with: Save applies
    // that default at once (R17.3.3), so the card shows it and the footer says when (#1107's review, P4-3)
    readonly property bool kindMovesSandbox: change && !sandboxTouched && !!kindEntry && !!kindEntry.applies
    onEffKindChanged: {     // read the entry here: kindEntry's own binding may not have caught up yet
        const e = sbx && sbx.byKind ? sbx.byKind[effKind] : null
        if (!sandboxTouched && e) sandboxTpl = e.level === "off" ? "off" : e.template
    }
    // "Customize…": the Sandbox dialog opens on what the card shows: the template picked here and not yet saved,
    // or what an answered question put on it (`put`, else null)
    signal openSandbox(string url, string template, var put)
    function customize() { openSandbox(plan.url, sandboxTouched ? sandboxTpl : "", sandboxPut) }
    // what the Sandbox dialog saved while this card was open: the card follows it (review 2, F10: the card
    // kept its own pick, and Install sent it over what was saved there)
    property var savedSbx: null
    function sandboxSaved(u) {
        if (u !== plan.url) return
        savedSbx = backend.sandboxInfo(u)
        sandboxTouched = false; sandboxPut = null
        sandboxTpl = savedSbx.level === "off" ? "off" : savedSbx.template
    }
    readonly property var sbx: plan.sandbox && plan.sandbox.applicable ? plan.sandbox : null
    readonly property var sbxTplEntry: sbx ? (sbx.templates || []).find(t => t.key === root.sandboxTpl) : null
    // What an answered question put on the card (R4.9.2): a Trust's suggestion, or the strictest of the Trusts',
    // as {config, template, chips}. It is the user's own choice from then on, sent as the card's; another template
    // picked on the card replaces it. And the question answered, which the answer keeps (sandboxAnswered).
    property var sandboxPut: null
    property var sandboxAnswered: null
    readonly property var sbxChips: !sbx ? [] : root.sandboxPut ? root.sandboxPut.chips
                                   : root.sandboxTpl === "off" ? [["No sandbox", "ban", "warn"]]
                                   : !root.sandboxTouched && root.savedSbx ? root.savedSbx.chips
                                   : !root.sandboxTouched && root.kindEntry ? root.kindEntry.chips
                                   : root.sbxTplEntry ? root.sbxTplEntry.chips : sbx.chips
    // ...and the grants those chips are of, which a question about a picked Trust's suggestion is asked against
    // (its "Adds" and "Removes", R4.9.2): the same case by case as the chips above
    readonly property var sbxGrants: !sbx ? null : root.sandboxPut ? root.sandboxPut.grants
                                    : root.sandboxTpl === "off" ? ({ level: "off" })
                                    : !root.sandboxTouched && root.savedSbx ? root.savedSbx.grants
                                    : !root.sandboxTouched && root.kindEntry ? root.kindEntry.grants
                                    : root.sbxTplEntry ? root.sbxTplEntry.grants : sbx.grants
    readonly property var win: plan.windows || null
    // (the card is read by its place: `cur`, a binding on `sel`, may not have followed yet when this runs)
    // (a file Squirrel installs updates itself where nobody says otherwise, R15.7.1: the box shows what the
    // install will take, for the card chosen, until the user sets it)
    onSelChanged: { const c = cands[sel] || ({}); if (!autoUpdateTouched && !plan.autoUpdateBy) autoUpdate = !!c.updatesItself; exeAs = exeAnswer(c) }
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
    // The case the Install for row is in, for the card chosen (R15.7.2), worked out here once; the note under the
    // row is the plan's words for it (`windows.notes`, from wording.py). The row's note was a ternary of its own
    // beside the row's, and said "Only you can use it. No administrator rights are needed." of an installer that
    // decides its scope itself, whatever it had installed for (CR1 #1127; #496, its second point).
    //   a scope to choose            "me" / "everyone" of a portable program, "me-asked" / "everyone-asked" of an installer
    //   one scope only               "me" / "everyone-asked" (or "everyone" of a portable program)
    //   the installer decides        "installer-me" / "installer-everyone" where the installed app's record says
    //                                which (`windows.installedFor`), else "installer-decides"
    readonly property string scopeCase: {
        if (!win || !hasCard || curCategory === "unknown") return ""       // (no card, or an .exe not answered for yet: no row)
        const everyone = portableChoice ? "everyone" : "everyone-asked"
        if (scopes.length > 1) return scope === "everyone" ? everyone : portableChoice ? "me" : "me-asked"
        if (scopes.length === 1) return scopes[0] === "everyone" ? everyone : "me"
        return win.installedFor === "everyone" ? "installer-everyone" : win.installedFor === "me" ? "installer-me" : "installer-decides"
    }
    // The cards: the plan's, which are the release's files and the channels the app is linked to by the one Trust
    // whose recommendations these are; and after them, once "Show additional channels…" is clicked, the channels
    // other Trusts link (`plan.moreCards`). They are withheld again when another Trust's plan is shown (show()):
    // what is "other" is told from the Trust picked (R4.9.2; the owner's decision, #1158).
    property bool moreShown: false
    readonly property var more: plan.moreCards || []
    readonly property var cands: (plan.cards || (plan.candidates || []).map(c => Object.assign({ channel: "release" }, c))).concat(moreShown ? more : [])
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
        exePicked = ({})                // the answers to "This file is" are of one opening: a pick's plan keeps them
        keepCard = ""                   // (and so is the card chosen in a close call)
        show(p, changing)
        ownFirst = !!p.valuesOwn
        open()
        // as it opens: the Trust whose recommendations these are suggests a sandbox that isn't the strictest of
        // the user's Trusts, and that wasn't answered yet (R4.9.2)
        const ask = p.sandbox && p.sandbox.applicable && p.sandbox.ask ? p.sandbox.ask.stricter : null
        if (ask && ask.atOpening) { asking = { plan: null, opening: true, stricter: ask }; question.ask(ask) }
    }
    function show(p, changing) {
        moreShown = false
        plan = p; change = !!changing
        sel = !p.undecided ? p.chosen || 0 : keepCard === "" ? -1 : cands.findIndex(c => c.name === keepCard)
        exeAs = exeAnswer(cur); picked = false; picking = null
        sandboxPut = null; sandboxAnswered = null; asking = null; pickFailed = ""
        // a question still up is of the plan before: it goes with it, as no answer and no Cancel. Another app's plan
        // arriving over an open question (a second Install click's) left the first app's question on screen over
        // the second's dialog, its answers and Cancel doing nothing (#1107's review, P3-13)
        question.leave()
        appMenu = p.portable ? p.portable.appMenu : true
        commandLink = p.portable ? p.portable.commandLink : true
        stableName = p.portable ? p.portable.stableName : true
        autoUpdate = !!p.autoUpdate
        autoUpdateTouched = false
        scopeTouched = false
        scope = scopeStart
        motw = p.windows ? !!p.windows.motw : false
        appKindChoice = p.kind ? p.kind.choice || "" : ""
        sandboxTouched = false
        savedSbx = null
        const ke = p.sandbox && p.sandbox.byKind ? p.sandbox.byKind[effKind] : null
        sandboxTpl = !(p.sandbox && p.sandbox.applicable) ? "" : ke ? (ke.level === "off" ? "off" : ke.template)
                     : (p.sandbox.level === "off" ? "off" : p.sandbox.template)
        if (cur.updatesItself && !p.autoUpdateBy) autoUpdate = true       // Squirrel apps update themselves (R15.7.1)
        updates = p.updates || (cur.updater ? "system" : "appkata")
    }
    // another Trust picked in "Settings recommended by": the plan with that Trust's recommendations, shown
    // as a first opening shows one; Install then keeps the pick with the app's options. Every value follows the
    // pick but the Sandbox card, which is asked about first (R4.9.2): "Replace the sandbox settings?", and after
    // a Yes, where that Trust's sandbox isn't the strictest of the user's Trusts, which of the two to use. The
    // pick is made when the series is answered, and each question ends by one of its answers alone (#1157).
    // The plan is made off the window's thread (it reads each .exe's first bytes from its host again, which
    // on a slow host froze the window at every pick; #1107's review, P2-8) and comes back by backend.pickedPlan:
    // its arrival is where the questions start. Until then the picker names the Trust picked and Install waits,
    // since the values shown are still the Trust's before. A later pick, or the dialog opened again, leaves an
    // earlier pick's plan unused.
    property var picking: null          // the pick whose plan is being made: {request, trust}
    // the last pick's plan couldn't be made: the backend's line of it, shown under the picker until the next pick.
    // The picker went back to the Trust before and nothing said why (#1107's review, P3-14)
    property string pickFailed: ""
    function pick(trust) {
        pickFailed = ""
        const request = backend.planPicked(plan.url, plan.version || "", trust, plan.readAt || "")
        picking = request ? { request: request, trust: String(trust) } : null
    }
    Connections {
        target: backend
        function onPickedPlan(res) {
            if (!root.picking || res.request !== root.picking.request) return
            root.picking = null
            if (!root.opened) return
            if (res.failed) root.pickFailed = res.failed
            else if (res.plan && res.plan.url === root.plan.url) root.pickPlanned(res.plan)
        }
    }
    function pickPlanned(p) {
        if (!p || !p.url || p.error) return
        const ask = p.sandbox && p.sandbox.applicable && p.sandbox.ask ? p.sandbox.ask : null
        if (ask && ask.replace) {
            asking = { plan: p, opening: false, replace: ask.replace, stricter: ask.stricter }
            // (what a Yes adds to the card as it stands here, and removes from it: the card's own chips, in two groups)
            question.ask(Object.assign({}, ask.replace, backend.sandboxDifference(p.url, ask.replace.grants, sbxGrants)))
        }
        else picked_(p, null, null)
    }
    // the pick made: the plan shown, with the card as it was (`put` null) or as an answer put it
    function picked_(p, put, answered) {
        const card = { tpl: sandboxTpl, touched: sandboxTouched, saved: savedSbx, put: sandboxPut, answered: sandboxAnswered }
        keepCard = plan.undecided && hasCard ? cur.name || "" : ""
        show(p, change)
        picked = !p.valuesOwn           // ("You" again: no pick, and what the app's options kept before stays kept)
        // the card as it was, where it holds a choice (a template picked on it, an answer's settings, what the Sandbox
        // dialog saved). An untouched card is the plan's for the app's kind, which show() has just set: the pick set
        // the kind back to the plan's, and the template put back over it left the select on "Command-line tool"
        // while Install sent the window app's default (#1107's review, P3-12)
        if (card.touched || card.put || card.saved) { sandboxTpl = card.tpl; sandboxTouched = card.touched; savedSbx = card.saved; sandboxPut = card.put }
        sandboxAnswered = card.answered
        if (put) putOnCard(put)
        if (answered) sandboxAnswered = answered
    }
    function putOnCard(put) { sandboxPut = put; sandboxTpl = put.template; sandboxTouched = true; savedSbx = null }
    property var asking: null           // the series being asked: {plan (of a pick), opening, replace, stricter, at}
    function answeredQuestion(index) {
        const a = asking
        if (!a) return
        if (a.opening) {                // "Use <Trust>", or the stricter settings, which a first install's card shows already
            if (index === 0) putOnCard(a.stricter.theirs)
            else if (!a.stricter.strictIsShown) putOnCard(a.stricter.strict)
            sandboxAnswered = a.stricter.of; asking = null
        } else if (!a.second) {         // "Replace the sandbox settings?"
            if (index !== 0) { asking = null; picked_(a.plan, null, null) }
            else if (a.stricter) { asking = Object.assign({}, a, { second: true }); question.ask(a.stricter) }
            else { asking = null; picked_(a.plan, a.replace, null) }
        } else {                        // after its Yes: that Trust's, or the stricter settings
            asking = null
            picked_(a.plan, index === 0 ? a.stricter.theirs : a.stricter.strict, a.stricter.of)
        }
    }
    QuestionDialog {
        id: question; objectName: "sandboxQuestion"
        onAnswered: index => root.answeredQuestion(index)
    }
    onClosed: { asking = null; question.leave() }       // (a question never outlives the dialog it is a control of)
    property bool picked: false         // a Trust was picked here: the answer says which
    property bool ownFirst: false       // the dialog opened on the app's own values ("You"), which a pick can come back to
    // the Trust the app's options keep: the one picked here, else the one they kept before (none: the default order)
    readonly property var keptPick: picked ? plan.reviewer : plan.reviewerKept
    function home(path) { return backend.locations.windows ? (path || "") : (path || "").replace(backend.locations.home, "~") }

    // Whose recommendations the dialog's values are (R4.9.2): the Trusts with a review of this version, yours
    // first. Picking another makes the plan again with that Trust's, and every value follows it, also one
    // changed here already (the owner's choice, Dec 31). A Trust's name is its file's own word: shown as text.
    Row {
        objectName: "recommendedBy"; spacing: 8
        readonly property var found: root.plan.reviewers || []
        Text { visible: parent.found.length > 0; text: "Settings recommended by"; color: Theme.muted; font.pixelSize: 13
               anchors.verticalCenter: parent.verticalCenter }
        Select {
            objectName: "reviewerSelect"; visible: parent.found.length > 0; anchors.verticalCenter: parent.verticalCenter
            // "You" where the values are the app's own saved options (Install options…, before any pick): the Trusts
            // stay in the list to switch to, and "You" to come back to
            // ...and the pick while its plan is made and while its questions are asked (the owner's question Q3-7,
            // B; it named the Trust before under the pick's own questions, then the pick: one pick read Alice, Bob,
            // Alice)
            readonly property var asked: root.asking && root.asking.plan ? root.asking.plan : null
            label: root.picking ? (root.picking.trust === "" ? "You" : (parent.found.find(r => String(r.id) === root.picking.trust) || { label: "" }).label)
                   : asked ? (asked.valuesOwn ? "You" : (parent.found.find(r => r.id === asked.reviewer) || { label: "" }).label)
                   : root.plan.valuesOwn ? "You" : (parent.found.find(r => r.id === root.plan.reviewer) || { label: "" }).label
            options: (root.plan.valuesOwn || root.ownFirst ? [["", "You"]] : []).concat(parent.found.map(r => [String(r.id), r.label]))
            onPicked: k => root.pick(k)
        }
        Text { objectName: "noReviews"; visible: parent.found.length === 0; color: Theme.faint; font.pixelSize: 13
               text: "No reviews found for this application or version" }
    }
    Text {
        objectName: "pickFailed"; visible: text !== ""
        // (broken inside a word too: a Trust's name or a folder's path may be one word longer than the dialog, P4-12)
        width: parent.width; wrapMode: Text.WrapAtWordBoundaryOrAnywhere; color: Theme.err; font.pixelSize: 13
        textFormat: Text.PlainText          // (it names a Trust, and a cause that may be a forge's words)
        text: root.pickFailed
    }
    // (A review's line that moved who the chosen card's installer is installed for, R4.9.1, is said where the
    // choice is: the warning icon on that choice of the Install for row, and its tooltip. A line up here said the
    // same words a second time; the owner's decision, #1160.)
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
                        Text { textFormat: Text.PlainText; text: card.c.label || ""; color: Theme.text; font.bold: true; font.pixelSize: 14 }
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
                    Text { textFormat: Text.PlainText; visible: card.isCh; opacity: card.dim; width: parent.width; elide: Text.ElideRight; color: Theme.faint; font.pixelSize: 12; font.family: Theme.mono
                           text: (card.c.value || "") + (card.c.version ? " · " + card.c.version : "") + (card.c.channel === "package" ? " · " + (card.c.managerName || "") : "") }
                    Text {
                        textFormat: Text.PlainText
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
                    Text { textFormat: Text.PlainText; visible: !card.isCh; text: card.c.name || ""; color: Theme.faint; font.pixelSize: 11; font.family: Theme.mono; width: parent.width; elide: Text.ElideMiddle }
                    Text {      // how far behind the project (R16.7.2)
                        textFormat: Text.PlainText
                        visible: card.c.channel === "package" && (card.c.behind || 0) > 0
                        text: card.c.behind + " release" + (card.c.behind > 1 ? "s" : "") + " behind the project"; color: Theme.faint; font.pixelSize: 12 }
                    Text {      // who recommends it, who updates it, the link check (R16.1.4, R16.3.2, R16.5.2)
                        visible: text !== ""; width: parent.width; wrapMode: Text.WordWrap; textFormat: Text.StyledText; font.pixelSize: 12; color: Theme.accent
                        text: [card.c.recommendedBy ? "Recommended by " + Theme.asText(card.c.recommendedBy) : "",
                               card.c.linkedBy ? "Linked by " + Theme.asText(card.c.linkedBy) : "",
                               card.c.channel === "flatpak" && card.c.updater ? "<font color='" + Theme.warn + "'>" + Theme.asText(card.c.updater) + " updates Flatpaks automatically</font>" : "",
                               card.c.state === "mismatch" ? "<font color='" + Theme.warn + "'>" + (card.c.via ? Theme.asText(card.c.via) : card.c.source === "installed" ? "The installed copy's link" : "The link") + ": " + Theme.asText(card.c.detail || "doesn't match the project") + "</font>" : ""]
                              .filter(x => x).join("  ·  ")
                    }
                    Text { objectName: "unavailable"; visible: card.off !== ""; text: card.off; textFormat: Text.PlainText
                           width: parent.width; wrapMode: Text.WordWrap; color: Theme.warn; font.pixelSize: 12 }
                }
                Text { textFormat: Text.PlainText; anchors.right: parent.right; anchors.rightMargin: 16; y: 14; opacity: card.dim
                       text: card.c.size ? Math.round(card.c.size / 1e6) + " MB" : (card.c.sizeText || ""); color: Theme.faint; font.pixelSize: 12 }
            }
        }
        // Under the last card, where other Trusts link channels the cards above don't have: a link, which the
        // withheld cards replace once it is clicked (R4.9.2)
        Text {
            objectName: "moreChannels"
            visible: !root.moreShown && root.more.length > 0
            textFormat: Text.PlainText; text: "Show additional channels…"
            color: Theme.accent; font.pixelSize: 13; font.underline: moreArea.containsMouse
            MouseArea { id: moreArea; objectName: "moreChannelsArea"; anchors.fill: parent; anchors.margins: -4; hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor; onClicked: root.moreShown = true }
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
                Text { textFormat: Text.PlainText; id: el; anchors.centerIn: parent; text: modelData[1]; font.bold: true; font.pixelSize: 12; color: root.exeAs === modelData[0] ? Theme.accent : Theme.text }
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
                           text: "<b>" + Theme.asText(modelData[1]) + "</b> <font color='" + Theme.muted + "'>— " + Theme.asText(modelData[2]) + "</font>"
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
                Text { textFormat: Text.PlainText; width: parent.width - installsIcon.width - parent.spacing; wrapMode: Text.WrapAtWordBoundaryOrAnywhere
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
                    Tip { text: cmdItem.tip; shown: cmdHover.hovered; delay: 300 }
                    CheckBox { id: cbCmd; objectName: "commandLinkBox"; enabled: cmdItem.refusal === ""; opacity: enabled ? 1 : 0.5
                        checked: root.commandLink && enabled; onToggled: root.commandLink = checked
                        width: parent.width
                        indicator: Rectangle { y: (parent.height - height) / 2; width: 18; height: 18; radius: 5; color: cbCmd.checked ? Theme.accent : "transparent"; border.width: cbCmd.checked ? 0 : 1.6; border.color: Theme.borderStrong
                            Icon { anchors.centerIn: parent; visible: cbCmd.checked; name: "check"; size: 13; lineWidth: 2.2; color: "#ffffff" } }
                        contentItem: Text { leftPadding: 26; textFormat: Text.StyledText; verticalAlignment: Text.AlignVCenter; font.pixelSize: 13; color: Theme.text
                                            wrapMode: Text.WrapAtWordBoundaryOrAnywhere
                                            text: "<b>Command</b> <tt>" + Theme.asText((root.plan.portable || {}).command || "") + "</tt> in " + Theme.asText(root.home((root.plan.portable || {}).commandDir)) } }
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
                Text { textFormat: Text.PlainText; anchors.verticalCenter: parent.verticalCenter; color: Theme.faint; font.pixelSize: 12
                       text: !root.appKindChoice && root.plan.kind && root.plan.kind.detected ? "from the download"
                             : !root.appKindChoice ? "decided from the download" : "your choice" }
            }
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
                    onPicked: k => { root.sandboxTpl = k; root.sandboxTouched = true; root.sandboxPut = null }
                }
            }
            Text {      // a review's Off is a suggestion, applied only by the user's click (R17.3.2, review 2 F8)
                textFormat: Text.PlainText
                visible: !!root.sbx && !!root.sbx.suggestsOff && root.sandboxTpl !== "off"
                width: parent.width; wrapMode: Text.WordWrap; color: Theme.accent; font.pixelSize: 12; objectName: "useTheirsOff"
                text: (root.sbx && root.sbx.recommendedBy ? root.sbx.recommendedBy : "A reviewer") + " suggests running it with no sandbox. Use theirs"
                MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                            onClicked: { root.sandboxTpl = "off"; root.sandboxTouched = true; root.sandboxPut = null } }
            }
            GrantChips { objectName: "sandboxChips"; width: parent.width; chips: root.sbxChips }
            Text { textFormat: Text.PlainText; visible: !!root.sbx && !!root.sbx.appImage && root.sandboxTpl !== "off" && (root.sbx.extractMb || 0) > 0
                   color: Theme.faint; font.pixelSize: 12
                   text: "Unpacking the AppImage for the sandbox adds about " + (root.sbx ? root.sbx.extractMb : 0) + " MB on disk." }
            Text { // not where Install options says when the choice takes effect (below): saving there asks nothing
                   textFormat: Text.PlainText
                   visible: !!root.sbx && root.sbx.support && root.sbx.support.status === "setup-needed" && root.sandboxTpl !== "off" && !notYetTxt.visible
                   width: parent.width; wrapMode: Text.WordWrap; color: Theme.warn; font.pixelSize: 12
                   text: root.sbx && root.sbx.support && root.sbx.support.declined
                         ? "This system needs a one-time setup before the sandbox can run; until then the app runs unsandboxed. Set it up in Settings → Sandbox."
                         : "This system needs a one-time setup before the sandbox can run; installing asks whether to set it up now." }
            Text {     // Install options on an installed app that runs unsandboxed (R17.13, review 2 F13)
                textFormat: Text.PlainText
                visible: !!root.sbx && !!root.sbx.freshWarning && root.change && root.sandboxTouched && root.sandboxTpl !== "off"
                width: parent.width; wrapMode: Text.WordWrap; color: Theme.warn; font.pixelSize: 12
                text: root.sbx ? root.sbx.freshWarning || "" : "" }
            Text {     // and where Save can't sandbox it yet, when the choice takes effect and why (R17.13; #689's review, P4-B7)
                textFormat: Text.PlainText
                id: notYetTxt; objectName: "notYet"
                visible: !!root.sbx && !!root.sbx.notYet && root.change && root.sandboxTouched && root.sandboxTpl !== "off"
                width: parent.width; wrapMode: Text.WordWrap; color: Theme.warn; font.pixelSize: 12
                text: root.sbx ? root.sbx.notYet || "" : "" }
            Text {     // a template made for a folder the user picks, with none yet (R17.3, review 2 F10)
                visible: !!root.sbxTplEntry && !!root.sbxTplEntry.folder && root.sandboxTpl !== "off"
                         && root.sbxChips.some(c => c[0] === "No folder yet")
                width: parent.width; wrapMode: Text.WordWrap; color: Theme.text; font.pixelSize: 12
                text: Theme.asText(root.sbxTplEntry ? root.sbxTplEntry.label : "") + " works on a folder you pick. <a href='#'>Pick its folder…</a>"
                textFormat: Text.StyledText; linkColor: Theme.accent
                onLinkActivated: root.customize()
            }
            Row { spacing: 14
                Text { text: "Customize…"; color: Theme.accent; font.bold: true; font.pixelSize: 12
                       MouseArea { anchors.fill: parent; anchors.margins: -4; cursorShape: Qt.PointingHandCursor
                                   onClicked: root.customize() } }
            }
        }
    }
    Rectangle {     // who it's for, on Windows (R15.4): of the card chosen, once it is known what its file is
        objectName: "installFor"
        visible: root.scopeCase !== ""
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
                        // Both choices stay, and one believed not to work for this installer has a warning icon
                        // whose tooltip says why: a review says so, or this computer saw the installer do
                        // otherwise (R15.7.2). It can still be picked. The words name a Trust: shown as text.
                        id: scopePill
                        objectName: "scope-" + modelData[0]
                        readonly property string note: (root.cur.scopeNotes || {})[modelData[0]] || ""
                        readonly property bool tipShown: scopeTip.visible        // (for the tests: a tooltip is no item of the row)
                        height: 30; width: scopeWords.implicitWidth + 24; radius: 15
                        color: root.scope === modelData[0] ? Theme.accentSoft : Theme.surface; border.color: root.scope === modelData[0] ? Theme.accent : Theme.border
                        Row {
                            id: scopeWords; anchors.centerIn: parent; spacing: 6
                            Icon { objectName: "scopeWarning"; visible: scopePill.note !== ""; name: "warn"; size: 14; lineWidth: 1.8; color: Theme.warn
                                   anchors.verticalCenter: parent.verticalCenter }
                            Text { textFormat: Text.PlainText; text: modelData[1]; font.bold: true; font.pixelSize: 12; color: root.scope === modelData[0] ? Theme.accent : Theme.text
                                   anchors.verticalCenter: parent.verticalCenter }
                        }
                        MouseArea { id: scopeArea; objectName: "scopeArea"; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                                    onClicked: { root.scopeTouched = true; root.scope = modelData[0] } }
                        ToolTip {
                            id: scopeTip; delay: 300
                            visible: scopePill.note !== "" && (scopeArea.containsMouse || root.scopeTipFor === modelData[0])
                            contentItem: Text { objectName: "scopeNote"; textFormat: Text.PlainText; text: scopePill.note
                                                font: scopeTip.font; color: scopeTip.palette.toolTipText }
                        }
                    }
                }
                Text { textFormat: Text.PlainText; visible: root.scopes.length <= 1; anchors.verticalCenter: parent.verticalCenter; color: Theme.muted; font.pixelSize: 13
                       text: root.scopes.length === 1 ? (root.scopes[0] === "everyone" ? "Everyone: this installer installs for everyone"
                                                                                        : "Just me: this installer installs only for you")
                                                      : "This installer decides who it's for" }
            }
            Text { objectName: "scopeSays"; textFormat: Text.PlainText; width: parent.width; wrapMode: Text.WordWrap; color: Theme.muted; font.pixelSize: 12
                   text: (root.win && root.win.notes ? root.win.notes[root.scopeCase] : "") || "" }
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
            CheckBox { id: cbAuto; objectName: "updatesItself"; checked: root.autoUpdate; onToggled: { root.autoUpdate = checked; root.autoUpdateTouched = true }
                indicator: Rectangle { y: (parent.height - height) / 2; width: 18; height: 18; radius: 5; color: cbAuto.checked ? Theme.accent : "transparent"; border.width: cbAuto.checked ? 0 : 1.6; border.color: Theme.borderStrong
                    Icon { anchors.centerIn: parent; visible: cbAuto.checked; name: "check"; size: 13; lineWidth: 2.2; color: "#ffffff" } }
                contentItem: Text { leftPadding: 26; text: "This app updates itself"; color: Theme.text; font.pixelSize: 13; font.bold: true; verticalAlignment: Text.AlignVCenter } }
            Text { textFormat: Text.PlainText; width: parent.width; wrapMode: Text.WordWrap; color: Theme.muted; font.pixelSize: 12
                   text: "It is installed and its new releases are shown, but updating is left to the app. An app's own updater can't be turned off."
                         + (root.sbx && root.sandboxTpl !== "off" ? " While it runs sandboxed it can't update itself, so its updates are installed for it." : "") }
            // who said so, where a Trust says the app updates itself. Where the Trust whose recommendations these are
            // says it doesn't, the unticked box is its value and no line is drawn: it read "<Trust> says it updates
            // itself" under a box that Trust's "no" had left unticked (the owner's question Q3-12, A; P3-22's first case)
            Text { objectName: "updatesItselfBy"; textFormat: Text.PlainText; color: Theme.accent; font.pixelSize: 12
                   visible: !!root.plan.autoUpdate && !!root.plan.autoUpdateBy && root.plan.autoUpdateBy !== "you"
                   text: (root.plan.autoUpdateBy || "") + " says it updates itself" }
        }
    }
    footerLeft: Text { textFormat: Text.PlainText; width: 280; wrapMode: Text.WordWrap; color: Theme.faint; font.pixelSize: 12
                       objectName: "footerSays"
                       text: root.change ? (root.win && root.plan.windows && root.scopeAsked !== root.plan.windows.scope && backend.detail(root.plan.url).installed
                                            ? "Saving reinstalls it for " + (root.scopeAsked === "everyone" ? "everyone." : "you only.")
                                            : root.sandboxTouched || root.kindMovesSandbox ? "The sandbox applies the next time it starts; the rest from the next update."
                                            : "Applies from the next update.")
                                         : "You can change this later from the app's ⋯ menu." }
    footer: [
        FButton { text: "Cancel"; onClicked: root.close() },
        FButton {
            objectName: "save"                                   // the dialog contract test presses it
            text: root.change ? "Save" : "Install"; icon: root.change ? "" : "download"; primary: true
            enabledButton: root.hasCard && root.curCategory !== "unknown" && !root.cur.unavailable && !root.picking
            onClicked: {
                const c = root.cur
                if (root.chan) {      // a package channel (R16.3)
                    const dflt = c.updater ? "system" : "appkata"
                    backend.installWith(root.plan.url, { channel: c.channel, label: c.label, option: c,
                                                         updates: root.updates === dflt && !root.plan.updates ? "" : root.updates,
                                                         optionsFrom: root.keptPick === null ? undefined : root.keptPick,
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
                                                     autoUpdate: root.autoUpdateTouched ? root.autoUpdate : undefined,
                                                     picked: root.picked,
                                                     scope: root.win ? root.scopeAsked : undefined,
                                                     motw: root.win ? root.motw : undefined,
                                                     sandbox: root.sandboxPut ? root.sandboxPut.config
                                                              : root.sandboxTouched ? (root.sandboxTpl === "off" ? { template: "off" } : { template: root.sandboxTpl, overrides: {} }) : undefined,
                                                     sandboxAnswered: root.sandboxAnswered ? root.sandboxAnswered : undefined,
                                                     cliKind: root.sbx ? root.appKindChoice : undefined,
                                                     optionsFrom: root.keptPick === null ? undefined : root.keptPick,
                                                     install: !root.change })
                root.close()
            }
        }
    ]
}
