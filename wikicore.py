"""Shared logic for the wiki uploader: wiki access, page analysis and file page text.

Used by both wiki_upload.py (command line) and wiki_upload_gui.pyw (GUI).
"""
import configparser
import difflib
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests
import yaml

HERE = Path(__file__).resolve().parent
LOG_NAME = "_upload_log.txt"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
USER_AGENT = "WikiBatchUploader/2.0 (personal bot script)"
TITLE_CACHE = HERE / "_title_cache.json"
TITLE_CACHE_DAYS = 7
# Upload warnings that a replacement may ignore: the file exists (that's the point), or the
# new version equals an older one of the same file.
REPLACE_OK = {"exists", "duplicateversions"}


class WikiError(Exception):
    pass


# --------------------------------------------------------------------------- wiki access

class Wiki:
    def __init__(self, api, log=print):
        self.api = api
        self.log = log
        self.s = requests.Session()
        self.s.headers["User-Agent"] = USER_AGENT
        self.csrf = None
        self.user = None

    def get(self, **params):
        params.update(format="json", formatversion="2")
        r = self.s.get(self.api, params=params, timeout=60)
        r.raise_for_status()
        return r.json()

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
        data.update(format="json", formatversion="2")
        j = {}
        for attempt in range(5):
            r = self.s.post(self.api, data=data, files=files, timeout=300)
            r.raise_for_status()
            j = r.json()
            code = j.get("error", {}).get("code")
            if code in ("ratelimited", "maxlag", "readonly"):
                wait = 10 * (attempt + 1)
                self.log(f"   wiki says {code}, waiting {wait}s...")
                time.sleep(wait)
                if files:  # rewind file handles before retrying
                    for f in files.values():
                        f[1].seek(0)
                continue
            return j
        return j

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
        tok = self.get(action="query", meta="tokens", type="login")["query"]["tokens"]["logintoken"]
        j = self.post(action="login", lgname=user, lgpassword=password, lgtoken=tok)
        if j.get("login", {}).get("result") != "Success":
            raise WikiError(f"Login failed: {j.get('login', j)}")
        self.csrf = self.get(action="query", meta="tokens")["query"]["tokens"]["csrftoken"]
        self.user = j["login"]["lgusername"]
        return self.user

    def upload(self, path, filename, text, comment, replace=False):
        """Upload one file. Returns (ok, message).

        Without replace it never overwrites. With replace, a file of that name may be overwritten (a new
        version; the wiki keeps the file page's text as it is), but only when "it exists" is the wiki's
        only objection: a duplicate of some other file still stops it.
        """
        with Path(path).open("rb") as fh:
            j = self.post(action="upload", filename=filename, text=text, comment=comment,
                          token=self.csrf, files={"file": (filename, fh)})
        up = j.get("upload", {})
        if up.get("result") == "Success":
            return True, "uploaded"
        warnings = up.get("warnings") or {}
        if replace and up.get("result") == "Warning" and up.get("filekey") and set(warnings) <= REPLACE_OK:
            j = self.post(action="upload", filename=filename, filekey=up["filekey"], comment=comment,
                          ignorewarnings=1, token=self.csrf)
            up = j.get("upload", {})
            if up.get("result") == "Success":
                return True, "replaced"
        return False, str(up.get("warnings") or j.get("error") or j)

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
                titles[p["title"]] = ""   # target filled lazily (not needed for ranking)
        cache["wikis"][self.api] = {"time": time.time(), "titles": titles}
        TITLE_CACHE.write_text(json.dumps(cache), encoding="utf-8")
        return titles

    def site_name(self):
        return self.get(action="query", meta="siteinfo", siprop="general")["query"]["general"]["sitename"]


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
            return api, Wiki(api).site_name()
        except (requests.RequestException, ValueError, KeyError):
            continue
    raise WikiError(f"No wiki found for '{text}' (tried {', '.join(tried) or 'nothing'}).")


# --------------------------------------------------------------------------- config & games

def load_config():
    return yaml.safe_load((HERE / "config.yaml").read_text(encoding="utf-8"))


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


def game_from_hint(hint, games):
    """'RA', 'Rift Apart', 'R&C (2016)', 'rc16' -> game code, or None."""
    if not hint:
        return None
    h = hint.strip().lower()
    for code, g in games.items():
        names = {code.lower(), g["shortname"].lower(), g["link"].lower(), game_category_name(g).lower()}
        if h in names:
            return code
    # loose: "R&C (2016)" vs "Ratchet & Clank (2016 game)"
    year = re.search(r"(19|20)\d\d", h)
    for code, g in games.items():
        if year and year.group(0) in g["link"] and ("r&c" in h or "ratchet" in h):
            return code
    return None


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
    link_plural: bool = False
    kind_locked: bool = False        # user picked the kind; don't overwrite with detection
    default_game: str | None = None  # the batch's "game if unclear"
    game_source: str = ""            # filename / article / default / you
    game_reason: str = ""
    logged: bool = False             # in _upload_log.txt as uploaded
    replace: bool = False            # a different file of this name is on the wiki: uploading replaces it
    wiki_user: str = ""              # who uploaded the wiki's current version
    include_locked: bool = False     # user (un)checked it; don't overwrite with the automatic choice

    @property
    def worst(self):
        lv = [lvl for lvl, _ in self.notes]
        return "error" if "error" in lv else "warn" if "warn" in lv else "ok"


class Analyzer:
    """Holds wiki state (games, title index, link templates) and analyses entries."""

    def __init__(self, cfg, log=print, api=None):
        self.cfg = cfg
        self.log = log
        self.api = api or cfg["api"]
        self.wiki = Wiki(self.api, log=log)
        self.site_name = self.api
        self.games = {}
        self.titles = {}
        self.has_infobox = self.has_ref = True
        self._glinks = {}
        self._cat_exists = {}
        self._own = None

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
        self.site_name = self.wiki.site_name()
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

    def scan(self, folder, default_game=None, done_names=()):
        """done_names: read_log's {local name: uploaded as} (a plain set of names works too)."""
        if not isinstance(done_names, dict):
            done_names = {n: n for n in done_names}
        files = sorted(p for p in Path(folder).iterdir()
                       if p.is_file() and p.suffix.lower() in IMAGE_EXTS)
        entries = []
        for f in files:
            subj, hint = split_filename(f.stem, self.cfg["suffixes"])
            e = Entry(path=f, subject=subj, upload_name=done_names.get(f.name) or f.name,
                      default_game=default_game)
            hinted = game_from_hint(hint, self.games)
            if hinted:
                e.game, e.game_source, e.game_reason = hinted, "filename", f"the filename ('from {hint}')"
            e.logged = f.name in done_names
            entries.append(e)
        self.analyse(entries)
        return entries

    def analyse(self, entries):
        """(Re)check subjects and files on the wiki; fill game, kind, notes, suggestions and upload state."""
        subjects = [e.subject for e in entries]
        singulars = [s[:-1] for s in subjects if s.endswith("s")]
        info = self.wiki.page_info(subjects + singulars, content=True)
        files = self.wiki.file_info([e.upload_name for e in entries])
        for e in entries:
            self._analyse_one(e, info, files)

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

    def _analyse_one(self, e, info, files):
        e.notes, e.suggestions, e.link_plural = [], [], False
        i = info.get(e.subject) or {"exists": False}
        if not i["exists"] and e.subject.endswith("s") and info.get(e.subject[:-1], {}).get("exists"):
            e.link_plural = True
            i = info[e.subject[:-1]]
            e.notes.append(("info", f"plural: links the singular page '{e.subject[:-1]}'"))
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
        if wiki_file["sha1"] == file_sha1(e.path):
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
        target = e.subject[:-1] if e.link_plural else e.subject
        suffix = "s" if e.link_plural else ""
        article = "All" if e.link_plural else kind["article"]
        if e.subject.split(" ")[0] in cfg["honorifics"]:
            article = ""
        shown = lower_first(target, set(cfg["proper_nouns"])) if kind["lowercase"] else target
        if shown == target or shown[:1].lower() + shown[1:] == target[:1].lower() + target[1:]:
            link = f"[[{shown}]]{suffix}"              # first letter is case-insensitive
        else:
            link = f"[[{target}|{shown}]]{suffix}"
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


def file_sha1(path):
    h = hashlib.sha1()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_log(folder):
    """{local file name: name it was uploaded as} for every OK line (older lines lack the second name)."""
    log = Path(folder) / LOG_NAME
    if not log.exists():
        return {}
    out = {}
    for line in log.read_text(encoding="utf-8").splitlines():
        if line.startswith("OK\t"):
            parts = line.split("\t")
            out[parts[1]] = parts[2] if len(parts) > 2 and parts[2] else parts[1]
    return out


def append_log(folder, ok, name, why="", uploaded_as=None):
    with (Path(folder) / LOG_NAME).open("a", encoding="utf-8") as lf:
        lf.write(f"OK\t{name}\t{uploaded_as or name}\n" if ok else f"FAIL\t{name}\t{why}\n")
