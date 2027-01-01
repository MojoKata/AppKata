# R3. App metadata

R3.1. For each app, AppKata reads the following from the project and caches it (R1.8):

- An icon (small, 32–128 px).
- A high-resolution hero image (about 1280 × 640).
- The README.
- The latest release's notes.

R3.1.1. **Where an image is fetched from.** The icon and the hero image come from addresses the
project or its forge names: its metainfo's icon and screenshot, its README's images, the owner's
avatar. Only http and https addresses are asked for, and only those whose host part, all that
comes between the `//` and the first `/` after it, is a host and its port and nothing else, the
Source's own host's too: a name, with its escapes decoded, whose IDNA form, the one its lookup and a
proxy are sent, is ASCII letters, digits, `-`, `_` and dots, and doesn't change when the name is
written in lower case, so a name in any script is asked for, and one with no IDNA form (an empty
part, as in `a..b`, or a part of more than 63 characters), or of more than 253 characters, a final dot apart, in its IDNA form or as it is written, or whose IDNA form has an empty part
(`a‥b`'s is `a..b`), isn't, though a name's one final dot is its own; or an IPv6 address in brackets, as
they are written and not escaped; then a `:` and the port where it names one; all of it at most 300
characters, its escapes decoded, which no host and its port is more than. So none with a user part
before its host (`user@` or `10.0.0.5%2f@`), a `\` in its host, escaped brackets
(`%5b127.0.0.1%5d`), or a `?` or `#` right after its host with no path
(`images.example.com?@10.0.0.5`) is asked for: a proxy is sent all of a host part, and may read
another host out of it. Nor is one with a tab or a line break in its `//` or its host part, which one
reading of an address drops and another keeps. Nor is a name that holds, in lower case, `ß`, `ς`, a
zero-width non-joiner (U+200C) or a zero-width joiner (U+200D), the four characters that IDNA 2003,
by which AppKata writes a name in its IDNA form, and IDNA 2008, by which registries and browsers
write it, read apart: such a name is two hosts, and `straße.example` is `strasse.example` by IDNA
2003 and `xn--strae-oqa.example` by IDNA 2008. It is refused, with a message that says so, wherever
a host is judged: an address, a redirect, the Source's own host, and the host a token is typed for (R11.1.6).
Written in its IDNA 2008 form, which is ASCII, it is asked for. Nor is any other name that is not one name in every reading of IDNA, by the rule a Trust's https address has (R7.6.1): one with a character outside ASCII that is no letter, mark or digit IDNA 2003 maps as today's tables do (a letter it doesn't know, as in `aꮀb.example`; a symbol; another script's dot), or with a part IDNA 2008 has no name for. It is refused wherever an address or a redirect is judged, and in its IDNA form it is asked for. A refusal says what works (R5.5.2), and names the address by its host and port alone, where it has them:
"Address unsupported: must be an http or https address", "Address unsupported: host must be a name
or an address:port", "Address unsupported: user name is not allowed (images.example.com)"; for a
name that is two hosts, or another by another reading, "Address unsupported (straße.example): …
(write the host in its IDNA 2008 form, xn--…)"; and for an answer larger than is read of one,
"Response unsupported: must be at most 8 MB (images.example.com)", an image's limit. None is asked for whose host stands for a
loopback, private or link-local address, or another address that isn't public, unless it is the
Source's own host (a forge on the user's own network), on the Source's own port. The Source's own
port is the one its host names, or https's 443 where it names none; an address is on the port it is
asked on, whatever its scheme, so one in plain `http://` with the Source's name and no port is on
port 80, and isn't the Source's. A redirect is held to the same rule. A host is read as it is sent,
and sent as it is read, wherever it is sent (its lookup, the Host header, a proxy's CONNECT and the
address a proxy is sent over http): with its escapes decoded, in lower case, and a name in its IDNA
form. So `%31%30.0.0.5` is `10.0.0.5`, and `गिट.example` is sent in its IDNA form,
`xn--31bq9g.example`. The Source's own host is read so too: an address, or a redirect, is the
Source's own host in whichever form it is written, in its IDNA form or its script, escaped, or in
either case, so `xn--bung-zra.lan` and `übung.lan` are one host, and so are `git.example` and
`%67it.example`. Behind a proxy, the proxy looks a host's
name up: a name this computer can't look up is asked for through the proxy, and one this computer
finds to be such an address, or `localhost`, is still refused. Of the hosts this computer can't look
up, only a plain name is left to the proxy: ASCII letters, digits, `-`, `_` and dots, whose last
part isn't a number, in the form it is sent, so a name in any script is one (`übung.example.org`,
sent as `xn--bung-zra.example.org`). Any other is refused, such as an address with a trailing dot,
an IPv6 zone or a port inside the host. Which hosts are reached directly, and not through the
proxy, is the system's to say: `no_proxy`, or the bypass list of Windows' or macOS' own settings,
each read as Python's urllib reads it, its entries compared with the host in its IDNA form and in
its script, composed (NFC), so `übung.example` and `xn--bung-zra.example` each name the host
`übung.example`; an entry in another Unicode form of the name, decomposed (NFD) or full-width,
names no host. An image that is refused is passed over for the next one in R3.2's or
R3.3's list.

R3.2. **Icon.** AppKata uses the first one it finds:

1. The manifest (R2.7).
2. AppStream `*.metainfo.xml` (`<icon>`).
3. Fastlane metadata (`fastlane/metadata/**/images/icon.png`).
4. An icon file at the repo root or in `assets/`, `icons/`, `data/` (`icon.svg`, `icon.png`,
   `logo.*`).
5. The owner's avatar: on a GitLab the project's own avatar, and its namespace's (its group's
   or its user's) where it has none.
6. A generated tile: the app's initial on a gradient chosen from a hash of its Source URL.

R3.2.1. **The metainfo.** The AppStream metainfo is a `*.metainfo.xml` or `*.appdata.xml` file
of the repository. A template of one, which the project's build fills in, counts too
(`*.metainfo.xml.in`, `*.metainfo.xml.in.in`), behind a finished file where both are there. A
name, a summary or an ID that still holds a placeholder of the build's (`@NAME@`, `{{ name }}`)
is skipped, as one that isn't there: the app's ID links its Flatpak or package (R16.1.3), and a
placeholder would link none. A Sync that couldn't fetch a metainfo the repository lists keeps what
the last one took from it (the ID, the name, the summary, and the addresses of its icon and
screenshot), and so does one whose list of files was cut short and names no metainfo (R2.7.1):
each stands where the metainfo's own would, in the orders of R3.2, R3.3, R3.4 and R3.5, so what
comes before it still comes first, and where the kept address of its icon or its screenshot
doesn't answer, the icon or hero the last Sync kept stays, and nothing after it in the order is
tried. What is kept is the one file's that gave it, and stands in
for that file alone: a template behind it isn't read in its place, and another metainfo file
that couldn't be fetched (a renamed one) keeps nothing of it. Only a file that is gone, or that
says it no longer, takes them away.

R3.3. **Hero image.** AppKata uses the first one it finds:

1. The manifest.
2. The first AppStream screenshot, or the one marked as the default.
3. Fastlane `featureGraphic.png`.
4. An image file of the repository named `screenshot*`, `screenshots*`, `preview*`, `banner*`,
   `hero*` or `social-preview*` (`.png`, `.jpg`, `.jpeg` or `.webp`). Of items 3 and 4 together,
   the first two files are tried.
5. An image of the README that is no badge, nor a chart or a counter a service draws (a star
   history, a count of visits). A badge is one whose address is a badge service's own (by its host,
   or its host and a part of its path: AppKata keeps a list of such services, and takes a host
   whose first label is `badge`, `badges`, `hits`, `translate` or `bestpractices`, or has `badge` or
   `badges` as a part between hyphens, for one, unless the host is one where the first label is a
   project's or an owner's name: `github.io`, `gitlab.io`, `readthedocs.io`, `netlify.app`,
   `pages.dev` or `codeberg.page`); or one with a folder in its path that is named `badge`, `badges`,
   `button` or `buttons`, or has one of them as a whole word of its name (`project_badges`), where
   the folder comes after the parts of the path that name an owner or a project (the first part on
   one of those hosts; the first two on `github.com`, `gitlab.com`, `codeberg.org`, `bitbucket.org`
   and the Source's own host), the address is no file of a repository (a relative address, a
   forge's address of a file, GitLab's own pipeline, coverage and release badges excepted, or a
   copy of a repository's file on jsDelivr, githack or Statically) and the file's name has none of
   `screen`, `shot`, `preview`, `demo` and `showcase`; or one whose
   file is named like one (`badge`, `button` or `visitor`, or their plurals, as a whole word of the
   name, `get-it-on`, `download-on`, `deploy.svg`). Markdown images (`![…](…)`) come before HTML ones
   (`<img>`), wherever each stands. Each is judged by its file's name, the last part of its
   address, and never by the project's name or a folder's: those named like a logo, an icon, an
   avatar, a sponsor's, a diagram, a chart or a counter (the word is a whole word of the name)
   are left out, unless `screen`, `shot`, `preview`, `demo` or `showcase` is in the name too
   (`screenshot-with-icons.png`); those named like a screenshot (one of those five anywhere in the
   name, or `ui` or `app` before a `-`, `_` or `.`) come first, a picture before a vector drawing;
   and the first three are tried. An
   address needs no image extension (the images GitHub hosts for a README have none): what it
   answers is an image by its bytes.
6. A generated banner from the icon's colors.

R3.4. **README.**

- The README is the file at the repository's root named `readme`, in capitals or small letters, with
  no ending or one of `.md`, `.markdown`, `.rst` and `.txt`; of several, `README.md` comes first.
  Where the forge cut the list of files short (R2.7.1), it is asked for by its usual names, and
  where none of them answers, the README the last Sync read stays.
- The README is rendered as Markdown, without images and without HTML, as R5.2.2 says of all
  Markdown the window draws.
- The images read for the hero image (R3.3) are resolved against the repository's raw-file URL at
  the default branch. A relative link in the README's text is not resolved: clicked, it is refused
  as any text that names no scheme is (R1.3).

R3.4.1. The **summary** is the README's first prose paragraph. Headings, badge-only lines,
images and HTML-only blocks are skipped. A heading, an image or an HTML-only line that opens a
paragraph is passed over, and the prose under it counts: a description may follow its heading
with no blank line between. If there isn't one, the summary is the metainfo's summary (R3.2.1),
then the forge's project description.

R3.5. **Name.** An app has one name wherever it is shown: its tile, its rows, the App Detail
panel, Audit entries, and, for a new install, its folder, launcher and command link (an
installed app keeps the ones it was installed with). It is the first of:

1. The App name your own review gives it (R10.1.1).
2. The App name a Trust gives it: of the Trusts that list it and whose reviews count (R10.5),
   the first in their order, by Score and then by name (R7.6.7).
3. The project's own name: its manifest's (R2.7.1), else its AppStream metainfo's `<name>`
   (R3.2.1), else its repository's name on its forge.
4. Before its first Sync, the name it was installed by.
5. The last part of its URL.

So a Trust's name for an app comes before the project's own, for a Source of your own too, and
a Trust that changes the name renames the app at the next Sync.
