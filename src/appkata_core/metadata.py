"""App metadata from a repository: icon, hero image, summary (R3)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote, urlsplit, urlunsplit

# A badge by its address, which often has no extension, so nothing else tells one from a picture. The charts
# and counters a README embeds the same way are badges too (a star history, a contributors' chart, a count of
# visits): once an address needed no image extension, one of them was the hero of a project whose README has no
# screenshot (PR #1096's review, P1-6).
#
# A badge is known three ways, and by nothing else of its address:
# - by the service that draws it, which is the address's host (`_BADGE_HOST`, `_badge_host`), or its host and the
#   start of its path where the host serves other things too (`_BADGE_AT`): a list, which misses the next service;
# - by a folder of its path named `badge`, `badges`, `button` or `buttons` (`_BADGE_FOLDERS`), which is how the
#   services not listed route theirs (GitLab's own pipeline badge, Woodpecker's and Drone's `/api/badges/`,
#   Zenodo's, Codacy's, Code Climate's, a store's buttons), where the address is no file of a repository and
#   its file isn't named like a screenshot;
# - by its file's name, the last part of the address, as a README image's other words are read (R3.3): a whole
#   word of it (`_BADGE_WORDS`), or a store button's name (`_BADGE_NAME`).
# One pattern was searched in the whole address, and several of its entries are names that a project, an owner
# or a folder has too: Weblate's own repository, Shields', Star History's, Repology's, `acme/visitor-log` and any
# `docs/badges/` folder lost every README image, a screenshot among them (pass 2 of #1096's review, P2-10).
# That fix then searched its words anywhere in the host, which carries a project's or an owner's name as often
# (`badgerteam.github.io`, `shieldsup.gitlab.io`, `visitor-log.readthedocs.io`, Weblate's own `weblate.org`), and
# read nothing of the path, so the badges routed by a folder became hero candidates (pass 3, P3-15 and P3-14);
# Azure Pipelines' status badge, which has no image extension and no badge word, had been one since an address
# needed no extension (P3-29).
_BADGE_HOST = re.compile(
    r"(^|\.)(shields\.io|badgen\.net|visitorbadge\.io|bestpractices\.dev|coreinfrastructure\.org|"
    r"travis-ci\.(org|com)|circleci\.com|codecov\.io|coveralls\.io|poser\.pugx\.org|pepy\.tech|goreportcard\.com|"
    r"pkg\.go\.dev|api\.reuse\.software|scrutinizer-ci\.com|contrib\.rocks|ko-fi\.com|buymeacoffee\.com|repology\.org|"
    r"star-history\.com|starchart\.cc|repobeats\.axiom\.co|komarev\.com|profile-counter\.glitch\.me|deps\.rs|builds\.sr\.ht|"
    r"dcbadge\.vercel\.app|dcbadge\.limes\.pink|"
    # (each of these read in a real README first: pass 4 of #1096's review, question 7: A)
    # (...and the Microsoft Store's badge has a second address as widely written, he55/DreamScene2's README among
    # others: pass 5, P5-10)
    r"cirrus-ci\.com|fossa\.com|joss\.theoj\.org|deploytodo\.com|get\.microsoft\.com|getbadgecdn\.azureedge\.net)$|"
    r"^hosted\.weblate\.org$|^github-readme-[a-z0-9-]+\.(vercel\.app|herokuapp\.com)$", re.I)
# (a host whose first label is the name of whoever publishes there: no word of it says what the host serves)
_PAGES_HOST = re.compile(r"\.(github\.io|gitlab\.io|readthedocs\.io|netlify\.app|pages\.dev|codeberg\.page)$", re.I)
_BADGE_LABEL = frozenset("badge badges".split())        # a `-` part of a service's first label (`visitor-badge.laobi.icu`)
_BADGE_LABELS = frozenset("hits translate bestpractices".split())       # a service's whole first label (`hits.sh`)
# (matched on the host and the path as it reads unescaped: Azure Pipelines writes a pipeline in a folder as
# `_apis/build/status%2F<folder>%2F<name>`, which the escaped path hid from its route: pass 4 of #1096's review, P4-14)
_BADGE_AT = re.compile(r"(^|\.)(sonarcloud\.io/api|appveyor\.com/api|liberapay\.com/assets|snapcraft\.io/static|f-droid\.org/badge|"
                       r"opencollective\.com/[^/]+/(backers|sponsors)|aka\.ms/deploytoazurebutton|"
                       r"paypalobjects\.com/[^/]+/i/btn|discord(app)?\.com/api/guilds|"
                       r"(dev\.azure\.com|visualstudio\.com)/.+/_apis/build/status)(/|\.|$)", re.I)
_BADGE_FOLDERS = frozenset("badge badges button buttons".split())
# An address of a file of a repository, whose path holds the repository's own names (a folder `badges` of it is no
# service's route): a forge's address of a file, by the form each forge gives it, and a copy of one on a CDN that
# serves repositories' files by owner and name (pass 4 of #1096's review, question 6: B).
#
# The forges' forms were told by `raw`, `blob` or `media` as any folder of any address, which a GitLab group, a
# project or a branch is named too: the pipeline badge of a group `media` or of a branch `media`, and any
# service's badge under a site's `/media/` folder, were taken for a repository's file and were hero candidates
# (P4-15). And one host was named, `raw.githubusercontent.com`: GitHub's older `raw.github.com`, which older
# READMEs still write and which redirects there, has no `/raw/` in its path, so a screenshot under a `buttons`
# folder there was a badge (P4-32).
#
# R3.3 names the services, and the code knew one host and one form of each: GitHub's address of a file kept in Git
# LFS (`media.githubusercontent.com/media/<owner>/<project>/<ref>/`, which `/media/` as any folder had excused
# until P4-15), jsDelivr's other hosts of the same copy (`fastly.`, `gcore.`), Statically's copies of GitLab's and
# Bitbucket's files (`/gl/`, `/bb/`), githack's other hosts (`gl.`, `glcdn.`, `bb.`, `bbcdn.`) and GitLab's older
# form without `/-/` for a project under a subgroup each made a screenshot under a `buttons` folder a badge
# (pass 5, P5-9). The older form is read at any depth, which a project named `raw` or `blob` under a subgroup has
# too, in the address of its pipeline badge (what held of P4-15): GitLab's own badge routes are told first, and
# are never a file.
_RAW_HOSTS = frozenset({"raw.githubusercontent.com", "raw.github.com", "media.githubusercontent.com"})
_A_FORGES_FILE = re.compile(
    r"^(/[^/]+){2,}?/(raw|blob)/"                           # GitHub, Bitbucket, Forgejo and Gitea (`raw/<ref>/`), an older GitLab
    r"|/-/(raw|blob)/"                                      # GitLab, under any depth of groups
    r"|^/[^/]+/[^/]+/(raw|media|src)/(branch|tag|commit)/", re.I)      # Gitea and Forgejo
_GITLABS_BADGE = re.compile(r"/badges/[^/]+/(pipeline|coverage)\.svg$|/-/badges/release\.svg$", re.I)
_A_CDNS_COPY = re.compile(r"^(([a-z0-9-]+\.)?jsdelivr\.net/gh|cdn\.statically\.io/(gh|gl|bb)|([a-z0-9-]+\.)?githack\.com)/", re.I)


def _a_repositorys_file(host: str, path: str) -> bool:
    host = host.lower()
    if _GITLABS_BADGE.search(path):
        return False
    return host in _RAW_HOSTS or bool(_A_FORGES_FILE.search(path)) or bool(_A_CDNS_COPY.search(host + path))


# The hosts where a path starts with an owner's name and then a project's, which are no folder of the badge
# rule, as a pages host's first label is none of the host rule (R3.3): with the Source's own host
# (:func:`_names_first`). Every part of the path was a folder of the rule, and since P4-13 a badge word as a
# word of a part counts: a project named `vue-buttons` or `badge-maker`, or an owner `badge-team`, lost every
# image of its own pages site (`acme.github.io/vue-buttons/window.png`) and of the forge's upload address
# (`github.com/acme/vue-buttons/assets/...`) as badges (pass 5 of #1096's review, P5-8). Two edges stay: a user
# site's own root folder (`acme.github.io/buttons/`) is read as a project's name, and a project under a GitLab
# subgroup has its name one part further than is passed over.
_FORGE_HOSTS = frozenset({"github.com", "gitlab.com", "codeberg.org", "bitbucket.org"})


def _names_first(host: str, forge: str = "") -> int:
    """How many of a path's first parts on this host name an owner or a project: two on a forge's own host (the
    ones everybody knows, and `forge`, the Source's), one on a pages host, none elsewhere."""
    host = host.lower()
    plain = host[4:] if host.startswith("www.") else host
    if plain in _FORGE_HOSTS or (forge and host == forge.lower()):
        return 2
    return 1 if _PAGES_HOST.search(host) else 0
_BADGE_WORDS = frozenset("badge badges visitor visitors button buttons".split())
_BADGE_NAME = re.compile(r"get-it-on|download-on|^deploy\.svg$", re.I)


def _badge_host(host: str) -> bool:
    """Whether a host is a badge service's own: one of the list, or one named as such a service by its first
    label (`badge.fury.io`, `badges.gitter.im`, `hits.sh`, `translate.example.org`), unless the host is one whose
    first label is a project's or an owner's name (`badgerteam.github.io`)."""
    if _BADGE_HOST.search(host):
        return True
    first = host.split(".")[0].lower()
    return not _PAGES_HOST.search(host) and (first in _BADGE_LABELS or bool(_BADGE_LABEL & set(first.split("-"))))


def _is_badge(url: str, forge: str = "") -> bool:
    """Whether a README image's address is a badge's, a chart's or a counter's: by the service it is asked of,
    by a badge folder of a service's path, or by its file's name. An address with no host (a file of the
    repository) is judged by its name alone. `forge` is the host of the Source whose README it is, where known."""
    name = _file_name(url)
    if re.match(r"(?:[a-z][a-z0-9+.-]*:)?//", url, re.I):
        try:
            parts = urlsplit(url)
            host = parts.hostname or ""
        except ValueError:
            return False
        if host and (_badge_host(host) or _BADGE_AT.search(host + unquote(parts.path))):
            return True
        # a folder is read as a file's name is: a badge word is one as a whole word of it (`project_badges`,
        # `status-badges`). Only a folder named by the word alone counted, so SonarQube's badges, which its
        # servers route through `/api/project_badges/` and `/images/project_badges/`, were hero candidates
        # (pass 4 of #1096's review, P4-13). Its words are the ones a file's name has, split the same way (at a
        # capital too: `projectBadges/` as `projectBadges.svg`), so R3.3's "a whole word of its name" is one
        # rule for both (pass 5, P5-12); and the parts that name an owner or a project are no folder (P5-8).
        folders = {word.lower() for part in parts.path.split("/")[1:-1][_names_first(host, forge):] for word in _WORD.findall(unquote(part))}
        if (host and folders & _BADGE_FOLDERS and not _a_repositorys_file(host, parts.path)
                and not _A_SCREENSHOT.search(name.lower())):
            return True
    return bool(_BADGE_NAME.search(name)) or any(w.lower() in _BADGE_WORDS for w in _WORD.findall(name))


IMG_MD = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
IMG_HTML = re.compile(r"<img\b[^>]*?\bsrc\s*=\s*[\"']([^\"']+)[\"']", re.I)
RASTER = re.compile(r"\.(png|jpe?g|webp|gif|svg)(\?.*)?$", re.I)
_HAS_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,5}$")


def _may_be_an_image(url: str) -> bool:
    """Whether a README image's address may be an image: one that ends as an image file does, or
    has no extension at all, which is how the images GitHub hosts for a README are addressed
    (`…/user-attachments/assets/<id>`). What it answers is an image by its bytes, when it is
    kept (sync._ext). An address that ends as another kind of file (`.mp4`, `.pdf`) is none."""
    plain = url.split("#")[0]
    return bool(RASTER.search(plain)) or not _HAS_EXTENSION.search(plain.split("?")[0].rstrip("/").rsplit("/", 1)[-1])


_LINKED_IMAGE = re.compile(r"\[\s*!\[[^\]]*\]\([^)]*\)\s*\]\([^)]*\)")


def _opens_no_prose(line: str) -> bool:
    """Whether a line is one R3.4.1 skips by itself: a heading, images alone (badges among them),
    or HTML tags alone."""
    if re.match(r"^#{1,6}(\s|$)", line) or re.fullmatch(r"(<[^>]*>\s*)+|<h[1-6]\b[^>]*>.*</h[1-6]>", line, re.I):
        return True
    return bool(IMG_MD.search(line)) and not IMG_MD.sub("", _LINKED_IMAGE.sub("", line)).strip()


def summary(markdown: str, fallback: str = "") -> str:
    """The README's first prose paragraph (R3.4.1). A block is judged by what is left of it once
    the heading, image and HTML-only lines it opens with are passed over: it was judged by its
    first line and skipped whole, so a description right under its heading, with no blank line
    between, was lost (CR1 #283)."""
    text = re.sub(r"<!--.*?-->", "", markdown or "", flags=re.S)
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    paras, cur = [], []
    for line in text.splitlines():
        if line.strip():
            cur.append(line.strip())
        elif cur:
            paras.append(cur); cur = []
    if cur:
        paras.append(cur)
    for p in paras:
        p = [l for l in p if not re.match(r"^\[[^\]]+\]:\s*\S", l)]       # link reference definitions
        while p:
            if len(p) > 1 and re.match(r"^(=+|-+)$", p[1]) and not _opens_no_prose(p[0]):       # a heading by the line under it
                p = p[2:]
            elif _opens_no_prose(p[0]):
                p = p[1:]
            else:
                break
        if not p:
            continue
        first = p[0]
        if first.startswith(("..", "|", ":")) or re.match(r"^[=\-~^*`#]{3,}$", first):  # reStructuredText markup
            continue
        if first.startswith(("#", "|", ">", "- ", "* ", "+ ", "===", "---", "[!", "<p", "<h", "<div", "<img", "<a ", "<picture", ":::")) \
           or re.match(r"^\d+\.\s", first) or re.match(r"^(=+|-+)$", p[-1]) and len(p) <= 2:
            continue
        joined = " ".join(p)
        stripped = IMG_MD.sub("", joined)
        stripped = re.sub(r"<[^>]+>", "", stripped)
        stripped = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", stripped)        # links → text
        stripped = re.sub(r"\[([^\]]*)\]\[[^\]]*\]", r"\1", stripped)
        stripped = re.sub(r"[*_`]{1,3}", "", stripped).strip()
        if len(re.sub(r"[^A-Za-z]", "", stripped)) < 20 or \
                (len(re.findall(r"\s[•·|]\s", stripped)) >= 2 and len(stripped.split()) < 16):   # badges, nav links
            continue
        return re.sub(r"\s+", " ", stripped)
    return fallback


# What a README image's file is named like (R3.3 item 5). The words that leave one out are whole
# words of the name; the ones that mark a screenshot are found anywhere in it.
_NO_HERO = frozenset(word + s for s in ("", "s") for word in (
    "logo", "icon", "avatar", "favicon", "sponsor", "backer", "diagram", "architecture", "flowchart", "chart", "graph", "counter")
) | {"hierarchy", "hierarchies"}
_A_SCREENSHOT = re.compile(r"screen|shot|preview|demo|showcase")
_FIRST = re.compile(r"screen|shot|preview|demo|showcase|ui[-_.]|app[-_.]")
_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])")


def _file_name(url: str) -> str:
    """The name of the file an address ends in: its last path part, unquoted, with no query or fragment."""
    return unquote(url.split("#")[0].split("?")[0].rstrip("/").rsplit("/", 1)[-1])


def _may_be_the_hero(url: str) -> bool:
    """Whether a README image is no logo, icon, sponsor's picture, diagram or chart by its file's
    name: none of those is a whole word of it (`app-icon.svg`, `AppLogo.png`,
    `architecture-diagram.png`), or it is named like a screenshot too (`screenshot-with-icons.png`)."""
    name = _file_name(url)
    return bool(_A_SCREENSHOT.search(name.lower())) or not any(w.lower() in _NO_HERO for w in _WORD.findall(name))


def readme_images(markdown: str, hero: bool = True, forge: str = "") -> list[str]:
    """The README's images that are no badge, Markdown's before HTML's. hero: the ones that may be
    the hero image, in the order they are tried (R3.3 item 5): none named like a logo, an icon or
    a diagram, those named like a screenshot first, a vector drawing after a picture. `forge` is the
    host of the Source whose README it is: a path there starts with an owner's and a project's name.

    Each is judged by its file's name, as R3.3 says, never by the rest of its address: the words
    were looked for in all of it, so a project named `graph-editor` or `photograph`, an owner
    `sponsorship-tools` or a folder `docs/architecture/` left every image out, and a project named
    `my-app-x` had every image first (PR #1096's review, P1-7)."""
    urls = IMG_MD.findall(markdown or "") + IMG_HTML.findall(markdown or "")
    out = [u for u in urls if not _is_badge(u, forge) and _may_be_an_image(u)]
    if hero:      # a logo, sponsor badge or diagram isn't a hero image; screenshots are
        out = [u for u in out if _may_be_the_hero(u)]
        out.sort(key=lambda u: (not _FIRST.search(_file_name(u).lower()), _file_name(u).lower().endswith(".svg")))
    return out


# what an address may hold as it stands: a README's author writes a file's path as the file is named,
# with its spaces and its letters outside ASCII, which no request can carry (CR1 #269). "%" stays, so a
# path written quoted isn't quoted twice, and so do a query and a fragment ("shot.png?raw=true").
_IN_AN_ADDRESS = "/%?#&=+:@,;!$'()*[]"


GITHUB_PAGES = ("github.com", "www.github.com")      # the hosts of GitHub's page for a file, /<owner>/<repo>/blob/<ref>/<path>
_A_FILES_PAGE = re.compile(r"^/([^/]+)/([^/]+)/blob/(.+)$")


def _whole(url: str) -> str:
    """An address a README gives whole, as it is asked for. A link to a file's page on github.com
    becomes the address of the file itself, on raw.githubusercontent.com. That is decided from the
    address's own host and path: it was decided from its text, so any address that held
    "github.com/" and "/blob/" anywhere, in another host's name or in a query, was rewritten into
    one its README never named (CR1 #681). And its path and query are written as an address can be
    sent, as a relative one's are: a space or a letter outside ASCII in them was refused by Http."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return url
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return url
    netloc, path, query = parts.netloc, quote(parts.path, safe=_IN_AN_ADDRESS), quote(parts.query, safe=_IN_AN_ADDRESS)
    page = _A_FILES_PAGE.match(path)
    if page and (parts.hostname or "").lower() in GITHUB_PAGES and port in (None, {"http": 80, "https": 443}[scheme]):
        netloc, path = "raw.githubusercontent.com", "/" + "/".join(page.groups())
    if (netloc, path, query) == (parts.netloc, parts.path, parts.query):
        return url
    return urlunsplit((scheme, netloc, path, query, parts.fragment))


def resolve(url: str, raw_base: str, readme_dir: str = "") -> str:
    """Relative README links against the raw-file URL (R3.4), written as an address can be sent."""
    if re.match(r"^[a-z]+://", url, re.I) or url.startswith("data:"):
        return _whole(url)
    path = url.lstrip("/") if url.startswith("/") else (readme_dir + "/" + url if readme_dir else url)
    parts = []
    for seg in path.split("/"):
        if seg == "..":
            parts and parts.pop()
        elif seg not in ("", "."):
            parts.append(seg)
    return raw_base.rstrip("/") + "/" + quote("/".join(parts), safe=_IN_AN_ADDRESS)


ICON_NAMES = re.compile(r"(^|/)(icon|logo|app[-_]?icon|appicon|[\w.-]*?(?:logo|icon))[-_@]?(\d+x\d+|\d+|square|round|hd)?\.(svg|png)$", re.I)
SKIP_PATHS = re.compile(r"(^|/)(node_modules|vendor|third[-_]?party|thirdparty|external|deps|tests?|docs?/api|"
                        r"\.github/ISSUE|fixtures|examples?|demo|plugins?|addons?|extensions?|i18n|po|translations?)/", re.I)


def icon_candidates(paths: list[str], name: str = "") -> list[str]:
    """Repository files that are probably the app icon, best first (R3.2)."""
    low = name.lower().replace(" ", "")
    scored = []
    for p in paths:
        if SKIP_PATHS.search(p):
            continue
        lp = p.lower()
        s = None
        if re.search(r"fastlane/metadata/[^/]+/[^/]+/images/icon\.png$", lp):
            s = 0
        elif ICON_NAMES.search(p) or (low and re.search(rf"(^|/){re.escape(low)}\.(svg|png)$", lp)):
            s = 10
            if lp.endswith(".svg"):
                s -= 5
            m = re.search(r"(\d+)x(\d+)", lp) or re.search(r"[-_@](\d+)\.png$", lp)
            if m:
                px = int(m.group(1))
                s -= min(px, 512) / 128
            depth = p.count("/")
            s += depth * 0.5
            if re.search(r"(icons?|logos?|assets|data|resources|res|images?|img|art|branding|media|share)/", lp):
                s -= 1
            if re.search(r"symbolic|mono|white|black|dark|light|tray|favicon|small|16|22|24", lp):
                s += 4
            if re.search(r"(^|/)(docs?|sphinx|website|site|www|web|blog|press)/", lp):     # documentation logos
                s += 4
            if re.search(r"linux/icons|appiconset|hicolor|/apps/|packaging|flatpak|snap/gui", lp):  # the shipped app icon
                s -= 2
            if low and low in lp.replace("-", "").replace("_", ""):
                s -= 2
            stem = re.sub(r"[-_@]?(\d+x\d+|\d+)$", "", lp.rsplit("/", 1)[-1].rsplit(".", 1)[0])
            tokens = [t for t in re.split(r"[^a-z0-9]+", name.lower()) if len(t) >= 3]
            if stem not in ("icon", "logo", "appicon", "app-icon", "app_icon", "app") and \
                    not any(t in stem for t in tokens + ([low] if low else [])):
                s += 5          # "alert-icon", "close-icon": UI icons, not the app's
            if re.search(r"(^|/)build/icons?\.(png|svg)$|(^|/)build/icons/", lp):     # electron-builder's app icon
                s -= 2
        elif re.search(r"(^|/)(hicolor|icons)/(scalable|512x512|256x256)/apps/[^/]+\.(svg|png)$", lp):
            s = 6
        if s is not None:
            scored.append((s, p))
    scored.sort()
    return [p for _, p in scored]


def hero_candidates(paths: list[str]) -> list[str]:
    out = []
    for p in paths:
        lp = p.lower()
        if re.search(r"fastlane/metadata/[^/]+/[^/]+/images/featuregraphic\.(png|jpe?g)$", lp):
            out.insert(0, p)
        elif re.search(r"(^|/)(screenshot|screenshots|preview|banner|hero|social[-_]?preview)[^/]*\.(png|jpe?g|webp)$", lp) \
                and not SKIP_PATHS.search(p) and not re.search(r"/res/|drawable|mipmap|\.xcassets/", lp):
            out.append(p)
    return out


def metainfo_paths(paths: list[str]) -> list[str]:
    """The repository's AppStream metainfo files, a finished one before a template the build fills
    in (`.in`, and `.in.in`, which meson projects that configure a file and then merge its
    translations keep): a Sync reads the first of them that can be read (R3.2), and a template
    says less. A project whose only metainfo was an `.in.in` had none read (CR1 #645)."""
    found = [p for p in paths if re.search(r"\.(metainfo|appdata)\.xml(\.in)*$", p, re.I) and not SKIP_PATHS.search(p)]
    return sorted(found, key=lambda p: p.lower().endswith(".in"))


# What a build fills in, in a template: @NAME@ (meson, CMake, autotools) and {{ name }}. A value
# that still holds one is no value: `<id>@app-id@</id>` was stored as the app's AppStream ID, which
# then matched no Flatpak or package, and `<name>@NAME@</name>` became the app's name (CR1 #291).
PLACEHOLDER = re.compile(r"@[A-Za-z_][A-Za-z0-9_.-]*@|\{\{[^{}]*\}\}")


def parse_metainfo(xml: str) -> dict:
    """name, summary, icon (remote URL), screenshot URL and id from AppStream metainfo. A name, a
    summary or an id that still holds a template's placeholder is "", as one that isn't there."""
    out: dict = {}
    try:
        root = ET.fromstring(re.sub(r"<\?xml[^>]*\?>", "", xml, count=1).strip())
    except ET.ParseError:
        return out
    def first(tag):      # the component's own element, not <developer><name> and the like
        for el in root.findall(tag):
            if not el.attrib.get("{http://www.w3.org/XML/1998/namespace}lang"):
                text = (el.text or "").strip()
                return "" if PLACEHOLDER.search(text) else text         # a template's value, not filled in yet
        return ""
    out["id"] = first("id")
    out["name"] = first("name")
    out["summary"] = first("summary")
    for el in root.iter("icon"):
        if el.attrib.get("type") == "remote" and el.text:
            out["icon"] = el.text.strip()
            break
    for shot in root.iter("screenshot"):
        img = next((i for i in shot.iter("image") if i.text and i.attrib.get("type", "source") == "source"), None)
        if img is not None:         # the first one, unless a later one is marked as the default (R3.3 item 2)
            default = shot.attrib.get("type") == "default"
            if "screenshot" not in out or default:
                out["screenshot"] = img.text.strip()
            if default:
                break
    return out
