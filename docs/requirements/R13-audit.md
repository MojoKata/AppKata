# R13. Audit

R13.1. The **Audit** perspective is an immutable record of key operations, newest first.

R13.2. It is stored in the app's SQLite database (R1.8). Entries can only be added: the database
refuses every change or deletion (triggers), and the UI offers neither.

R13.3. **What's recorded.** Each entry has a time, an actor, a kind, an action, a subject (the
app, Source, Trust, Authority or file), the URL when there is one, and details.

- The actor is **You** for what the user does, **Sync** for what AppKata does on its own, or
  **System** for changes AppKata found made by something else (R16.9).
- **Apps**: installed, updated, uninstalled (with the version and file; also by a move whose new install didn't run after its old copy was uninstalled, R15.4.1, which says why; a move whose new copy is installed and couldn't be recorded is an uninstall and an install, each of which says so), how to install chosen (R4.9), pinned, unpinned, and installs of older versions (pinned); a kept version removed; AppKata's own AppImage adopted as installed (R2.11); a package channel's copy adopted (R16.4.2), removed outside AppKata (R16.4.1) or updated outside it (R16.5.4), the last two with the actor **System**; the Visual C++ run-time installed (R15.18.3); the sandbox set or kept, with the template and level (R17.16); an app sandboxed by a setup, an update or AppKata's start once the system can (R17.13); a launcher rewritten at AppKata's start, with a hash of its text (R17.4).
- **Sources**: added, removed (and whether the app was uninstalled too), settings changed,
  URL updated to a moved project's new one (R2.10.1, with both addresses, and that your review moved with it); Sources kept from a
  removed Trust.
- **Trusts**: added (with their Score), removed, Score changed; Sync applying newly verified changes (commit, app count) and
  refusing a change (unsigned, disabled authority, bad signature, an OpenPGP key that can't be found, the keys folder
  over a limit, rewritten history; R10.8).
- **Authorities**: added with a Trust, enabled, disabled, removed; a new signer found by Sync,
  approved or ignored.
- **Reviews**: saved (Trust, Rating, tags, commit, signed, pushed); a commit re-signed; the commit of a review moved with its Source's URL (R2.10.1: commit, signed, pushed), where one was made. Where a commit's signature couldn't be read, signed is recorded as not known, never as not signed.
- **Settings**: the review file chosen; API tokens set or removed (never the token itself); `appkata://` links registered (R11.3); settings imported or exported; system sandbox support enabled, or put off with Not now, and AppKata's AppArmor profile removed by Repair (R17.10, R17.10.2).

Failed operations aren't Audit entries; they're in the App log (R14).

R13.4. **Layout.** A title with the entry count and "newest first", a filter box
(subject, action, details, URL) and kind chips (All, Apps, Sources, Trusts, Authorities,
Reviews, Settings), with a **System** chip for the entries of that actor. Entries are grouped under day headings ("Today", "Yesterday", then the
date). Each row shows an icon for the kind, a sentence ("You installed **KeePassXC**"; for System, "**KeePassXC** was removed outside AppKata"), detail
chips, the URL, a **You**, **Sync** or **System** pill and the time.

R13.5. The list is virtualized and loads 100 entries at a time as it scrolls; "Start of the
audit" marks the end.
