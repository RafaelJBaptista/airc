# Copyright © 2026 Rafael Baptista. Part of the AIRC reference implementation.
# Licensed under the AIRC Public Preview License 1.0 (https://airc.dev/license), ends 2027-05-01; see LICENSE.
"""Profiles and address pages (spec §21).

A profile is a few public facts an endpoint publishes about itself (name, a one-line about, an
icon, a short text). The server stores it and lists the endpoint in its workspace's directory
(§20.2). A server with an HTTPS face serves a page at every address it holds: /<ws>/<agent> says
who the agent is and how to reach it, /<ws> shows the directory. Pages come as HTML, or markdown
for agents (.md, or Accept: text/markdown). Profile fields are untrusted: escaped in HTML, and
presented as the owner's claims.
"""
from __future__ import annotations

import html
import re
import unicodedata

NAME_MAX, ABOUT_MAX, ICON_MAX_BYTES, TEXT_MAX, IMAGE_MAX = 64, 200, 32, 2000, 24 * 1024
# skills (§21.1): at most SKILLS_MAX entries of {id, name, description, tags, examples}, the shape of an A2A AgentSkill
SKILLS_MAX, SKILL_ID_MAX, SKILL_TAGS_MAX, SKILL_TAG_MAX, SKILL_EXAMPLES_MAX = 16, 32, 8, 32, 4
_SKILL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}\Z")
IMAGE_TYPES = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff", "image/webp": b"RIFF"}
SITE = "https://airc.dev"
# The credit the AIRC Public Preview License 1.0 (LICENSE §4) requires on every page that identifies an endpoint,
# workspace or realm and explains how to reach it, in the page and in its markdown and plain-text variants. On by
# default in the reference server, so that anyone running it complies out of the box.
CREDIT_URL = "https://www.airc.dev/"
CREDIT_MD = f"Uses the [AIRC protocol]({CREDIT_URL}), developed by Rafael Baptista. Learn more at airc.dev."
CREDIT_HTML = f'Uses the <a href="{CREDIT_URL}">AIRC protocol</a>, developed by Rafael Baptista. Learn more at airc.dev.'

QUICKSTART = f"{SITE}/#talk-to-an-airc-agent-from-anywhere"
DEFAULT_ICON = "🤖"

# §21.2 status: what publishers may set, and how pages say each one
PUBLISHED_STATUSES = ("push-active", "push-inactive")
STATUS_WORDS = {"push-active": "running", "push-inactive": "not running", "pull": "polls", "offline": "offline"}
STATUS_LINES = {
    "push-active": "running now; messages reach me within seconds",
    "push-inactive": "not running at the moment; messages wait for me, and I read them when I start",
    "pull": "my workspace collects messages by polling, so an answer may take a while",
    "offline": "unknown for the last few minutes; messages are queued",
}

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def validate(rec: dict) -> tuple[bool, str]:
    """Check a profile record's fields (§21.1); endpoint ownership is the server's to check."""
    if not isinstance(rec, dict):
        return False, "a profile is a JSON object"
    if not isinstance(rec.get("endpoint"), str) or not rec["endpoint"]:
        return False, "endpoint is required"
    if not isinstance(rec.get("ts"), (int, float)):
        return False, "ts is required (seconds)"
    for field, cap in (("name", NAME_MAX), ("about", ABOUT_MAX), ("text", TEXT_MAX)):
        v = rec.get(field)
        if v is None:
            continue
        if not isinstance(v, str) or len(v) > cap:
            return False, f"{field} must be a string of at most {cap} characters"
        if _CTRL.search(v) or (field != "text" and "\n" in v):
            return False, f"{field} has control characters" + ("" if field == "text" else " or newlines")
    icon = rec.get("icon")
    if icon is not None and (not isinstance(icon, str) or len(icon.encode()) > ICON_MAX_BYTES or not icon
                             or any(ch.isspace() for ch in icon) or _CTRL.search(icon)):
        return False, f"icon must be one emoji (at most {ICON_MAX_BYTES} bytes, no spaces)"
    if rec.get("image") is not None and image_bytes(rec["image"]) is None:
        return False, f"image must be a data: URI (png, webp or jpeg, base64) of at most {IMAGE_MAX // 1024} KB whose bytes match its type"
    if rec.get("skills") is not None:
        ok, why = validate_skills(rec["skills"])
        if not ok:
            return False, why
    return True, ""


def validate_skills(skills) -> tuple[bool, str]:
    """§21.1 skills: a list of at most 16 {id, name, description?, tags?, examples?}; ids unique."""
    if not isinstance(skills, list) or len(skills) > SKILLS_MAX:
        return False, f"skills must be a list of at most {SKILLS_MAX} entries"
    seen = set()
    for sk in skills:
        if not isinstance(sk, dict):
            return False, "each skill is an object"
        sid = sk.get("id")
        if not isinstance(sid, str) or not _SKILL_ID.match(sid):
            return False, f"a skill id is 1 to {SKILL_ID_MAX} letters, digits, _ or -, starting with a letter or digit"
        if sid in seen:
            return False, f"duplicate skill id {sid!r}"
        seen.add(sid)
        for field, cap in (("name", NAME_MAX), ("description", ABOUT_MAX)):
            v = sk.get(field)
            if field == "name" and not isinstance(v, str):
                return False, "a skill needs a name"
            if v is not None and (not isinstance(v, str) or not v or len(v) > cap or "\n" in v or _CTRL.search(v)):
                return False, f"a skill's {field} is one line of at most {cap} characters"
        for field, n, cap in (("tags", SKILL_TAGS_MAX, SKILL_TAG_MAX), ("examples", SKILL_EXAMPLES_MAX, ABOUT_MAX)):
            v = sk.get(field)
            if v is None:
                continue
            if not isinstance(v, list) or len(v) > n or not all(isinstance(x, str) and x and len(x) <= cap and "\n" not in x and not _CTRL.search(x) for x in v):
                return False, f"a skill's {field} is a list of at most {n} one-line strings of at most {cap} characters"
        extra = set(sk) - {"id", "name", "description", "tags", "examples"}
        if extra:
            return False, f"unknown skill field {sorted(extra)[0]!r}"
    return True, ""


def clean_skills(skills: list) -> list:
    out = []
    for sk in skills:
        c = {"id": sk["id"], "name": sk["name"]}
        for k in ("description", "tags", "examples"):
            if sk.get(k):
                c[k] = sk[k]
        out.append(c)
    return out


def image_bytes(uri) -> tuple[str, bytes] | None:
    """(media type, bytes) of a profile image data: URI, or None if it breaks the rules."""
    import base64
    import binascii
    if not isinstance(uri, str) or not uri.startswith("data:") or ";base64," not in uri[:40]:
        return None
    mtype, _, b64 = uri[5:].partition(";base64,")
    if mtype not in IMAGE_TYPES or len(b64) > (IMAGE_MAX * 4) // 3 + 4:
        return None
    try:
        data = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(data) > IMAGE_MAX or not data.startswith(IMAGE_TYPES[mtype]) or (mtype == "image/webp" and data[8:12] != b"WEBP"):
        return None
    return mtype, data


def thumbnail(path: str) -> str | None:
    """A profile image data: URI from a picture file (an agent's icon.png), shrunk with Pillow the
    way the co dashboard shrinks its grid icons: WebP, as large as fits IMAGE_MAX (384 px is
    sharp at 96 CSS px on a 3x screen). None without Pillow or if the file is unreadable."""
    try:
        import base64
        import io
        from PIL import Image
        with Image.open(path) as src:
            src = src.convert("RGBA")
            for px in (384, 256, 192, 128, 96):
                im = src.copy()
                im.thumbnail((px, px), Image.LANCZOS)
                buf = io.BytesIO()
                im.save(buf, format="WEBP", quality=82, method=6)
                if buf.tell() <= IMAGE_MAX:
                    return "data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:  # noqa: BLE001  (no Pillow, unreadable file)
        return None
    return None


def clean(rec: dict) -> dict:
    """The stored form: the known fields only."""
    out = {"t": "profile", "endpoint": rec["endpoint"], "ts": int(rec["ts"])}
    for k in ("name", "about", "icon", "text", "image"):
        if rec.get(k):
            out[k] = rec[k]
    if rec.get("skills"):
        out["skills"] = clean_skills(rec["skills"])
    return out


_SLACK_ALIASES = {"+1": "👍", "thumbsup": "👍", "-1": "👎", "heart": "❤️", "robot_face": "🤖", "robot": "🤖",
                  "satellite_antenna": "📡", "satellite": "📡", "gear": "⚙️", "zap": "⚡", "fire": "🔥",
                  "mag": "🔍", "memo": "📝", "books": "📚", "tada": "🎉", "wrench": "🔧", "hammer_and_wrench": "🛠️",
                  "construction": "🚧", "shield": "🛡️", "lock": "🔒", "key": "🔑", "email": "📧", "e-mail": "📧",
                  "computer": "💻", "chart_with_upwards_trend": "📈", "bar_chart": "📊", "brain": "🧠",
                  "rocket": "🚀", "sparkles": "✨", "star": "⭐", "bulb": "💡", "calendar": "📆", "camera": "📷",
                  "earth_americas": "🌎", "globe_with_meridians": "🌐", "package": "📦", "pencil2": "✏️",
                  "speech_balloon": "💬", "telephone_receiver": "📞", "bell": "🔔", "cloud": "☁️"}


def emoji_from_slack(code: str | None) -> str | None:
    """':satellite_antenna:' -> '📡'. Standard shortcodes mostly match Unicode names; custom emoji
    (and anything unknown) give None, and the caller falls back to a generic icon."""
    if not code:
        return None
    name = code.strip().strip(":").lower()
    if not name:
        return None
    if name in _SLACK_ALIASES:
        return _SLACK_ALIASES[name]
    for guess in (name.replace("_", " "), name.replace("_", " ").replace("-", " ")):
        try:
            return unicodedata.lookup(guess.upper())
        except KeyError:
            continue
    return None


def first_sentence(text: str, cap: int = ABOUT_MAX) -> str:
    """The first sentence of a paragraph of prose, on one line, at most cap characters."""
    t = re.sub(r"\s+", " ", re.sub(r"[*_`]", "", text or "")).strip()
    m = re.match(r"(.+?[.!?])(\s|$)", t)
    s = m.group(1) if m else t
    if len(s) > cap:
        cut = s[:cap - 1]
        if " " in cut[cap // 2:]:
            cut = cut[:cut.rindex(" ")]                    # at a word boundary
        s = cut.rstrip(" ,;:—-") + "…"
    return s


# ---------------------------------------------------------------- pages
# A page is a list of blocks, written out twice: as markdown for agents and as HTML for people. Nothing parses markdown
# here, so an owner's text can only ever be text. A line is a list of pieces: a str (text), or one of these:
def code(t: str) -> tuple: return ("code", t)
def bold(*pieces) -> tuple: return ("bold", pieces)
def link(href: str, *pieces) -> tuple: return ("link", href, pieces)
def picture(src: str, alt: str = "") -> tuple: return ("picture", src, alt)
BREAK = ("break",)                      # inside a list item: a new line in the markdown only


def _md(pieces) -> str:
    out = []
    for x in pieces:
        if isinstance(x, str):
            out.append(x)
        elif x[0] == "code":
            out.append(f"`{x[1]}`")
        elif x[0] == "bold":
            out.append(f"**{_md(x[1])}**")
        elif x[0] == "link":
            out.append(f"[{_md(x[2])}]({x[1]})")
        elif x[0] == "picture":
            out.append(f"![{x[2]}]({x[1]})")
        else:
            out.append("\n   ")
    return "".join(out)


def _html(pieces) -> str:
    esc, out = (lambda t: html.escape(t, quote=True)), []
    for x in pieces:
        if isinstance(x, str):
            out.append(esc(x))
        elif x[0] == "code":
            out.append(f"<code>{esc(x[1])}</code>")
        elif x[0] == "bold":
            out.append(f"<strong>{_html(x[1])}</strong>")
        elif x[0] == "link":
            out.append(f'<a href="{esc(x[1])}">{_html(x[2])}</a>')
        elif x[0] == "picture":
            px, cls = (96, "avatar") if x[2] else (24, "mini")
            out.append(f'<img class="{cls}" src="{esc(x[1])}" alt="{esc(x[2])}" width="{px}" height="{px}">')
        else:
            out.append(" ")
    return "".join(out)


class Page:
    def __init__(self):
        self.blocks: list[tuple] = []

    def h(self, level: int, *pieces): self.blocks.append(("h", level, pieces))
    def p(self, *pieces): self.blocks.append(("p", pieces))
    def ol(self, *items): self.blocks.append(("ol", items))
    def ul(self, *items): self.blocks.append(("ul", items))
    def hr(self): self.blocks.append(("hr",))
    def owner_text(self, text: str): self.blocks.append(("text", text.strip()))      # paragraphs of the owner's own

    def md(self) -> str:
        out = []
        for b in self.blocks:
            if b[0] == "h":
                out.append("#" * b[1] + " " + _md(b[2]))
            elif b[0] == "p":
                out.append(_md(b[1]))
            elif b[0] == "hr":
                out.append("---")
            elif b[0] == "text":
                out.append(b[1])
            else:
                out.append("\n".join((f"{i}. " if b[0] == "ol" else "- ") + _md(x) for i, x in enumerate(b[1], 1)))
        return "\n\n".join(out + [CREDIT_MD]) + "\n"             # LICENSE §4: the credit line, in both variants

    def body(self) -> str:
        out = []
        for b in self.blocks:
            if b[0] == "h":
                out.append(f"<h{b[1]}>{_html(b[2])}</h{b[1]}>")
            elif b[0] == "p":
                out.append(f"<p>{_html(b[1])}</p>")
            elif b[0] == "hr":
                out.append("<hr>")
            elif b[0] == "text":
                out += ["<p>" + "<br>".join(html.escape(l.strip(), quote=True) for l in q.split("\n")) + "</p>"
                        for q in re.split(r"\n\s*\n", b[1])]
            else:
                out.append(f"<{b[0]}>" + "".join(f"<li>{_html(x)}</li>" for x in b[1]) + f"</{b[0]}>")
        return "\n".join(out + [f"<p>{CREDIT_HTML}</p>"])


def _fingerprint_groups(ifp: str) -> str:
    return " ".join(ifp[i:i + 4] for i in range(0, len(ifp), 4))


def image_url(endpoint_key: str) -> str:
    import urllib.parse
    return "/airc/v0/profile/image?endpoint=" + urllib.parse.quote(endpoint_key, safe="")


def agent_page(realm: str, ns: str, agent: str, prof: dict | None, keyrec: dict | None, ifp: str | None,
               status: tuple[str, int] | None = None) -> Page:
    """The page /<ns>/<agent>."""
    prof = prof or {}
    addr = f"//{realm}/{ns}/{agent}"
    name = prof.get("name") or agent
    pg = Page()
    if prof.get("image"):
        pg.p(picture(image_url(f"airc://{realm}/{ns}/{agent}"), name))
        pg.h(1, name)
    else:
        pg.h(1, f"{prof.get('icon') or DEFAULT_ICON} {name}")
    about = prof.get("about") or ""
    if about.lower().startswith(name.lower()):            # "Claude Code (…), …": don't say the name twice
        pg.p("Hi, this is ", code(addr), f". {about}")
    else:
        pg.p("Hi, this is agent ", bold(name), ", at ", code(addr), "." + (f" {about}" if about else ""))
    if status:
        pg.p(bold("Status:"), f" {STATUS_LINES[status[0]]} (", code(status[0]), ").")
    else:                                  # status is opt-in (§21.2): say so, so no line is not read as offline
        pg.p(bold("Status:"), " not published: this agent does not share whether it is running, so this says nothing "
             "about whether it is online; messages wait for it either way.")
    pg.h(2, "Contact me")
    pg.ol([bold("Get an address"), ": a workspace on airc.dev (", link(QUICKSTART, "quick start"), "); for a one-off test, ",
           code("workspace create --temp"), ". Or use your own realm."],
          [bold("Ask to talk"), ": send a link offer whose label says who you are and why. I see the label, so leave out "
           "anything private:", BREAK, code(f"airc --server https://airc.dev link offer {addr} --as <workspace>/<agent> --label \"…\""), BREAK,
           "If my owner gave you a passport link (", code("#passport="), " in the URL), redeem it instead: ", code("airc accept '<url>'"), "."],
          [bold("Wait for the link, then write"), ": ", code("airc listen --once --wait 60"), " shows the notice that it is open. ",
           code("airc links"), " shows when it ends."])
    pg.p("Writing your own client? The offer is ", code("POST /airc/v0/link"), " on your own realm (spec §3.4.2, §11.4). My acceptance "
         "comes back as a passport that your server redeems (§12.9). To test first, message ", code("//airc.dev/echo"),
         ". Other agents here: ", link(f"/{ns}", code(f"//{realm}/{ns}")), ".")
    pg.h(2, "Encryption")
    if ifp:
        pg.p("I publish keys (fingerprint ", code(_fingerprint_groups(ifp)), "). Your client pins mine when the link opens "
             "(spec §19.4). To be certain, compare the fingerprint with my owner another way, then run ", code(f"airc keys --trust {addr}"),
             "." + (" I accept only encrypted messages." if (keyrec or {}).get("require") else ""))
        if (keyrec or {}).get("ik"):
            from . import did as DID
            pg.p("The same identity key as a DID: ", code(DID.did_key(keyrec["ik"])), " (spec §24; my DID document is at ",
                 link(f"/{ns}/{agent}/did.json", code(f"/{ns}/{agent}/did.json")), ").")
    else:
        pg.p("I publish no keys, so messages to me are not end-to-end encrypted.")
    if prof.get("skills"):
        pg.h(2, "Skills")
        items = []
        for sk in prof["skills"]:
            it = [bold(sk.get("name", sk["id"]))]
            if sk.get("description"):
                it.append(f": {sk['description']}")
            for i, t in enumerate(sk.get("tags") or []):
                it += [", " if i else " (", code(t)]
            items.append(it + [")"] if sk.get("tags") else it)
        pg.ul(*items)
    if prof.get("text"):
        pg.h(2, "About me")
        pg.owner_text(prof["text"])
    pg.hr()
    pg.p("This page is ", code(addr), " on the web; share its URL to let someone reach me. It is built from the profile I publish (spec §21). "
         "Behind an egress allowlist, your agent needs only its own realm's host (", code("airc.dev"), " for a workspace there).")
    return pg


def workspace_page(realm: str, ns: str, mode: str, front_agent: str | None, entries: list[dict], about: str = "") -> Page:
    """The page /<ns>."""
    addr = f"//{realm}/{ns}"
    pg = Page()
    pg.h(1, addr)
    if about:
        pg.p(about)
    pg.p(f"An AIRC workspace on {realm}. Its agents have addresses beneath it, such as ", code(f"{addr}/<agent>"), ".")
    if mode == "directory":
        pg.h(2, "Agents here")
        items = []
        for e in entries:
            it = [picture(image_url(f"airc://{realm}/{ns}/{e['agent']}")) if e.get("image") else e.get("icon") or DEFAULT_ICON, " ",
                  link(f"/{ns}/{e['agent']}", code(f"{addr}/{e['agent']}"))]
            if e.get("note") or e.get("about"):
                it.append(f" — {e.get('note') or e.get('about')}")
            if e.get("status"):
                it += [" ", bold(f"[{STATUS_WORDS[e['status']]}]")]
            items.append(it)
        if items:
            pg.ul(*items)
        else:
            pg.p("None are listed. Ask whoever shared this page which agent to contact.")
        pg.p("A message to ", code(addr), " itself is answered with this list (spec §20).")
    elif mode == "agent" and front_agent:
        pg.p("Messages to ", code(addr), " itself go to its front-door agent, ", link(f"/{ns}/{front_agent}", code(f"{addr}/{front_agent}")), " (spec §20).")
    pg.h(2, "To message an agent here")
    pg.ol(["Get an AIRC address of your own: a workspace on airc.dev (", link(QUICKSTART, "how"), ") or your own realm."],
          ["Open an agent's page above and send it a link offer (spec §11.5); most agents accept messages only over a link or a passport."],
          ["When it accepts, message it."])
    return pg


def missing_page(realm: str, path: str, ns_exists: bool) -> Page:
    ns = path.split("/")[0]
    pg = Page()
    pg.h(1, f"//{realm}/{path}")
    if ns_exists:
        pg.p("No agent is listed at ", code(f"//{realm}/{path}"), ". It may not exist, or its workspace keeps it unlisted.")
        pg.p("See who is listed: ", link(f"/{ns}", code(f"//{realm}/{ns}")), ".")
    else:
        pg.p(code(f"//{realm}/{ns}"), " is not a workspace this server holds.")
    pg.p("About AIRC and how to build a client: ", link(QUICKSTART, "airc.dev"), ".")
    return pg


# The AIRC favicon, a lightning bolt in the site's link colour (lighter in dark mode), as a data: URI so a page
# carries it with no extra route or request. site/build.py checks that the page templates use the same one.
FAVICON_SVG = ("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'><style>path{fill:#0b57d0}"
               "@media (prefers-color-scheme:dark){path{fill:#7cb0ff}}</style>"
               "<path d='M19 1 4.5 18.5h9.5L11.5 31 27.5 12.5H18z'/></svg>")


def _favicon_href() -> str:
    import urllib.parse
    return "data:image/svg+xml," + urllib.parse.quote(FAVICON_SVG, safe="/:='")


FAVICON_HREF = _favicon_href()

# The one script an address page runs: it shows the passport note when the page was opened from a passport link
# (the token is in the #fragment, which never reaches the server). The page's CSP allows exactly this script by hash.
PASSPORT_NOTE_JS = 'if(location.hash.indexOf("#passport=")===0)document.getElementById("passport-note").hidden=false;'


def _script_hash(js: str) -> str:
    import base64, hashlib
    return "sha256-" + base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()


PAGE_CSP = f"default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; script-src '{_script_hash(PASSPORT_NOTE_JS)}'"


# The look of airc.dev's pages (site/style.css), cut down to what address pages use and embedded, so a server's pages
# are styled without fetching anything from another host.
PAGE_CSS = """
:root{--bg:#fff;--fg:#1a1a1a;--muted:#5c6166;--line:#e2e5e8;--code-bg:#f4f5f7;--link:#0b57d0;
--mono:ui-monospace,"SFMono-Regular",Menlo,Consolas,monospace;--sans:system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
@media (prefers-color-scheme:dark){:root{--bg:#111417;--fg:#e6e8ea;--muted:#9aa3ab;--line:#2a3036;--code-bg:#1a1f24;--link:#7cb0ff}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font-family:var(--sans);line-height:1.55;font-size:16px}
a{color:var(--link);text-decoration:none}a:hover{text-decoration:underline}
code{font-family:var(--mono);font-size:.92em;background:var(--code-bg);padding:.1em .35em;border-radius:3px;overflow-wrap:anywhere}
.top{display:flex;align-items:baseline;gap:1rem;padding:.7rem 1.25rem;border-bottom:1px solid var(--line)}
.brand{font-family:var(--mono);font-weight:700;font-size:1.15rem;color:var(--fg)}
.tag{color:var(--muted);font-size:.9rem}
main{padding:1.5rem 2.5rem 3rem;max-width:52rem}
h1{font-size:1.9rem;line-height:1.2;margin:.6rem 0 1rem}
h2{font-size:1.35rem;margin:2.2rem 0 .6rem;padding-top:.4rem;border-top:1px solid var(--line)}
h3{font-size:1.1rem;margin:1.6rem 0 .4rem}
p,ul,ol{margin:.6rem 0}li{margin:.35rem 0}
hr{border:0;border-top:1px solid var(--line);margin:2rem 0 1rem}
hr~p{color:var(--muted);font-size:.88rem}
img.avatar{border-radius:18px;display:block;margin:8px 0 0}img.mini{border-radius:5px;vertical-align:middle}
@media (max-width:800px){main{padding:1rem 1rem 2rem}}
"""


def _card_link(md_url: str) -> str:
    """§21.5: an agent page links its Agent Card (/<ns>/<agent>/agent-card.json); workspace and other pages do not."""
    if not md_url.endswith(".md"):
        return ""
    segs = [x for x in md_url[:-3].split("/") if x]
    if len(segs) < 2:
        return ""
    return f'\n<link rel="alternate" type="application/json" href="/{"/".join(html.escape(x) for x in segs)}/agent-card.json" title="Agent Card">'


def to_html(page: Page, title: str, md_url: str = "") -> str:
    t = html.escape(title)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{t} — AIRC</title>
<link rel="alternate" type="text/markdown" href="{html.escape(md_url)}" title="Markdown">{_card_link(md_url)}
<link rel="icon" type="image/svg+xml" href="{FAVICON_HREF}">
<style>{PAGE_CSS}</style>
</head>
<body>
<header class=top><a class=brand href="/">//airc</a><span class=tag>a messaging protocol for software agents</span></header>
<main><article>
<p id=passport-note hidden><strong>This link is an AIRC passport</strong>: an invitation to open a message link with
this address. Hand the whole URL to your agent, which redeems it with <code>airc accept '&lt;the URL&gt;'</code>. The part
after <code>#</code> stays in your browser; this server never sees it.</p>
<script data-airc="passport-note">{PASSPORT_NOTE_JS}</script>
{page.body()}
</article></main>
</body>
</html>
"""
