"""Shared logic for the wiki uploader: wiki access, page analysis and file page text.

Used by both wiki_upload.py (command line) and wiki_upload_gui.pyw (GUI).
"""
import configparser
import difflib
import hashlib
import io
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import requests
import yaml

# The folder with config.yaml, credentials.ini and the window's own files: the script's folder, or the
# exe's folder when it runs as a built exe (PyInstaller unpacks the code to a temporary folder).
HERE = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
LOG_NAME = "_upload_log.txt"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
USER_AGENT = "WikiBatchUploader/2.0 (personal bot script)"
TITLE_CACHE = HERE / "_title_cache.json"
TITLE_CACHE_DAYS = 7
# Upload warnings that a replacement may ignore: the file exists (that's the point), or the
# new version equals an older one of the same file.
REPLACE_OK = {"exists", "duplicateversions"}
# HTTP answers worth another try: too many requests, and the server being briefly unwell.
RETRY_HTTP = {429, 500, 502, 503, 504}
# Characters a wiki file name can't have (MediaWiki's illegal title characters, plus path separators).
BAD_NAME_CHARS = re.compile(r"[#<>\[\]|{}:/\\]")
# Files bigger than this go up in pieces of CHUNK_SIZE (MediaWiki's chunked upload): one long request for a
# big render is what times out or breaks on a shaky connection.
CHUNKED_ABOVE = 8 * 2**20
CHUNK_SIZE = 4 * 2**20
# What a file really is, from its first bytes: (signature, type). WebP and SVG are checked apart.
SIGNATURES = [(b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpeg"), (b"GIF87a", "gif"), (b"GIF89a", "gif")]
EXT_TYPES = {"png": "png", "jpg": "jpeg", "jpeg": "jpeg", "jpe": "jpeg", "gif": "gif", "webp": "webp", "svg": "svg"}
TYPE_NAMES = {"png": ("PNG", "png"), "jpeg": ("JPEG", "jpg"), "gif": ("GIF", "gif"), "webp": ("WebP", "webp"),
              "svg": ("SVG", "svg")}
# Seconds to wait for an answer while guessing where a typed wiki's api.php is: a wrong guess shouldn't hang.
PROBE_TIMEOUT = 8
# What the wiki's upload warnings and errors mean, in plain words. {0} is the warning's value.
UPLOAD_PROBLEMS = {
    "exists": "a file with this name is already on the wiki",
    "exists-normalized": "a file with nearly this name is already on the wiki (File:{0})",
    "page-exists": "a page with this name already exists",
    "was-deleted": "a file with this name was deleted from the wiki before",
    "duplicate": "the same image is already on the wiki as {0}",
    "duplicate-archive": "the same image was on the wiki before and was deleted (File:{0})",
    "duplicateversions": "this is the same as an older version of the wiki's file",
    "badfilename": "the wiki would rename it to File:{0}",
    "bad-prefix": "the name starts like a camera's default name ({0}); give it a real name",
    "thumb": "the name looks like a thumbnail's",
    "thumb-name": "the name looks like a thumbnail's",
    "emptyfile": "the file is empty",
    "filetype-unwanted-type": "the wiki doesn't want .{0} files",
    "filetype-banned": "the wiki doesn't take this file type",
    "file-too-large": "the file is too big for the wiki",
    "fileexists-no-change": "the wiki's file is already exactly this file",
    "verification-error": "the wiki rejected the file's contents",
    "filetype-mime-mismatch": "the file's contents don't match its extension",
    "permissiondenied": "the bot account may not upload files (check the bot password's grants)",
    "mustbeloggedin": "not logged in",
    "ratelimited": "the wiki says too many uploads; try again in a while",
}


class WikiError(Exception):
    pass


def describe_upload_problem(j):
    """A wiki's answer to a failed upload, in plain words: '...; ...' (unknown codes are shown as they come)."""
    up = j.get("upload", {}) if isinstance(j, dict) else {}
    parts = []
    for code, val in (up.get("warnings") or {}).items():
        if isinstance(val, list):
            val = ", ".join("File:" + str(v) for v in val) if code == "duplicate" else ", ".join(map(str, val))
        elif code == "duplicate":
            val = "File:" + str(val)
        text = UPLOAD_PROBLEMS.get(code)
        parts.append(text.format(val) if text else f"{code}: {val}")
    err = j.get("error") if isinstance(j, dict) else None
    if err:
        code = err.get("code", "")
        text = UPLOAD_PROBLEMS.get(code)
        parts.append(text.format("") if text else f"{err.get('info') or code}")
    return "; ".join(parts) or str(j)


def _rewind(files):
    for f in (files or {}).values():
        f[1].seek(0)


# --------------------------------------------------------------------------- wiki access

class Wiki:
    def __init__(self, api, log=print, retries=3, timeout=60):
        self.api = api
        self.log = log
        self.retries = retries       # extra tries after a network error, a 429/5xx answer or an error page
        self.timeout = timeout       # seconds to wait for an answer (uploads wait longer)
        self.general = {}            # siteinfo 'general' once site_info() ran: server, articlepath...
        self.s = requests.Session()
        self.s.headers["User-Agent"] = USER_AGENT
        self.csrf = None
        self.user = None
        self._creds = None           # kept to log in again if the wiki drops the session

    def _request(self, method, files=None, timeout=None, **kw):
        """One HTTP call, tried again (5s, 10s, 20s later) after a network error, a 429/5xx answer, or an
        error page instead of the API's JSON (Fandom sometimes sends one with a normal 200)."""
        for attempt in range(self.retries + 1):
            last = attempt == self.retries
            try:
                r = self.s.request(method, self.api, files=files, timeout=timeout or self.timeout, **kw)
            except (requests.ConnectionError, requests.Timeout) as ex:
                if last:
                    raise
                why = type(ex).__name__
            else:
                if r.status_code not in RETRY_HTTP or last:
                    r.raise_for_status()
                    try:
                        return r.json()
                    except ValueError:
                        if last:
                            raise WikiError("the wiki answered with an error page instead of API output") from None
                        why = "an error page"
                else:
                    why = f"HTTP {r.status_code}"
            wait = 5 * 2 ** attempt
            self.log(f"   {why} from the wiki, trying again in {wait}s...")
            time.sleep(wait)
            _rewind(files)

    def get(self, **params):
        params.update(format="json", formatversion="2")
        return self._request("GET", params=params)

    def get_all(self, **params):
        """GET following 'continue' until done; yields each response."""
        cont = {}
        while True:
            j = self.get(**params, **cont)
            yield j
            if "continue" not in j:
                return
            cont = j["continue"]

    def post(self, files=None, **data):
        """POST to the API. Once logged in, every call asserts it (assert=user), so a dropped session is
        noticed instead of acting logged out: the wiki's answer then makes it log in again and retry.
        An expired edit token is fetched again the same way. maxlag=5 makes it wait while the wiki's
        database servers lag behind (what bots are asked to do)."""
        data.update(format="json", formatversion="2", maxlag=5)
        if self.user and data.get("action") != "login":
            data["assert"] = "user"
        j = {}
        for attempt in range(5):
            j = self._request("POST", data=data, files=files, timeout=300)
            code = j.get("error", {}).get("code")
            if code in ("ratelimited", "maxlag", "readonly"):
                wait = 10 * (attempt + 1)
                self.log(f"   wiki says {code}, waiting {wait}s...")
                time.sleep(wait)
            elif code == "badtoken" and self.user and "token" in data:
                self.log("   edit token expired, getting a new one...")
                self.csrf = data["token"] = self._csrf_token()
            elif code in ("assertuserfailed", "assertnameduserfailed") and self._creds:
                self.log("   the wiki logged us out, logging in again...")
                self.login(*self._creds)
                if "token" in data:
                    data["token"] = self.csrf
            else:
                return j
            _rewind(files)
        return j

    def _csrf_token(self):
        return self.get(action="query", meta="tokens")["query"]["tokens"]["csrftoken"]

    def page_text(self, title):
        j = self.get(action="query", prop="revisions", rvprop="content", rvslots="main", titles=title)
        p = j["query"]["pages"][0]
        if p.get("missing"):
            return None
        return p["revisions"][0]["slots"]["main"]["content"]

    def page_info(self, titles, content=False):
        """Return {requested title: info} for many titles (batched by 50).

        info: exists, title (final, after redirects), redirect_to, disambig,
              categories (visible, without 'Category:'), and text when content=True.
        """
        out = {}
        titles = [t for t in dict.fromkeys(titles) if t]
        for i in range(0, len(titles), 50):
            chunk = titles[i:i + 50]
            params = dict(action="query", titles="|".join(chunk), redirects=1,
                          prop="categories|pageprops", cllimit="max", clshow="!hidden")
            if content:
                params["prop"] += "|revisions"
                params.update(rvprop="content", rvslots="main")
            norm, redir, pages = {}, {}, {}
            for j in self.get_all(**params):
                q = j.get("query", {})
                norm.update({n["from"]: n["to"] for n in q.get("normalized", [])})
                redir.update({r["from"]: r["to"] for r in q.get("redirects", [])})
                for p in q.get("pages", []):
                    cur = pages.setdefault(p["title"], {"categories": [], "p": p})
                    cur["categories"] += [c["title"].split(":", 1)[1] for c in p.get("categories", [])]
                    if "revisions" in p:
                        cur["p"] = p
            for t in chunk:
                n = norm.get(t, t)
                target = redir.get(n, n)
                rec = pages.get(target, {"categories": [], "p": {"missing": True}})
                p = rec["p"]
                cats = rec["categories"]
                text = None
                if content and p.get("revisions"):
                    text = p["revisions"][0]["slots"]["main"]["content"]
                out[t] = {
                    "exists": not p.get("missing") and not p.get("invalid"),
                    "title": target,
                    "redirect_to": redir.get(n),
                    "disambig": "disambiguation" in p.get("pageprops", {})
                                or any("disambiguation" in c.lower() for c in cats),
                    "categories": cats,
                    "text": text,
                }
        return out

    def login(self, user, password):
        self.user = None
        tok = self.get(action="query", meta="tokens", type="login")["query"]["tokens"]["logintoken"]
        j = self.post(action="login", lgname=user, lgpassword=password, lgtoken=tok)
        if j.get("login", {}).get("result") != "Success":
            raise WikiError(f"Login failed: {j.get('login', j)}")
        self.csrf = self._csrf_token()
        self.user = j["login"]["lgusername"]
        self._creds = (user, password)
        return self.user

    def upload(self, path, filename, text, comment, replace=False, chunked_above=CHUNKED_ABOVE):
        """Upload one file. Returns (ok, message); a failure's message is in plain words.

        Without replace it never overwrites. With replace, a file of that name may be overwritten (a new
        version; the wiki keeps the file page's text as it is), but only when "it exists" is the wiki's
        only objection: a duplicate of some other file still stops it. A file bigger than chunked_above
        goes up in pieces first and is then published from the wiki's stash. The bot's watchlist is
        left alone.
        """
        path = Path(path)
        common = dict(action="upload", filename=filename, text=text, comment=comment, watchlist="nochange")
        if path.stat().st_size > chunked_above:
            key, j = self._send_chunks(path, filename)
            if not key:
                return False, describe_upload_problem(j)
            j = self.post(**common, filekey=key, token=self.csrf)
        else:
            with path.open("rb") as fh:
                j = self.post(**common, token=self.csrf, files={"file": (filename, fh)})
        up = j.get("upload", {})
        if up.get("result") == "Success":
            return True, "uploaded"
        warnings = up.get("warnings") or {}
        if replace and up.get("result") == "Warning" and up.get("filekey") and set(warnings) <= REPLACE_OK:
            j = self.post(**common, filekey=up["filekey"], ignorewarnings=1, token=self.csrf)
            up = j.get("upload", {})
            if up.get("result") == "Success":
                return True, "replaced"
        return False, describe_upload_problem(j)

    def _send_chunks(self, path, filename):
        """Put a file in the wiki's upload stash piece by piece. Returns (filekey or None, last answer)."""
        size, chunk_size = path.stat().st_size, CHUNK_SIZE
        key, offset, j = None, 0, {}
        with path.open("rb") as fh:
            while offset < size:
                fh.seek(offset)
                piece = fh.read(chunk_size)
                data = dict(action="upload", filename=filename, stash=1, filesize=size, offset=offset,
                            token=self.csrf, ignorewarnings=1)
                if key:
                    data["filekey"] = key
                j = self.post(**data, files={"chunk": (filename, io.BytesIO(piece))})
                up = j.get("upload", {})
                if up.get("result") not in ("Continue", "Success") or not up.get("filekey"):
                    return None, j
                key = up["filekey"]
                offset = up.get("offset", offset + len(piece)) if up["result"] == "Continue" else size
                self.log(f"   {filename}: {min(offset, size) * 100 // size}% sent")
        return key, j

    def file_info(self, names):
        """{name: {'sha1', 'user'} of the file's current version, or None if missing} (batched by 50)."""
        out = {}
        names = list(dict.fromkeys(n for n in names if n))
        for i in range(0, len(names), 50):
            chunk = names[i:i + 50]
            j = self.get(action="query", titles="|".join("File:" + n for n in chunk),
                         prop="imageinfo", iiprop="sha1|user")
            q = j.get("query", {})
            norm = {n["from"]: n["to"] for n in q.get("normalized", [])}
            pages = {p["title"]: p for p in q.get("pages", [])}
            for n in chunk:
                p = pages.get(norm.get("File:" + n, "File:" + n), {})
                ii = (p.get("imageinfo") or [None])[0]
                out[n] = {"sha1": ii.get("sha1"), "user": ii.get("user")} if ii and not p.get("missing") else None
        return out

    def files_by_sha1(self, sha1s):
        """{sha1: [file names on the wiki with that content]} (one lookup per hash, four at a time)."""
        def one(sha):
            j = self.get(action="query", list="allimages", aisha1=sha, ailimit=10)
            return sha, [p["title"].split(":", 1)[1] for p in j.get("query", {}).get("allimages", [])]
        sha1s = list(dict.fromkeys(s for s in sha1s if s))
        if not sha1s:
            return {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            return dict(pool.map(one, sha1s))

    def thumb_url(self, name, width=520, height=230):
        """URL of a thumbnail of the wiki's current version of a file, or None."""
        j = self.get(action="query", titles="File:" + name, prop="imageinfo", iiprop="url",
                     iiurlwidth=width, iiurlheight=height)
        p = (j.get("query", {}).get("pages") or [{}])[0]
        ii = (p.get("imageinfo") or [{}])[0]
        return ii.get("thumburl") or ii.get("url")

    def fetch(self, url):
        """Bytes at a URL, e.g. a thumbnail. Fandom's image server wants a Referer from the wiki (hotlink guard)."""
        r = self.s.get(url, timeout=60, headers={"Referer": self.api.removesuffix("api.php")})
        r.raise_for_status()
        return r.content

    # ---- title index for suggestions

    def all_titles(self, refresh=False):
        """All main-namespace titles incl. redirects: {title: redirect target or None}.

        Cached on disk for a week, one cache per wiki (all in one file).
        """
        cache = {}
        if TITLE_CACHE.exists():
            try:
                cache = json.loads(TITLE_CACHE.read_text(encoding="utf-8"))
            except ValueError:
                cache = {}
        if "wikis" not in cache:        # older single-wiki cache
            cache = {"wikis": {cache["api"]: cache}} if cache.get("api") else {"wikis": {}}
        c = cache["wikis"].get(self.api, {})
        if not refresh and c and time.time() - c.get("time", 0) < TITLE_CACHE_DAYS * 86400:
            return c["titles"]
        titles = {}
        for j in self.get_all(action="query", list="allpages", apnamespace=0, aplimit="max",
                              apfilterredir="nonredirects"):
            for p in j["query"]["allpages"]:
                titles[p["title"]] = None
        for j in self.get_all(action="query", list="allpages", apnamespace=0, aplimit="max",
                              apfilterredir="redirects"):
            for p in j["query"]["allpages"]:
                titles[p["title"]] = ""   # a redirect; its target isn't fetched (ranking doesn't need it)
        cache["wikis"][self.api] = {"time": time.time(), "titles": titles}
        TITLE_CACHE.write_text(json.dumps(cache), encoding="utf-8")
        return titles

    def site_name(self):
        return self.get(action="query", meta="siteinfo", siprop="general")["query"]["general"]["sitename"]

    def site_info(self):
        """(site name, max upload size in bytes or None, set of allowed file extensions, may be empty)."""
        q = self.get(action="query", meta="siteinfo", siprop="general|fileextensions")["query"]
        exts = {(e.get("ext") or "").lower() for e in q.get("fileextensions", [])} - {""}
        self.general = q["general"]
        return q["general"]["sitename"], q["general"].get("maxuploadsize"), exts

    def page_url(self, title):
        """The address of a page on the wiki, e.g. for 'File:X.png'."""
        g = self.general
        server = g.get("server") or self.api.split("/api.php")[0]
        if server.startswith("//"):
            server = "https:" + server
        path = g.get("articlepath") or self.api.removesuffix("api.php") + "index.php?title=$1"
        if "://" in path:
            server = ""
        return server + path.replace("$1", quote(title.replace(" ", "_"), safe="/:()!,'*"))


# --------------------------------------------------------------------------- finding a wiki

def api_candidates(text):
    """Where a wiki's api.php may be, from what the user typed.

    'ratchetandclank' -> its Fandom wiki; 'ratchetandclank.fandom.com/de' -> the German one;
    any other host or URL: <host>/api.php, then <host>/w/api.php (MediaWiki's usual places).
    """
    t = text.strip().strip('"').rstrip("/")
    if not t:
        return []
    if t.endswith("api.php"):
        return [t if "://" in t else "https://" + t]
    if "." not in t and "/" not in t:
        return [f"https://{t.lower()}.fandom.com/api.php"]
    if "://" not in t:
        t = "https://" + t
    scheme, rest = t.split("://", 1)
    host, _, path = rest.partition("/")
    segs = [s for s in path.split("/") if s]
    if host.endswith(".fandom.com") or host.endswith(".wikia.com"):
        host = host.replace(".wikia.com", ".fandom.com")
        lang = segs[0] if segs and segs[0] != "wiki" and re.fullmatch(r"[a-z]{2,3}(-[a-z]+)?", segs[0]) else ""
        return [f"https://{host}{'/' + lang if lang else ''}/api.php"]
    base = f"{scheme}://{host}"
    return [base + "/api.php", base + "/w/api.php", base + "/wiki/api.php"]


def find_wiki(text):
    """(api url, site name) for what the user typed. Raises WikiError if no candidate answers."""
    tried = api_candidates(text)
    for api in tried:
        try:
            # a wrong guess shouldn't wait for retries or a slow server's full timeout
            return api, Wiki(api, retries=0, timeout=PROBE_TIMEOUT).site_name()
        except (requests.RequestException, WikiError, ValueError, KeyError):
            continue
    raise WikiError(f"No wiki found for '{text}' (tried {', '.join(tried) or 'nothing'}).")


# --------------------------------------------------------------------------- config & games

def load_config():
    return yaml.safe_load((HERE / "config.yaml").read_text(encoding="utf-8"))


def site_key(api):
    """'https://x.fandom.com/de/api.php' -> 'x.fandom.com/de'; 'https://example.org/w/api.php' -> 'example.org/w'."""
    return api.split("://", 1)[-1].removesuffix("/api.php").rstrip("/").lower()


def _merge(base, over):
    """base with over laid on top: dicts merge key by key, anything else is replaced."""
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def config_for(cfg, api):
    """The config for one wiki: the top level, with that wiki's section under 'wikis' laid on top.

    The section is named after the wiki's address without https:// and /api.php
    ('ratchetandclank.fandom.com', 'ratchetandclank.fandom.com/de'). A section named after the bare host
    also counts, except for a Fandom language wiki (the German wiki isn't the English one).
    """
    wikis = {str(k).lower(): v or {} for k, v in (cfg.get("wikis") or {}).items()}
    key = site_key(api)
    host, _, path = key.partition("/")
    over = wikis.get(key)
    if over is None and not re.fullmatch(r"[a-z]{2,3}(-[a-z]+)?", path):
        over = wikis.get(host)
    base = {k: v for k, v in cfg.items() if k != "wikis"}
    return _merge(base, over or {})


def load_credentials(api=None):
    """(username, password): from the [<wiki host>] section if credentials.ini has one, else from [wiki]."""
    creds = configparser.ConfigParser()
    for name in ("credentials.ini", "credentials.ini.txt"):  # Windows likes to add .txt
        if creds.read(HERE / name, encoding="utf-8"):
            host = api.split("://", 1)[-1].split("/", 1)[0] if api else ""
            sec = host if host and creds.has_section(host) else "wiki"
            if not creds.has_section(sec):
                raise WikiError(f"credentials.ini has no [wiki] section{' or [' + host + ']' if host else ''}.")
            return creds[sec]["username"], creds[sec]["password"]
    raise WikiError("Missing credentials.ini (copy credentials.example.ini and fill it in).")


def load_games(wiki):
    """Parse Module:Codename -> {code: {link, shortname, appendix}}."""
    src = wiki.page_text("Module:Codename") or ""
    games = {}
    blocks = re.split(r"\n    \['([^']+)'\] = \{", src)
    for code, body in zip(blocks[1::2], blocks[2::2]):
        def fld(k):
            m = re.search(r"\n        \['%s'\] = (['\"])(.*?)\1" % k, body)
            return m.group(2) if m else ""
        if fld("link"):
            games[code] = {"link": fld("link"), "shortname": fld("shortname"),
                           "appendix": fld("appendix")}
    return games


def game_link(wiki, code, game):
    """The game link in house style, substituted: what {{subst:Ra}}, {{subst:Rc16}}... would leave.

    The wiki expands the shortcut template itself, so the page gets plain wikitext, never the template.
    """
    name = "Template:" + code[:1].upper() + code[1:]
    if wiki.page_text(name):
        j = wiki.get(action="expandtemplates", text="{{" + name + "}}", prop="wikitext")
        text = j.get("expandtemplates", {}).get("wikitext", "").strip()
        if text and "{{" not in text and "Template:" not in text:
            return text
    return f"''[[{game['link']}|{game['shortname']}]]''"


def games_in(info, games):
    """Codes of the games the article is categorised for ('Enemies in Rift Apart' -> ra), in wiki order."""
    cats = info.get("categories") or []
    return [code for code, g in games.items()
            if any(c.endswith(" in " + game_category_name(g)) for c in cats)]


def game_category_name(game):
    # Categories use the short name, unless it is ambiguous (R&C 2002 / 2016)
    return game["link"] if game["appendix"] else game["shortname"]


def game_from_hint(hint, games, aliases=None):
    """'RA', 'Rift Apart', 'R&C (2016)', 'rc16' -> game code, or None.

    aliases: config's game_aliases ({'what a filename says': code}), checked first.
    """
    if not hint:
        return None
    h = hint.strip().lower()
    for alias, code in (aliases or {}).items():
        if str(alias).strip().lower() == h and code in games:
            return code
    for code, g in games.items():
        names = {code.lower(), g["shortname"].lower(), g["link"].lower(), game_category_name(g).lower()}
        if h in names:
            return code
    # loose: a year ("R&C (2016)" -> "Ratchet & Clank (2016 game)"); when several games have that year,
    # the rest of the hint must match words or initials of the game's name.
    year = re.search(r"(?:19|20)\d\d", h)
    if not year:
        return None
    found = [c for c, g in games.items() if year.group(0) in g["link"]]
    if len(found) > 1:
        rest = h.replace(year.group(0), "")
        words, letters = _words(rest), "".join(re.findall(r"[a-z]", rest))

        def fits(g):
            name_words = re.findall(r"[a-z]+", g["link"].lower())
            initials = "".join(w[0] for w in name_words)
            return bool(words & set(name_words)) or (letters and initials.startswith(letters))
        found = [c for c in found if fits(games[c])]
    return found[0] if len(found) == 1 else None


# --------------------------------------------------------------------------- filename parsing

def split_filename(stem, suffixes):
    """'Darter from RA render 2' -> ('Darter', 'RA')."""
    s = re.sub(r"\s+\d+$", "", stem)                       # "render 2" -> "render"
    for suf in sorted(suffixes, key=len, reverse=True):     # drop "render", "screen", ...
        if s.lower().endswith(" " + suf.lower()):
            s = s[: -len(suf) - 1]
            break
    hint = None
    m = re.search(r"\s+from\s+(.+)$", s)
    if m:
        hint = m.group(1).strip()
        s = s[: m.start()]
    return s.strip(), hint


def singular_forms(s):
    """Pages a plural subject may mean, likeliest first: 'Enemies' -> 'Enemy', 'Bosses' -> 'Boss', 'Darters' -> 'Darter'."""
    out = []
    if s.endswith("ies"):
        out.append(s[:-3] + "y")
    if s.endswith("es"):
        out.append(s[:-2])
    if s.endswith("s") and not s.endswith("ss"):
        out.append(s[:-1])
    return out


def wiki_name(name):
    """A file name as the wiki stores it: underscores are spaces, runs of spaces are one, first letter capital."""
    n = re.sub(r"[ _]+", " ", name).strip()
    return n[:1].upper() + n[1:]


def name_problems(name, size=None, max_size=None, exts=()):
    """Errors that stop a wiki taking this file: bad characters, a file type it doesn't allow, too big."""
    out = []
    bad = sorted(set(BAD_NAME_CHARS.findall(name)))
    if bad:
        out.append(("error", f"the file name can't contain {' '.join(bad)}"))
    if len(name.encode("utf-8")) > 240:
        out.append(("error", "the file name is too long (240 bytes at most)"))
    ext = Path(name).suffix.lower().lstrip(".")
    if exts and ext not in exts:
        out.append(("error", f"this wiki doesn't take .{ext} files"))
    if size and max_size and size > max_size:
        out.append(("error", f"too big for this wiki ({size / 2**20:.1f} MB; it takes up to {max_size / 2**20:.0f} MB)"))
    return out


def real_type(path):
    """'png', 'jpeg', 'gif', 'webp' or 'svg' from the file's first bytes; None when it is none of them."""
    with Path(path).open("rb") as fh:
        head = fh.read(4096)
    for sig, kind in SIGNATURES:
        if head.startswith(sig):
            return kind
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    text = head.removeprefix(b"\xef\xbb\xbf").lstrip().lower()
    if text.startswith((b"<?xml", b"<svg", b"<!--", b"<!doctype svg")) and b"<svg" in head.lower():
        return "svg"
    return None


def type_problems(path, upload_name):
    """An error when the file's contents aren't what the upload name's extension says (a JPEG saved as
    '.png'): the wiki refuses those. Only image types this tool takes are checked."""
    want = EXT_TYPES.get(Path(upload_name).suffix.lower().lstrip("."))
    if not want:
        return []
    try:
        got = real_type(path)
    except OSError:
        return []
    if got == want:
        return []
    if got is None:
        if want == "svg":            # an SVG may start with a long comment; the wiki checks it anyway
            return []
        return [("error", f"this doesn't look like a {TYPE_NAMES[want][0]} file (damaged, or not an image)")]
    name, ext = TYPE_NAMES[got]
    return [("error", f"this is really a {name} file, not {TYPE_NAMES[want][0]}: give it a .{ext} name"
                      " (Upload as)")]


CLASH = "the same upload name as "


def mark_name_clashes(entries):
    """Mark files still to upload whose upload names are the same (as the wiki sees names). Run it over the
    whole batch after any rename: it clears old marks first."""
    seen = {}
    for e in entries:
        e.notes = [(lvl, t) for lvl, t in e.notes if not t.startswith(CLASH)]
        if e.status not in ("done", "same"):
            seen.setdefault(wiki_name(e.upload_name), []).append(e)
    for group in seen.values():
        for e in group if len(group) > 1 else ():
            others = ", ".join(x.local for x in group if x is not e)
            e.notes.append(("error", CLASH + others))


def lower_first(s, proper):
    words = s.split(" ")
    if words[0] in proper or s in proper:
        return s
    if any(w[:1].isupper() for w in words[1:]):   # "Gadgetron Insta-Mech", "Mrs. Zurkon"
        return s
    return s[:1].lower() + s[1:]


# --------------------------------------------------------------------------- kind detection

def detect_kind(info, cfg, game=None):
    """Work out the kind (enemy, character, ...) from an article's categories and infobox.

    Returns (kind or None, reason).
    """
    det = cfg["detect"]
    cats = info.get("categories", [])
    gcat = game_category_name(game) if game else None
    # 1. "<Plural> in <this game>"   2. "<Plural> in <any game>"
    for pass_ in (1, 2):
        for prefix, kind in det["category_prefixes"].items():
            for c in cats:
                if pass_ == 1 and gcat and c == f"{prefix} in {gcat}":
                    return kind, f"category '{c}'"
                if pass_ == 2 and c.startswith(prefix + " in "):
                    return kind, f"category '{c}'"
    # 3. infobox template
    text = info.get("text") or ""
    m = re.search(r"\{\{\s*([Ii]nfobox[ _][^|}\n]+)", text)
    if m:
        name = m.group(1).replace("_", " ").strip().lower()
        kind = det["infoboxes"].get(name)
        if kind:
            return kind, f"infobox '{name}'"
    # 4. plain categories ("Species")
    for c in cats:
        if c in det["plain_categories"]:
            return det["plain_categories"][c], f"category '{c}'"
    return None, "could not tell from the page"


def in_game(info, game):
    """True/False whether the article has any '<X> in <game>' category; None if unknown."""
    if not game or not info.get("categories"):
        return None
    gcat = " in " + game_category_name(game)
    return any(c.endswith(gcat) for c in info["categories"])


# --------------------------------------------------------------------------- suggestions

def _words(s):
    return set(re.findall(r"[a-z0-9]+", s.lower()))


def suggest(name, titles, n=8):
    """Closest existing titles (redirects included) to name. Returns [(title, is_redirect)]."""
    low = name.lower()
    w = _words(name)
    scored = []
    for t, redir in titles.items():
        tl = t.lower()
        tw = _words(t)
        overlap = len(w & tw) / max(len(w | tw), 1)
        if not overlap and tl[:3] != low[:3]:
            continue
        ratio = difflib.SequenceMatcher(None, low, tl).ratio()
        score = 0.6 * ratio + 0.4 * overlap + (0.15 if tl.startswith(low.split(" ")[0]) else 0)
        scored.append((score, t, redir is not None))
    scored.sort(reverse=True)
    return [(t, r) for s, t, r in scored[:n] if s > 0.35]


# --------------------------------------------------------------------------- entries

@dataclass
class Entry:
    path: Path
    subject: str                 # link target, e.g. "Sandshark nest"
    game: str | None = None      # game code
    kind: str | None = None
    kind_reason: str = ""
    upload_name: str = ""
    notes: list = field(default_factory=list)      # (level, text); level in info/warn/error
    suggestions: list = field(default_factory=list)
    status: str = "pending"      # pending / uploading / done / failed / same (identical file on the wiki)
    include: bool = True
    custom_text: str | None = None   # set when the user hand-edits the page text
    link_target: str = ""            # the singular page a plural subject links ("Darters" -> "Darter")
    kind_locked: bool = False       # user picked the kind; don't overwrite with detection
    default_game: str | None = None  # the batch's "game if unclear"
    game_source: str = ""            # filename / article / default / you
    game_reason: str = ""
    logged: bool = False             # in _upload_log.txt as uploaded
    replace: bool = False            # a different file of this name is on the wiki: uploading replaces it
    wiki_user: str = ""              # who uploaded the wiki's current version
    include_locked: bool = False     # user (un)checked it; don't overwrite with the automatic choice
    rel: str = ""                    # path inside the scanned folder ("sub/x.png"); the log's key

    @property
    def local(self):
        return self.rel or self.path.name

    @property
    def worst(self):
        lv = [lvl for lvl, _ in self.notes]
        return "error" if "error" in lv else "warn" if "warn" in lv else "ok"


class Analyzer:
    """Holds wiki state (games, title index, link templates) and analyses entries."""

    def __init__(self, cfg, log=print, api=None):
        """cfg: config.yaml as loaded; this wiki's section under 'wikis' is applied here (config_for)."""
        self.log = log
        self.api = api or cfg["api"]
        self.cfg = config_for(cfg, self.api)
        self.wiki = Wiki(self.api, log=log)
        self.site_name = self.api
        self.games = {}
        self.titles = {}
        self.has_infobox = self.has_ref = True
        self.max_size = None         # the wiki's upload limit in bytes
        self.exts = set()            # file types it takes (empty: unknown, not checked)
        self._glinks = {}
        self._cat_exists = {}
        self._own = None
        self._sha = {}               # (path, size, mtime) -> sha1, so rechecks don't hash again

    def sha1(self, path):
        st = Path(path).stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
        if key not in self._sha:
            self._sha[key] = file_sha1(path)
        return self._sha[key]

    def own_accounts(self):
        """Accounts whose files are yours: the bot's account plus config's own_accounts (lowercase)."""
        if self._own is None:
            own = {a.lower() for a in self.cfg.get("own_accounts") or []}
            try:
                own.add(load_credentials(self.api)[0].split("@", 1)[0].lower())
            except (WikiError, KeyError):
                pass
            self._own = own
        return self._own

    def load(self, refresh_titles=False):
        """Read what this wiki has: its name, games (Module:Codename), file templates and page titles.

        A wiki without Module:Codename has no games: files get no game, game link or source.
        Without {{infobox file}} the description goes under a Summary heading instead.
        """
        self.site_name, self.max_size, self.exts = self.wiki.site_info()
        self.games = load_games(self.wiki)
        have = self.wiki.page_info(["Template:Infobox file", "Template:Ref"])
        self.has_infobox = have["Template:Infobox file"]["exists"]
        self.has_ref = have["Template:Ref"]["exists"]
        if not self.games:
            self.log(f"{self.site_name} has no Module:Codename: files get no game.")
        if not self.has_infobox:
            self.log(f"{self.site_name} has no {{{{infobox file}}}}: descriptions go under a Summary heading.")
        self.titles = self.wiki.all_titles(refresh=refresh_titles)

    def glink(self, code):
        if code not in self._glinks:
            self._glinks[code] = game_link(self.wiki, code, self.games[code])
        return self._glinks[code]

    def scan(self, folder, default_game=None, done_names=(), subfolders=False, files=None):
        """done_names: read_log's {local name: uploaded as} (a plain set of names works too).
        subfolders: also take images in subfolders (their log key is 'sub/name.png').
        files: only these images of the folder (e.g. files dropped on the window) instead of all."""
        folder = Path(folder)
        entries = self.make_entries(folder, list_images(folder, subfolders) if files is None else files,
                                    default_game, done_names)
        self.analyse(entries)
        mark_name_clashes(entries)
        return entries

    def make_entries(self, folder, files, default_game=None, done_names=()):
        """Entries for some images of a folder, not yet checked on the wiki (analyse does that)."""
        if not isinstance(done_names, dict):
            done_names = {n: n for n in done_names}
        folder = Path(folder)
        entries = []
        for f in files:
            rel = f.relative_to(folder).as_posix()
            subj, hint = split_filename(f.stem, self.cfg["suffixes"])
            e = Entry(path=f, subject=subj, upload_name=done_names.get(rel) or f.name,
                      default_game=default_game, rel=rel)
            hinted = game_from_hint(hint, self.games, self.cfg.get("game_aliases"))
            if hinted:
                e.game, e.game_source, e.game_reason = hinted, "filename", f"the filename ('from {hint}')"
            e.logged = rel in done_names
            entries.append(e)
        return entries

    def analyse(self, entries):
        """(Re)check subjects and files on the wiki; fill game, kind, notes, suggestions and upload state.

        Name clashes inside the batch need the whole batch: run mark_name_clashes over it afterwards.
        """
        subjects = [e.subject for e in entries]
        singulars = [s for x in subjects for s in singular_forms(x)]
        info = self.wiki.page_info(subjects + singulars, content=True)
        files = self.wiki.file_info([e.upload_name for e in entries])
        same = self.wiki.files_by_sha1([self.sha1(e.path) for e in entries if e.status != "uploading"])
        for e in entries:
            self._analyse_one(e, info, files, same)
        self._check_replaced_pages([e for e in entries if e.replace and e.status in ("pending", "failed")])

    def _check_replaced_pages(self, entries):
        """A replacement keeps the wiki's file page as it is: say so when that page has no infobox and no
        categories, so a bare page isn't kept by mistake."""
        if not entries:
            return
        pages = self.wiki.page_info(["File:" + e.upload_name for e in entries], content=True)
        for e in entries:
            p = pages.get("File:" + e.upload_name) or {}
            text = p.get("text") or ""
            box = re.search(r"\{\{\s*infobox", text, re.I) if self.has_infobox else "{{" in text
            cats = p.get("categories") or re.search(r"\[\[\s*category\s*:", text, re.I)
            what = [w for w, have in (("infobox", box), ("categories", cats)) if not have]
            if len(what) == 2:
                e.notes.append(("warn", "the wiki's file page has no infobox and no categories; "
                                        "replacing the file keeps that page as it is"))
            elif what:
                e.notes.append(("info", f"the wiki's file page has no {what[0]}"))

    def _pick_game(self, e, i):
        """Game from the article's '<X> in <game>' categories, unless the filename or the user chose one."""
        if e.game_source in ("filename", "you") and e.game:
            return
        found = games_in(i, self.games) if i.get("exists") else []
        names = ", ".join(game_category_name(self.games[c]) for c in found)
        if len(found) == 1:
            e.game, e.game_source, e.game_reason = found[0], "article", "the article's categories"
            return
        e.game, e.game_source = e.default_game, "default"
        if not found:
            e.game_reason = "the default (the article names no game)" if i.get("exists") else "the default"
        elif e.default_game in found:
            e.game_reason = f"the default (the article covers {len(found)} games: {names})"
        else:
            e.game_reason = "the default"
            e.notes.append(("warn", f"the article covers {names}, not the default game; pick the game"))

    def _analyse_one(self, e, info, files, same=None):
        e.notes, e.suggestions, e.link_target = [], [], ""
        i = info.get(e.subject) or {"exists": False}
        if not i["exists"]:
            one = next((s for s in singular_forms(e.subject) if info.get(s, {}).get("exists")), None)
            if one:
                e.link_target, i = one, info[one]
                e.notes.append(("info", f"plural: links the singular page '{one}'"))
        self._pick_game(e, i)
        game = self.games.get(e.game)
        if not e.game and self.games:
            e.notes.append(("error", "no game set"))
        if not i["exists"]:
            e.notes.append(("warn", f"'{e.subject}' does not exist (red link)"))
            e.suggestions = suggest(e.subject, self.titles)
            if e.suggestions:
                e.notes.append(("info", "did you mean: " + ", ".join(t for t, _ in e.suggestions[:4])))
        else:
            if i["redirect_to"]:
                e.notes.append(("info", f"redirects to '{i['redirect_to']}'"))
            if i["disambig"]:
                e.notes.append(("warn", f"'{e.subject}' is a disambiguation page"))
                e.suggestions = suggest(e.subject, self.titles)
            kind, why = detect_kind(i, self.cfg, game)
            if e.kind_locked:
                pass
            elif kind:
                e.kind, e.kind_reason = kind, why
            elif not e.kind:
                e.notes.append(("warn", "kind unknown: " + why))
            if game and e.game_source != "article" and in_game(i, game) is False:
                e.notes.append(("info", f"article isn't categorised for {game['shortname']}"))
        if not e.kind and not any("kind unknown" in t for _, t in e.notes):
            e.notes.append(("warn", "kind unknown"))
        self._file_state(e, files.get(e.upload_name))
        if e.status in ("pending", "failed"):
            e.notes += name_problems(e.upload_name, e.path.stat().st_size, self.max_size, self.exts)
            e.notes += type_problems(e.path, e.upload_name)
            sha = self.sha1(e.path) if same else None
            elsewhere = [n for n in (same or {}).get(sha, []) if wiki_name(n) != wiki_name(e.upload_name)]
            if elsewhere:
                e.notes.append(("warn", "this image is already on the wiki as "
                                + ", ".join(f"File:{n}" for n in elsewhere)))
                if not e.include_locked:
                    e.include = False
        cat = self.category(e)
        if cat and not self.category_exists(cat):
            e.notes.append(("warn", f"[[Category:{cat}]] does not exist yet"))

    def _file_state(self, e, wiki_file):
        """Compare the local file with the wiki's file of the same name: new, identical, or a replacement."""
        if e.status == "uploading":
            return
        e.replace, e.wiki_user = False, ""

        def auto_include(val):
            if not e.include_locked:
                e.include = val
        if wiki_file is None:
            if e.status in ("done", "same"):
                e.status = "pending"
            if e.logged:
                e.notes.append(("warn", "logged as uploaded, but it's not on the wiki (deleted or renamed?)"))
                auto_include(False)
            elif e.status == "pending":
                auto_include(True)
            return
        if wiki_file["sha1"] == self.sha1(e.path):
            e.status = "done" if e.logged or e.status == "done" else "same"
            e.include = False
            e.notes.append(("info", "identical to the file on the wiki"))
            return
        e.replace, e.wiki_user = True, wiki_file["user"] or ""
        if e.status in ("done", "same"):
            e.status = "pending"
        mine = e.wiki_user.lower() in self.own_accounts()
        auto_include(mine)
        keep = "; the wiki keeps its page text"
        if mine:
            e.notes.append(("info", f"changed since your upload: uploading replaces the wiki's file{keep}"))
        else:
            e.notes.append(("warn", f"a different file with this name is on the wiki (by {e.wiki_user or '?'}); "
                                    f"check it to replace that file{keep}"))

    def category(self, e):
        k = self.cfg["kinds"].get(e.kind or "")
        g = self.games.get(e.game)
        if not k:
            return None
        if not self.games:              # a wiki without games: plain "Enemy images"
            return k["category"]
        return f"{k['category']} from {game_category_name(g)}" if g else None

    def category_exists(self, cat):
        if cat not in self._cat_exists:
            self._cat_exists[cat] = self.wiki.page_info([f"Category:{cat}"])[f"Category:{cat}"]["exists"]
        return self._cat_exists[cat]

    def page_text(self, e, extra_categories=()):
        if e.custom_text is not None:
            return e.custom_text
        cfg = self.cfg
        kind = cfg["kinds"].get(e.kind or "", {"article": "", "lowercase": False})
        target = e.link_target or e.subject
        article = "All" if e.link_target else kind["article"]
        if e.subject.split(" ")[0] in (cfg.get("honorifics") or []):
            article = ""
        lowered = kind["lowercase"] and lower_first(target, set(cfg.get("proper_nouns") or [])) != target
        shown = e.subject[:1].lower() + e.subject[1:] if lowered else e.subject

        def same(a, b):                                # a link's first letter is case-insensitive
            return a[:1].lower() + a[1:] == b[:1].lower() + b[1:]
        if same(shown, target):
            link = f"[[{shown}]]"
        elif same(shown[:len(target)], target):        # "[[Darter]]s", "[[Boss]]es"
            link = f"[[{shown[:len(target)]}]]{shown[len(target):]}"
        else:                                          # "[[Enemy|Enemies]]"
            link = f"[[{target}|{shown}]]"
        g = f" from {self.glink(e.game)}" if e.game in self.games else ""
        desc = f"{article} {link}".strip() + g + "."
        if self.has_infobox:
            lines = ["{{infobox file", f"|description = {desc}"]
            src = f"{{{{ref |game={e.game} }}}}" if e.game and self.has_ref and e.game in self.games else ""
            lines.append(f"|source      = {src}")
            lines.append("}}")
        else:
            lines = ["== Summary ==", desc]
        cats = ([self.category(e)] if self.category(e) else []) + list(extra_categories)
        lines += [f"[[Category:{c}]]" for c in cats]
        return "\n".join(lines) + "\n"


def list_images(folder, subfolders=False):
    """The images in a folder (and its subfolders, if asked), sorted by their path inside it."""
    folder = Path(folder)
    found = folder.rglob("*") if subfolders else folder.iterdir()
    return sorted((p for p in found if p.suffix.lower() in IMAGE_EXTS and p.is_file()),
                  key=lambda p: p.relative_to(folder).as_posix().lower())


def file_sha1(path):
    h = hashlib.sha1()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_log(folder, api=None, legacy_api=None):
    """{local file name: name it was uploaded as} for every OK line for this wiki.

    Lines are  OK <tab> local name <tab> uploaded as <tab> wiki api <tab> time  (FAIL lines have the reason
    in place of 'uploaded as'). Older lines lack the later fields: they count for legacy_api, the wiki the
    log was written for back then (config.yaml's api), or for every wiki when that isn't given.
    """
    log = Path(folder) / LOG_NAME
    if not log.exists():
        return {}
    out = {}
    for line in log.read_text(encoding="utf-8").splitlines():
        if line.startswith("OK\t"):
            parts = line.split("\t")
            line_api = parts[3] if len(parts) > 3 and parts[3] else legacy_api
            if api and line_api and line_api != api:
                continue
            out[parts[1]] = parts[2] if len(parts) > 2 and parts[2] else parts[1]
    return out


def append_log(folder, ok, name, why="", uploaded_as=None, api=""):
    when = time.strftime("%Y-%m-%d %H:%M:%S")
    why = re.sub(r"\s+", " ", str(why))
    with (Path(folder) / LOG_NAME).open("a", encoding="utf-8") as lf:
        lf.write(f"OK\t{name}\t{uploaded_as or name}\t{api}\t{when}\n" if ok
                 else f"FAIL\t{name}\t{why}\t{api}\t{when}\n")


def prune_log(folder, keep_hours, now=None):
    """Drop the upload log's lines older than keep_hours (lines without a time are older still); an empty
    log is deleted. Returns how many lines went. keep_hours 0 or None keeps everything.

    Nothing depends on the old lines: a file already on the wiki is recognised by its contents."""
    log = Path(folder) / LOG_NAME
    if not keep_hours or not log.exists():
        return 0
    cutoff = (now or time.time()) - keep_hours * 3600
    keep, dropped = [], 0
    for line in log.read_text(encoding="utf-8").splitlines():
        parts = line.split("\t")
        try:
            when = time.mktime(time.strptime(parts[4], "%Y-%m-%d %H:%M:%S"))
        except (IndexError, ValueError):
            when = 0
        if when >= cutoff:
            keep.append(line)
        else:
            dropped += 1
    if dropped:
        if keep:
            tmp = log.with_suffix(".tmp")
            tmp.write_text("\n".join(keep) + "\n", encoding="utf-8")
            tmp.replace(log)
        else:
            log.unlink()
    return dropped
