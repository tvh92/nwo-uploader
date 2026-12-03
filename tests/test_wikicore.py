"""Offline tests for the uploader's logic. Run:  python -m unittest discover tests"""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402

import wiki_upload  # noqa: E402
import wikicore as wc  # noqa: E402

GAMES = {
    "rc": {"link": "Ratchet & Clank (2002 game)", "shortname": "Ratchet & Clank", "appendix": "2002"},
    "ra": {"link": "Ratchet & Clank: Rift Apart", "shortname": "Rift Apart", "appendix": ""},
    "rc16": {"link": "Ratchet & Clank (2016 game)", "shortname": "Ratchet & Clank", "appendix": "2016"},
    "sm16": {"link": "Secret Mission (2016 game)", "shortname": "Secret Mission", "appendix": "2016"},
}
SUFFIXES = ["render", "screen", "screenshot", "model", "concept art"]


class FilenameTests(unittest.TestCase):
    def test_split_filename(self):
        self.assertEqual(wc.split_filename("Darter from RA render 2", SUFFIXES), ("Darter", "RA"))
        self.assertEqual(wc.split_filename("Combuster from R&C (2016) model", SUFFIXES),
                         ("Combuster", "R&C (2016)"))
        self.assertEqual(wc.split_filename("Clank concept art", SUFFIXES), ("Clank", None))
        self.assertEqual(wc.split_filename("Plain beast", SUFFIXES), ("Plain beast", None))

    def test_lower_first(self):
        proper = {"Zurkon", "Thug"}
        self.assertEqual(wc.lower_first("Toxic crab", proper), "toxic crab")
        self.assertEqual(wc.lower_first("Zurkon Jr.", proper), "Zurkon Jr.")
        self.assertEqual(wc.lower_first("Gadgetron Insta-Mech", proper), "Gadgetron Insta-Mech")

    def test_singular_forms(self):
        self.assertEqual(wc.singular_forms("Enemies"), ["Enemy", "Enemi", "Enemie"])
        self.assertIn("Boss", wc.singular_forms("Bosses"))
        self.assertEqual(wc.singular_forms("Darters"), ["Darter"])
        self.assertEqual(wc.singular_forms("Glass"), [])

    def test_wiki_name(self):
        self.assertEqual(wc.wiki_name("darter_from  RA.png"), "Darter from RA.png")

    def test_name_problems(self):
        self.assertEqual(wc.name_problems("Darter.png", 10, 100, {"png"}), [])
        texts = " ".join(t for _, t in wc.name_problems("A#b[1].webp", 300, 100, {"png", "jpg"}))
        self.assertIn("# [ ]", texts)
        self.assertIn(".webp", texts)
        self.assertIn("too big", texts)
        self.assertEqual(wc.name_problems("x.webp", 10, None, set()), [])   # unknown limits: not checked


class GameTests(unittest.TestCase):
    def test_exact(self):
        self.assertEqual(wc.game_from_hint("RA", GAMES), "ra")
        self.assertEqual(wc.game_from_hint("Rift Apart", GAMES), "ra")
        self.assertEqual(wc.game_from_hint("rc16", GAMES), "rc16")

    def test_year(self):
        self.assertEqual(wc.game_from_hint("R&C (2002)", GAMES), "rc")
        self.assertEqual(wc.game_from_hint("R&C (2016)", GAMES), "rc16")          # initials pick it
        self.assertEqual(wc.game_from_hint("Secret Mission 2016", GAMES), "sm16")  # words pick it
        self.assertIsNone(wc.game_from_hint("Something (2016)", GAMES))           # can't tell
        self.assertIsNone(wc.game_from_hint("Nothing", GAMES))

    def test_alias(self):
        self.assertEqual(wc.game_from_hint("ACiT", GAMES, {"acit": "rc"}), "rc")
        self.assertIsNone(wc.game_from_hint("ACiT", GAMES, {"acit": "nope"}))


class ConfigTests(unittest.TestCase):
    CFG = {"api": "x", "default_game": "", "proper_nouns": [], "kinds": {"enemy": {"category": "Enemy images"}},
           "wikis": {"Ratchetandclank.fandom.com": {"default_game": "ra", "proper_nouns": ["Zurkon"],
                                                     "kinds": {"boss": {"category": "Boss images"}}},
                     "example.org": {"default_game": "zz"}}}

    def test_site_key(self):
        self.assertEqual(wc.site_key("https://x.fandom.com/de/api.php"), "x.fandom.com/de")
        self.assertEqual(wc.site_key("https://example.org/w/api.php"), "example.org/w")

    def test_config_for(self):
        en = wc.config_for(self.CFG, "https://ratchetandclank.fandom.com/api.php")
        self.assertEqual(en["default_game"], "ra")
        self.assertEqual(set(en["kinds"]), {"enemy", "boss"})       # maps merge
        self.assertNotIn("wikis", en)
        de = wc.config_for(self.CFG, "https://ratchetandclank.fandom.com/de/api.php")
        self.assertEqual(de["default_game"], "")                    # a language wiki isn't the English one
        self.assertEqual(wc.config_for(self.CFG, "https://example.org/w/api.php")["default_game"], "zz")

    def test_real_config_loads(self):
        cfg = wc.load_config()
        self.assertEqual(wc.config_for(cfg, "https://ratchetandclank.fandom.com/api.php")["default_game"], "ra")

    def test_api_candidates(self):
        self.assertEqual(wc.api_candidates("ratchetandclank"), ["https://ratchetandclank.fandom.com/api.php"])
        self.assertEqual(wc.api_candidates("ratchetandclank.fandom.com/de/wiki/Clank"),
                         ["https://ratchetandclank.fandom.com/de/api.php"])
        self.assertEqual(wc.api_candidates("example.org")[1], "https://example.org/w/api.php")


class PageTextTests(unittest.TestCase):
    def setUp(self):
        cfg = wc.load_config()
        self.an = wc.Analyzer(cfg, api="https://ratchetandclank.fandom.com/api.php")
        self.an.games = GAMES
        self.an._glinks = {c: f"''[[{g['link']}|{g['shortname']}]]''" for c, g in GAMES.items()}

    def text(self, subject, kind, target="", game="ra"):
        e = wc.Entry(path=Path("x.png"), subject=subject, kind=kind, game=game, link_target=target)
        return self.an.page_text(e)

    def test_lowercase_enemy(self):
        t = self.text("Toxic crab", "enemy")
        self.assertIn("|description = The [[toxic crab]] from ''[[Ratchet & Clank: Rift Apart|Rift Apart]]''.", t)
        self.assertIn("|source      = {{ref |game=ra }}", t)
        self.assertIn("[[Category:Enemy images from Rift Apart]]", t)

    def test_plurals(self):
        self.assertIn("All [[darter]]s from", self.text("Darters", "enemy", "Darter"))
        self.assertIn("All [[boss]]es from", self.text("Bosses", "enemy", "Boss"))
        self.assertIn("All [[Enemy|enemies]] from", self.text("Enemies", "enemy", "Enemy"))
        self.assertIn("All [[Thug]]s from", self.text("Thugs", "enemy", "Thug"))   # proper noun stays

    def test_character_and_honorific(self):
        self.assertIn("|description = [[Clank]] from", self.text("Clank", "character"))
        self.assertIn("|description = [[Captain Qwark]] from", self.text("Captain Qwark", "weapon"))


class BatchTests(unittest.TestCase):
    def test_name_clashes(self):
        a = wc.Entry(path=Path("a/x.png"), subject="x", upload_name="X.png", rel="a/x.png")
        b = wc.Entry(path=Path("b/x.png"), subject="x", upload_name="x.png", rel="b/x.png")
        c = wc.Entry(path=Path("y.png"), subject="y", upload_name="y.png", rel="y.png")
        wc.mark_name_clashes([a, b, c])
        self.assertEqual(a.worst, "error")
        self.assertIn("b/x.png", a.notes[0][1])
        self.assertEqual(c.worst, "ok")
        b.upload_name = "Other.png"                 # renamed: the mark goes away again
        wc.mark_name_clashes([a, b, c])
        self.assertEqual((a.worst, b.worst), ("ok", "ok"))

    def test_log_per_wiki(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / wc.LOG_NAME).write_text("OK\told.png\told.png\n", encoding="utf-8")   # before wikis were logged
            wc.append_log(d, True, "sub/a.png", uploaded_as="A.png", api="EN")
            wc.append_log(d, False, "b.png", why="bad\tthing\nhappened", api="EN")
            wc.append_log(d, True, "c.png", api="DE")
            self.assertEqual(wc.read_log(d, "EN", "EN"), {"old.png": "old.png", "sub/a.png": "A.png"})
            self.assertEqual(wc.read_log(d, "DE", "EN"), {"c.png": "c.png"})
            self.assertEqual(len(wc.read_log(d)), 3)
            fail = [ln for ln in (Path(d) / wc.LOG_NAME).read_text(encoding="utf-8").splitlines()
                    if ln.startswith("FAIL")][0]
            self.assertEqual(fail.split("\t")[1:4], ["b.png", "bad thing happened", "EN"])

    def test_parse_review(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "r.txt"
            p.write_text("# Wiki: https://w/api.php  (W)\n# note\n==== a.png\n{{infobox file}}\n# not me\n"
                         "==== sub/b.png [replace]\n#=== c.png\nskipped\n", encoding="utf-8")
            api, blocks = wiki_upload.parse_review(p)
            self.assertEqual(api, "https://w/api.php")
            self.assertEqual(blocks, [("a.png", "{{infobox file}}\n", False), ("sub/b.png", "\n", True)])


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code, self._data = status, data or {}

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class WikiRetryTests(unittest.TestCase):
    def setUp(self):
        self.w = wc.Wiki("https://w/api.php", log=lambda *a: None)
        patcher = mock.patch("wikicore.time.sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_retries_network_and_5xx(self):
        self.w.s.request = mock.Mock(side_effect=[requests.ConnectionError(), Resp(503), Resp(200, {"ok": 1})])
        self.assertEqual(self.w.get(action="query"), {"ok": 1})
        self.assertEqual(self.w.s.request.call_count, 3)

    def test_gives_up(self):
        self.w.retries = 1
        self.w.s.request = mock.Mock(side_effect=[Resp(503), Resp(503)])
        with self.assertRaises(requests.HTTPError):
            self.w.get(action="query")

    def test_no_retry_on_404(self):
        self.w.s.request = mock.Mock(return_value=Resp(404))
        with self.assertRaises(requests.HTTPError):
            self.w.get(action="query")
        self.assertEqual(self.w.s.request.call_count, 1)

    def test_bad_token_then_logged_out(self):
        self.w.user, self.w.csrf, self.w._creds = "Bot", "old", ("Bot@x", "pw")
        calls = []

        def request(method, url, data=None, params=None, **kw):
            calls.append(dict(data or params))
            if method == "GET":
                return Resp(200, {"query": {"tokens": {"csrftoken": "fresh", "logintoken": "lt"}}})
            if data.get("action") == "login":
                return Resp(200, {"login": {"result": "Success", "lgusername": "Bot"}})
            if data["token"] == "old":
                return Resp(200, {"error": {"code": "badtoken"}})
            if len([c for c in calls if c.get("action") == "edit"]) == 2:
                return Resp(200, {"error": {"code": "assertuserfailed"}})
            return Resp(200, {"edit": {"result": "Success"}})
        self.w.s.request = request
        j = self.w.post(action="edit", token=self.w.csrf)
        self.assertEqual(j, {"edit": {"result": "Success"}})
        edits = [c for c in calls if c.get("action") == "edit"]
        self.assertEqual([c["token"] for c in edits], ["old", "fresh", "fresh"])
        self.assertTrue(all(c["assert"] == "user" for c in edits))
        self.assertTrue(any(c.get("action") == "login" and "assert" not in c for c in calls))



class ErrorPage(Resp):
    def json(self):
        raise ValueError("not JSON")


class WikiRobustnessTests(unittest.TestCase):
    def setUp(self):
        self.w = wc.Wiki("https://w/api.php", log=lambda *a: None)
        patcher = mock.patch("wikicore.time.sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_error_page_is_retried(self):
        self.w.s.request = mock.Mock(side_effect=[ErrorPage(), Resp(200, {"ok": 1})])
        self.assertEqual(self.w.get(action="query"), {"ok": 1})

    def test_error_page_gives_up(self):
        self.w.retries = 1
        self.w.s.request = mock.Mock(side_effect=[ErrorPage(), ErrorPage()])
        with self.assertRaises(wc.WikiError):
            self.w.get(action="query")

    def test_find_wiki_probes_quickly(self):
        seen = []

        def request(method, url, timeout=None, **kw):
            seen.append(timeout)
            raise requests.Timeout()
        with mock.patch("requests.Session.request", side_effect=request):
            with self.assertRaises(wc.WikiError):
                wc.find_wiki("example.org")
        self.assertEqual(seen, [wc.PROBE_TIMEOUT] * 3)

    def test_upload_sends_maxlag_and_leaves_watchlist(self):
        calls = []

        def request(method, url, data=None, files=None, **kw):
            calls.append(dict(data))
            return Resp(200, {"upload": {"result": "Success"}})
        self.w.s.request = request
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.png"
            f.write_bytes(b"12345")
            self.assertEqual(self.w.upload(f, "A.png", "text", "c"), (True, "uploaded"))
        self.assertEqual(calls[0]["maxlag"], 5)
        self.assertEqual(calls[0]["watchlist"], "nochange")

    def test_chunked_upload(self):
        calls = []

        def request(method, url, data=None, files=None, **kw):
            calls.append((dict(data), files["chunk"][1].read() if files else None))
            if "stash" in data:
                done = data["offset"] + 4 >= data["filesize"]
                return Resp(200, {"upload": {"result": "Success" if done else "Continue", "filekey": "k1",
                                             "offset": data["offset"] + 4}})
            return Resp(200, {"upload": {"result": "Success"}})
        self.w.s.request = request
        with tempfile.TemporaryDirectory() as d, mock.patch("wikicore.CHUNK_SIZE", 4):
            f = Path(d) / "big.png"
            f.write_bytes(b"0123456789")
            self.assertEqual(self.w.upload(f, "Big.png", "page", "c", chunked_above=5), (True, "uploaded"))
        chunks = [(c["offset"], body) for c, body in calls if "stash" in c]
        self.assertEqual(chunks, [(0, b"0123"), (4, b"4567"), (8, b"89")])
        self.assertEqual([c.get("filekey") for c, _ in calls[:3]], [None, "k1", "k1"])
        final = calls[-1][0]
        self.assertEqual((final["filekey"], final["text"], final.get("stash")), ("k1", "page", None))

    def test_replace_after_warning(self):
        answers = [{"upload": {"result": "Warning", "filekey": "k", "warnings": {"exists": "A.png"}}},
                   {"upload": {"result": "Success"}}]
        self.w.s.request = mock.Mock(side_effect=[Resp(200, a) for a in answers])
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.png"
            f.write_bytes(b"x")
            self.assertEqual(self.w.upload(f, "A.png", "t", "c", replace=True), (True, "replaced"))

    def test_duplicate_stops_replace_in_plain_words(self):
        warn = {"upload": {"result": "Warning", "filekey": "k", "warnings": {"exists": "A.png",
                                                                               "duplicate": ["B.png"]}}}
        self.w.s.request = mock.Mock(return_value=Resp(200, warn))
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.png"
            f.write_bytes(b"x")
            ok, why = self.w.upload(f, "A.png", "t", "c", replace=True)
        self.assertFalse(ok)
        self.assertIn("the same image is already on the wiki as File:B.png", why)

    def test_describe_upload_problem(self):
        self.assertEqual(wc.describe_upload_problem({"upload": {"warnings": {"was-deleted": "X.png"}}}),
                         "a file with this name was deleted from the wiki before")
        self.assertEqual(wc.describe_upload_problem({"upload": {"warnings": {"odd-thing": "v"}}}), "odd-thing: v")
        self.assertEqual(wc.describe_upload_problem({"error": {"code": "x", "info": "Something broke."}}),
                         "Something broke.")

    def test_page_url(self):
        self.w.general = {"server": "https://x.fandom.com", "articlepath": "/de/wiki/$1"}
        self.assertEqual(self.w.page_url("File:Darter from RA render.png"),
                         "https://x.fandom.com/de/wiki/File:Darter_from_RA_render.png")
        self.w.general = {"server": "//example.org", "articlepath": "/wiki/$1"}
        self.assertEqual(self.w.page_url("File:A&B?.png"), "https://example.org/wiki/File:A%26B%3F.png")


class FakeAnalyzer:
    api, site_name = "https://w/api.php", "W"

    def page_text(self, e, extra=()):
        return "{{infobox file}}\n"


class ReviewFileTests(unittest.TestCase):
    def test_left_out_files_are_commented(self):
        def entry(name, **kw):
            return wc.Entry(path=Path(name), subject="X", **kw)
        entries = [entry("new.png"),
                   entry("dupe.png", include=False, notes=[("warn", "this image is already on the wiki as File:D.png")]),
                   entry("mine.png", replace=True),
                   entry("theirs.png", replace=True, include=False),
                   entry("done.png", status="done")]
        lines, warns = wiki_upload.review_lines(FakeAnalyzer(), entries)
        self.assertIn("==== new.png", lines)
        self.assertIn("#=== dupe.png", lines)
        self.assertIn("==== mine.png [replace]", lines)
        self.assertIn("#=== theirs.png [replace]", lines)
        self.assertFalse(any("done.png" in ln for ln in lines))
        self.assertEqual(warns, 1)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "r.txt"
            p.write_text("\n".join(lines), encoding="utf-8")
            api, blocks = wiki_upload.parse_review(p)
        self.assertEqual(api, "https://w/api.php")
        self.assertEqual([(n, r) for n, _, r in blocks], [("new.png", False), ("mine.png", True)])


NL, TAB = chr(10), chr(9)


class FileTypeAndLogTests(unittest.TestCase):
    def test_real_type(self):
        with tempfile.TemporaryDirectory() as d:
            jpg = Path(d) / "x.png"
            jpg.write_bytes(bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"0" * 20)
            self.assertEqual(wc.real_type(jpg), "jpeg")
            self.assertIn("really a JPEG", wc.type_problems(jpg, "x.png")[0][1])
            self.assertEqual(wc.type_problems(jpg, "x.jpg"), [])          # renamed upload: fine
            svg = Path(d) / "y.svg"
            svg.write_text('<?xml version="1.0"?>' + NL + '<svg xmlns="http://www.w3.org/2000/svg"/>')
            self.assertEqual(wc.type_problems(svg, "y.svg"), [])

    def test_prune_log(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / wc.LOG_NAME
            now = time.strftime('%Y-%m-%d %H:%M:%S')
            rows = [["OK", "old.png", "old.png", "api", "2020-01-01 10:00:00"], ["OK", "legacy.png"],
                    ["OK", "new.png", "new.png", "api", now]]
            log.write_text("".join(TAB.join(r) + NL for r in rows), encoding="utf-8")
            self.assertEqual(wc.prune_log(d, 6), 2)
            self.assertEqual(list(wc.read_log(d)), ["new.png"])
            self.assertEqual(wc.prune_log(d, 0), 0)                      # 0: keep everything
            self.assertEqual(wc.prune_log(d, 6, now=time.time() + 7 * 3600), 1)
            self.assertFalse(log.exists())                               # nothing left: file gone


if __name__ == "__main__":
    unittest.main()
