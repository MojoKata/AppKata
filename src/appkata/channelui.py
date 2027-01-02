"""Package channels for the GUI (R16): the install dialog's channel cards, the channels an
app has, and Explore on Flathub and the distribution. The core is appkata_core.channels and friends;
this module only gathers what the screens show."""

from __future__ import annotations

import json
import logging
import os

from appkata_core import appstream, channels, explore, flatpak, install, pkgbackend
from appkata_core.db import DB

log = logging.getLogger("appkata.channels")


# ---------------------------------------------------------------- the screenshot tour's channel facts
# The machine that takes the screenshots may have no flatpak, apt or AppStream catalog, yet the tour's
# channel screens need channel cards and Explore results. The tour alone gets made-up facts for them,
# from <data folder>/demo-channels.json (written by scripts/demo_data.py): its backend puts them in
# `Channels.fake` (Backend.demoChannels), and a test does the same. Nothing in a normal run does. An
# environment variable, APPKATA_DEMO_CHANNELS, once turned them on in any run: the install dialog then
# showed links, link checks and a Recommended card nobody had made, on cards whose Install was real
# (CR1.6-19, the owner's decision).
def load_demo_file(data_dir: str) -> dict | None:
    """The tour's made-up channel facts, for Backend.demoChannels and for tests."""
    try:
        with open(os.path.join(data_dir, "demo-channels.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


class Channels:
    """What the screens need about channels on this computer (in the tour, from its made-up facts)."""

    def __init__(self, db: DB, data_dir: str):
        self.db = db
        self.data_dir = data_dir
        self.fake: dict | None = None        # the tour's made-up facts: never set by a normal run

    @property
    def enabled(self) -> bool:
        return bool(self.fake) or channels.enabled()

    @property
    def manager(self) -> str:
        return self.fake.get("manager", "") if self.fake else channels.manager()

    @property
    def distro(self) -> str:
        return self.fake.get("distro", "") if self.fake else channels.distro_name()

    def catalog(self):
        if self.fake:
            return None
        try:
            return appstream.load_cached()
        except OSError:
            return None

    def catalog_available(self) -> bool:
        if self.fake:
            return bool(self.fake.get("catalog", True))
        cat = self.catalog()
        return bool(cat and cat.available)

    def links(self, url: str, ignore_mine: bool = False) -> dict:
        if not self.enabled:
            return {}
        if self.fake and url in (self.fake.get("links") or {}):          # DEV ONLY
            return {k: channels.Link(k, v["value"], v.get("remote", "flathub"), v.get("manager", ""), v.get("source", "trust"),
                                     v.get("via", "")) for k, v in self.fake["links"][url].items() if k in ("flatpak", "package")}
        return channels.links(self.db, url, self.catalog(), self.manager, ignore_mine)

    def facts(self, url: str, found: dict) -> dict:
        """What each channel offers now: version, size, repository (R16.3.1)."""
        if self.fake:
            return (self.fake.get("facts") or {}).get(url, {})
        out = {}
        fl, pk = found.get("flatpak"), found.get("package")
        try:
            # the remote's facts come from the installation that has it: the system's alone, where
            # Flathub is set up for all users only (CR1.6-11)
            where = flatpak.remote_scope(fl.remote) if fl and flatpak.available() else None
            if where is not None:
                i = flatpak.remote_info(fl.value, fl.remote, where)
                out["flatpak"] = {"version": i.get("version", ""), "sizeText": i.get("download", ""), "commit": i.get("commit", "")}
            if pk and self.manager:
                v = pkgbackend.package_version_available(pk.value, self.manager)
                if v:
                    out["package"] = {"version": v, "origin": pk.extra.get("origin", "")}
        except Exception:      # noqa: BLE001 — facts are nice to have; never break the dialog
            log.exception("channel facts for %s", url)
        return out

    def checks(self, url: str, found: dict) -> dict:
        out = {k: channels.get_check(self.db, url, k, l.value, l.remote) for k, l in found.items()}
        for k, v in ((self.fake or {}).get("checks") or {}).get(url, {}).items():     # DEV ONLY
            out[k] = {**out.get(k, {}), **v}
        return out

    def refusal(self, url: str, found: dict) -> str:
        """Why the app's Flatpak can't be installed here, or "" (R16.3.4): its remote isn't Flathub
        and the user doesn't have it, or the user's `flathub` remote isn't Flathub
        (install.remote_refusal). Never for the copy that is installed already: its card is only
        where who updates it is chosen (R16.5.3)."""
        fl = found.get("flatpak")
        if self.fake or not fl or not flatpak.available():
            return ""
        row = self.db.one("SELECT record FROM installs WHERE url=?", (url,))
        if row and json.loads(row["record"] or "{}").get("channel") == "flatpak":
            return ""
        try:
            return install.remote_refusal(fl.remote)
        except Exception:      # noqa: BLE001 — as for facts(): never break the dialog; the install says it then
            log.exception("the Flatpak remote of %s", url)
            return ""

    def updater(self, kind: str) -> str:
        """Who would update a new install from this channel (R16.5.2), e.g. "GNOME Software", or ""."""
        from appkata_core import autoupdate
        det = autoupdate.Detection.from_dict((self.fake or {}).get("autoupdate") or self.db.get("autoupdate", {}) or {})
        if kind == "flatpak":
            return autoupdate.flatpak_owner(det)
        if self.fake:
            return (det.packages or [""])[0] or ("unattended-upgrades" if self.fake.get("packagesAuto") else "")
        return autoupdate.package_owner(det, self.manager)

    def cards(self, url: str, release_files: list[dict], releases: list[dict]) -> list[dict]:
        """The install dialog's cards: release files and channels, Recommended first (R16.3.1, R16.3.2)."""
        found = self.links(url)
        if not found:
            return [{"channel": "release", **f} for f in release_files]
        facts = self.facts(url, found)
        out = channels.options(self.db, url, release_files, found, self.checks(url, found), facts)
        rec = (((self.fake or {}).get("links") or {}).get(url) or {}).get("channel")      # DEV ONLY: a Trust's Channel line
        if rec:
            i = next((i for i, c in enumerate(out) if c["channel"] == rec[0]), None)
            if i is not None:
                out.insert(0, out.pop(i))
                out[0]["recommendedBy"] = rec[1]
                for j, c in enumerate(out):
                    c["recommended"] = j == 0
        why = self.refusal(url, found)
        if why:
            # the card is still shown, and says why it can't be chosen; like a failed link check it
            # comes last and is never Recommended (R16.3.2), so the first card is one that installs
            for c in out:
                if c["channel"] == "flatpak":
                    c["unavailable"] = why
                    c.pop("recommendedBy", None)
            out.sort(key=lambda c: bool(c.get("unavailable")))
            for j, c in enumerate(out):
                c["recommended"] = j == 0 and c.get("state") != channels.MISMATCH and not c.get("unavailable")
        for c in out:
            self._dress(c, releases)
        return out

    def _dress(self, c: dict, releases: list[dict]) -> None:
        """What a channel's card shows beside its link and facts (R16.3.1): its label, who updates it, and how far a
        package is behind the project."""
        if c["channel"] == "package":
            pv = channels.project_version(self.manager, c.get("version", ""))
            c["behind"] = channels.releases_behind(releases, pv) if pv else 0
            c["distro"] = self.distro
            c["managerName"] = self.manager or "apt"
        if c["channel"] in ("flatpak", "package"):
            c["updater"] = self.updater(c["channel"])
            c["label"] = ("Flathub" if c.get("remote", "flathub") == "flathub" else c.get("remote")) \
                if c["channel"] == "flatpak" else f"{self.distro} package"

    def more_cards(self, url: str, releases: list[dict]) -> list[dict]:
        """The cards of the channels other Trusts link for the app (channels.other_links), which the install dialog
        shows once "Show additional channels…" is clicked (R4.9.2; the owner's decision, #1158). Each as a channel's
        card is (R16.3.1), with its own link's check and facts, "linkedBy" the Trust whose line it is and "linkedSays"
        the card's words of who links it ("Recommended by <Trust>", or by how many: channels.recommended_by), never
        Recommended, and "unavailable" as the app's own Flatpak card has it (R16.3.4). None in the tour, whose
        channel facts are made up."""
        if not self.enabled or self.fake:
            return []
        out = []
        for link in channels.other_links(self.db, url, self.links(url), self.manager):
            one = {link.kind: link}
            c = channels.channel_card(link, channels.get_check(self.db, url, link.kind, link.value, link.remote),
                                      self.facts(url, one).get(link.kind))
            c["recommended"], c["linkedBy"] = False, link.via
            c["linkedSays"] = channels.recommended_by(link.extra.get("by") or [link.via])
            if link.kind == "flatpak" and flatpak.available():
                try:
                    why = install.remote_refusal(link.remote)
                except Exception:      # noqa: BLE001 — as for refusal(): never break the dialog; the install says it then
                    log.exception("the Flatpak remote of %s", url)
                    why = ""
                if why:
                    c["unavailable"] = why
            self._dress(c, releases)
            out.append(c)
        return out

    def summary(self, url: str) -> list[dict]:
        """The channels an app has, for the App Detail panel (R16.6.1)."""
        found = self.links(url)
        checks = self.checks(url, found) if found else {}
        out = []
        for k, l in found.items():
            c = checks.get(k, {})
            if k == "flatpak":
                flag = c.get("verified")
                label = ("Flathub" if l.remote == "flathub" else l.remote) + \
                    (" · verified" if flag else " · community" if flag is not None else "")
            else:
                label = f"{self.distro} package"
            out.append({"kind": k, "label": label, "value": l.value, "check": c.get("state", ""), "detail": c.get("detail", ""),
                        "source": l.source, "via": l.via, "verified": c.get("verified")})
        return out

    def explore(self, http, service: str, q: str) -> dict:
        """Explore on Flathub or the distribution (R16.2.3)."""
        if self.fake:
            res = (self.fake.get("explore") or {}).get(service)
            if res is not None:
                ms = res.get("matches", [])
                return {"matches": [{**explore.Match("", "", "", "").dict(), **m} for m in ms],
                        "error": res.get("error", ""), "note": res.get("note", "")}
        return explore.search(http, service, q, catalog=self.catalog())
